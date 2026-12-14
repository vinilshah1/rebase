"""One process-addressed reply loop and lease cache per gateway."""

import asyncio
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from channels.exceptions import ChannelFull
from django.db import DatabaseError, connection
from redis.exceptions import RedisError

from editing.identity import VerifiedIdentity
from sequencing.leases import database_time
from sequencing.models import ShardOwnership
from sequencing.shards import shard_for
from sync.protocol import ProtocolError
from sync.transport import SequencerTransport, internal_message

from .presence import PresencePublisher

SEND_TIMEOUT = 0.5
REPLY_TIMEOUT = 2.0
DATABASE_TIMEOUT = 3.0
ROUTE_TTL = 2.0
MAX_CONNECTIONS = 256
MAX_ACTIVE_DOCUMENTS = 128
MAX_SYNCS = 4
CORRELATION_FIELDS = (
    "requestId",
    "connectionId",
    "documentId",
    "clientId",
    "opId",
    "submissionSeq",
)


@dataclass(frozen=True)
class Route:
    owner_id: UUID
    epoch: int
    expires: float


@dataclass
class _Reply:
    expected: tuple[object, ...]
    future: asyncio.Future[dict[str, object]]


def _database_call[T, **P](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    try:
        return function(*args, **kwargs)
    finally:
        connection.close()


def _load_routes() -> tuple[datetime, list[tuple[int, UUID, int, datetime]]]:
    rows = list(
        ShardOwnership.objects.filter(
            owner_id__isnull=False, lease_expires_at__isnull=False
        ).values_list("shard_id", "owner_id", "epoch", "lease_expires_at")
    )
    return database_time(), cast(list[tuple[int, UUID, int, datetime]], rows)


def _result(head: dict[str, object], status: str) -> dict[str, object]:
    return {
        "type": "submission_result",
        "opId": head["opId"],
        "submissionSeq": head["submissionSeq"],
        "status": status,
    }


class GatewayBusy(Exception):
    pass


class GatewayRuntime:
    def __init__(self, layer: SequencerTransport) -> None:
        from .fanout import LiveFanout

        self.layer = layer
        self.fanout = LiveFanout(self)
        self.presence = PresencePublisher(MAX_CONNECTIONS)
        self.reply_address = f"gw.{uuid4().hex}"
        self._listener: asyncio.Task[None] | None = None
        self._replies: dict[str, _Reply] = {}
        self._documents: dict[UUID, int] = {}
        self._connections = 0
        self._syncs = 0
        self._routes: dict[int, Route] = {}
        self._refresh_at = 0.0
        self._refresh = asyncio.Lock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="gateway-db")
        self._database_slots = asyncio.Semaphore(8)
        self._sends = asyncio.Semaphore(32)

    def reserve(self, document_id: UUID) -> bool:
        if self._connections >= MAX_CONNECTIONS or (
            document_id not in self._documents and len(self._documents) >= MAX_ACTIVE_DOCUMENTS
        ):
            return False
        self._connections += 1
        self._documents[document_id] = self._documents.get(document_id, 0) + 1
        return True

    def release(self, document_id: UUID) -> None:
        self._connections -= 1
        count = self._documents[document_id] - 1
        if count:
            self._documents[document_id] = count
        else:
            del self._documents[document_id]

    @contextmanager
    def sync_slot(self) -> Generator[None]:
        if self._syncs >= MAX_SYNCS:
            raise GatewayBusy()
        self._syncs += 1
        try:
            yield
        finally:
            self._syncs -= 1

    async def database[T](self, function: Callable[..., T], *args: object) -> T:
        if self._database_slots.locked():
            raise GatewayBusy()
        await self._database_slots.acquire()

        def run() -> T:
            return _database_call(function, *args)

        def finished(work: asyncio.Future[T]) -> None:
            self._database_slots.release()
            if not work.cancelled():
                work.exception()

        try:
            work = asyncio.get_running_loop().run_in_executor(self._pool, run)
        except BaseException:
            self._database_slots.release()
            raise
        work.add_done_callback(finished)
        # Leave the slot occupied if the caller times out before the database thread settles.
        return await asyncio.wait_for(asyncio.shield(work), DATABASE_TIMEOUT)

    async def _route(self, document_id: UUID) -> Route | None:
        loop = asyncio.get_running_loop()
        if loop.time() >= self._refresh_at:
            async with self._refresh:
                if loop.time() >= self._refresh_at:
                    observed = loop.time()
                    now, rows = await self.database(_load_routes)
                    self._routes = {
                        shard: Route(owner, epoch, observed + (expiry - now).total_seconds())
                        for shard, owner, epoch, expiry in rows
                        if epoch > 0 and expiry > now
                    }
                    self._refresh_at = observed + ROUTE_TTL
        route = self._routes.get(shard_for(document_id))
        return route if route is not None and route.expires > loop.time() else None

    async def _receive(self) -> None:
        while True:
            try:
                raw = await self.layer.receive(self.reply_address)
                frame, _ = internal_message(raw, "rebase.result")
            except ProtocolError:
                continue
            except (RedisError, OSError):
                await asyncio.sleep(0.25)
                continue
            pending = self._replies.get(cast(str, frame["requestId"]))
            if pending is None or pending.future.done():
                continue
            if tuple(frame[field] for field in CORRELATION_FIELDS) == pending.expected:
                pending.future.set_result(frame)

    async def submit(
        self, connection_id: UUID, identity: VerifiedIdentity, head: dict[str, object]
    ) -> dict[str, object]:
        if self._sends.locked():
            return _result(head, "overloaded")
        try:
            route = await self._route(identity.document_id)
        except (DatabaseError, GatewayBusy, TimeoutError):
            return _result(head, "temporarily_unavailable")
        if route is None:
            self._refresh_at = 0
            return _result(head, "not_owner")

        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._receive())
        request_id = str(uuid4())
        message: dict[str, object] = {
            "type": "rebase.submit",
            "version": 2,
            "requestId": request_id,
            "replyChannel": self.reply_address,
            "connectionId": str(connection_id),
            "documentId": str(identity.document_id),
            "userId": str(identity.user_id),
            "clientId": str(identity.client_id),
            "credentialHash": identity.credential_hash.hex(),
            "routeEpoch": route.epoch,
            "opId": head["opId"],
            "submissionSeq": head["submissionSeq"],
            "op": head["op"],
        }
        internal_message(message, "rebase.submit")
        future = asyncio.get_running_loop().create_future()
        self._replies[request_id] = _Reply(
            tuple(message[field] for field in CORRELATION_FIELDS), future
        )
        try:
            if self._sends.locked():
                return _result(head, "overloaded")
            async with self._sends:
                await asyncio.wait_for(
                    self.layer.send(f"seq.{route.owner_id.hex}", message), SEND_TIMEOUT
                )
            result = await asyncio.wait_for(future, REPLY_TIMEOUT)
        except ChannelFull:
            self._refresh_at = 0
            return _result(head, "overloaded")
        except (TimeoutError, RedisError, OSError):
            self._refresh_at = 0
            return _result(head, "temporarily_unavailable")
        finally:
            self._replies.pop(request_id, None)
        if result["status"] == "not_owner":
            self._refresh_at = 0
        return {
            "type": "submission_result",
            **{
                field: result[field]
                for field in (
                    "opId",
                    "submissionSeq",
                    "status",
                    "seq",
                    "expectedSubmissionSeq",
                    "retryAfterMs",
                    "errorCode",
                )
                if field in result
            },
        }

    async def close(self) -> None:
        await self.fanout.close()
        await self.presence.close()
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        for pending in self._replies.values():
            pending.future.cancel()
        self._pool.shutdown(wait=False)

"""One live catch-up cursor scheduler per gateway, with disposable commit hints."""

import asyncio
import json
from collections import defaultdict
from typing import TYPE_CHECKING, Protocol, cast
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from documents.access import ACCESS_PREFIX
from sync.protocol import ProtocolError, decode_frame, encode_frame

from .authorization import CommittedEvent, GatewayDenied, read_live_events, read_watermarks
from .presence import LEAVE_PREFIX, MAX_MESSAGE_BYTES, PRESENCE_PREFIX, TTL_MS, wall_ms

if TYPE_CHECKING:
    from .transport import GatewayRuntime

POLL_INTERVAL = 0.5
PAGES_PER_TURN = 4
DOCS_PER_TURN = 4
HINT_PREFIX = "rebase:v2:commit:"


class LivePeer(Protocol):
    @property
    def live(self) -> bool: ...
    @property
    def cursor(self) -> int: ...
    def access_hint(self) -> None: ...
    async def verify_delivery(self, *, force: bool = False) -> bool: ...
    async def delivery_error(self, reason: str) -> None: ...
    def offer_committed(self, event: CommittedEvent) -> bool: ...
    def offer_presence(self, frame: dict[str, object], text: str, deadline: float) -> None: ...


class HintSubscription(Protocol):
    async def subscribe(self, *channels: str) -> None: ...
    async def unsubscribe(self, *channels: str) -> None: ...
    async def get_message(
        self,
        *,
        ignore_subscribe_messages: bool,
        timeout: float,
    ) -> dict[str, object] | None: ...


class LiveFanout:
    def __init__(self, runtime: "GatewayRuntime") -> None:
        self.runtime = runtime
        self._members: dict[UUID, set[LivePeer]] = defaultdict(set)
        self._dirty: dict[UUID, None] = {}
        self._wake = asyncio.Event()
        self._poller: asyncio.Task[None] | None = None
        self._subscriber: asyncio.Task[None] | None = None
        self._closed = False

    def attach(self, document_id: UUID, peer: LivePeer) -> None:
        self._members[document_id].add(peer)
        self.mark(document_id)
        if self._poller is None:
            self._poller = asyncio.create_task(self._run())
            self._subscriber = asyncio.create_task(self._hints())

    def detach(self, document_id: UUID, peer: LivePeer) -> None:
        peers = self._members.get(document_id)
        if peers is not None:
            peers.discard(peer)
            if not peers:
                del self._members[document_id]
                self._dirty.pop(document_id, None)

    def mark(self, document_id: UUID) -> None:
        if document_id in self._members and not self._closed:
            self._dirty.setdefault(document_id, None)
            self._wake.set()

    async def _poll(self) -> None:
        from .transport import GatewayBusy

        documents = tuple(self._members)
        if not documents:
            return
        try:
            states = await self.runtime.database(read_watermarks, documents)
        except (DatabaseError, GatewayBusy, TimeoutError):
            return
        for doc_id in documents:
            high = states.get(doc_id)
            peers = self._members.get(doc_id, ())
            if high is None:
                for peer in peers:
                    peer.access_hint()
            elif any(peer.live and peer.cursor < high for peer in peers):
                self.mark(doc_id)

    async def _deliver(self, document_id: UUID) -> None:
        from .transport import GatewayBusy

        for _ in range(PAGES_PER_TURN):
            peers = [peer for peer in self._members.get(document_id, ()) if peer.live]
            if not peers:
                return
            minimum = min(peer.cursor for peer in peers)
            try:
                high_water, events = await self.runtime.database(
                    read_live_events, document_id, minimum
                )
            except GatewayDenied as exc:
                if str(exc) == "history_gap":
                    await asyncio.gather(*(peer.delivery_error("history_gap") for peer in peers))
                else:
                    await asyncio.gather(*(peer.verify_delivery(force=True) for peer in peers))
                return
            except (DatabaseError, GatewayBusy, TimeoutError):
                return
            if not events:
                return
            verified = await asyncio.gather(*(peer.verify_delivery() for peer in peers))
            recipients = [
                peer for peer, valid in zip(peers, verified, strict=True) if valid and peer.live
            ]
            if not recipients:
                return
            for event in events:
                recipients = [
                    peer
                    for peer in recipients
                    if peer.cursor >= event.seq or peer.offer_committed(event)
                ]
            if events[-1].seq >= high_water:
                return
        self.mark(document_id)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        next_poll = loop.time()
        while not self._closed:
            if loop.time() >= next_poll:
                await self._poll()
                next_poll = loop.time() + POLL_INTERVAL
            batch = list(self._dirty)[:DOCS_PER_TURN]
            if batch:
                for doc_id in batch:
                    self._dirty.pop(doc_id, None)
                await asyncio.gather(*(self._deliver(doc_id) for doc_id in batch))
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), max(0, next_poll - loop.time()))
            except TimeoutError:
                pass

    async def _hints(self) -> None:
        while not self._closed:
            try:
                async with (
                    Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
                        settings.VALKEY_URL,
                        socket_connect_timeout=0.25,
                        socket_timeout=0.5,
                    ) as redis,
                    redis.pubsub() as subscription,  # pyright: ignore[reportUnknownMemberType]
                ):  # pyright: ignore[reportUnknownMemberType]
                    pubsub = cast(HintSubscription, subscription)
                    subscribed: set[str] = set()
                    for document_id in self._members:
                        self.mark(document_id)
                        for peer in self._members[document_id]:
                            peer.access_hint()
                    while not self._closed:
                        current = {
                            f"{prefix}{document_id}"
                            for document_id in self._members
                            for prefix in (HINT_PREFIX, ACCESS_PREFIX, PRESENCE_PREFIX)
                        }
                        if current - subscribed:
                            await pubsub.subscribe(*(current - subscribed))  # pyright: ignore[reportUnknownMemberType]
                        if subscribed - current:
                            await pubsub.unsubscribe(*(subscribed - current))  # pyright: ignore[reportUnknownMemberType]
                        subscribed = current
                        if not subscribed:
                            await asyncio.sleep(0.25)
                            continue
                        message = await pubsub.get_message(
                            ignore_subscribe_messages=True,
                            timeout=0.25,
                        )
                        if message is not None:
                            self._hint(message.get("channel"), message.get("data"))
                            await asyncio.sleep(0)
            except (OSError, RedisError, TimeoutError):
                await asyncio.sleep(0.25)

    def _hint(self, channel: object, data: object) -> None:
        if not isinstance(channel, bytes) or not isinstance(data, bytes):
            return
        try:
            name = channel.decode("ascii")
            prefix, _, suffix = name.rpartition(":")
            document_id = UUID(suffix)
            if suffix != str(document_id) or document_id not in self._members:
                return
            if prefix == PRESENCE_PREFIX[:-1]:
                self._presence(document_id, data)
                return
            if prefix not in (HINT_PREFIX[:-1], ACCESS_PREFIX[:-1]) or len(data) > 160:
                return
            payload = json.loads(data)
        except (ValueError, UnicodeError, RecursionError):
            return
        if isinstance(payload, dict) and cast(dict[str, object], payload).get("documentId") == str(
            document_id
        ):
            if prefix == ACCESS_PREFIX[:-1]:
                for peer in self._members[document_id]:
                    peer.access_hint()
            else:
                self.mark(document_id)

    def _presence(self, document_id: UUID, data: bytes) -> None:
        if len(data) > MAX_MESSAGE_BYTES:
            return
        leave_prefix = LEAVE_PREFIX.encode("ascii")
        leave = data.startswith(leave_prefix)
        try:
            text = data.removeprefix(leave_prefix).decode("ascii")
            frame = decode_frame(text, "server")
        except (ProtocolError, UnicodeError):
            return
        if frame["type"] != "presence":
            return
        remaining = cast(int, frame["expiresAt"]) - wall_ms()
        if leave:
            if not -TTL_MS < remaining < TTL_MS:
                return
            remaining += TTL_MS
            text = encode_frame({**frame, "expiresAt": 1}, "server")
        elif not 0 < remaining <= 2 * TTL_MS:
            return
        deadline = asyncio.get_running_loop().time() + min(remaining, TTL_MS) / 1000
        for peer in self._members[document_id]:
            peer.offer_presence(frame, text, deadline)

    async def close(self) -> None:
        self._closed = True
        tasks = [task for task in (self._poller, self._subscriber) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

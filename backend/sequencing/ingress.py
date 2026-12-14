"""Validate, bound and dispatch trusted gateway messages to durable rooms."""

import asyncio
from collections import Counter
from typing import cast
from uuid import UUID

from channels.exceptions import ChannelFull
from django.conf import settings
from redis.asyncio import Redis
from redis.exceptions import RedisError

from sync.protocol import ProtocolError
from sync.transport import SequencerTransport, internal_message

from .commit import CommitResult, VerifiedSubmission
from .lifecycle import Admission, DurableRooms
from .shards import shard_for

MAX_INGRESS = 256
MAX_DOCUMENT_INGRESS = 32
MAX_INGRESS_BYTES = 16 * 1024 * 1024
MAX_AGE = 5.0


class SequencerIngress:
    def __init__(
        self, worker_id: UUID, layer: SequencerTransport, admission: Admission | None = None
    ) -> None:
        self.address = f"seq.{worker_id.hex}"
        self.layer = layer
        self.rooms = DurableRooms(worker_id, admission=admission)
        self._tasks: set[asyncio.Task[None]] = set()
        self._documents: Counter[str] = Counter()
        self._active_shards: Counter[int] = Counter()
        self._bytes = 0
        self._slots = asyncio.Semaphore(4)
        self.admitting = True
        self.progress = float("-inf")
        self.failure: BaseException | None = None

    async def _reply(self, envelope: dict[str, object], result: CommitResult) -> None:
        message = {
            "type": "rebase.result",
            "version": 2,
            "status": result.status,
            **{
                key: envelope[key]
                for key in (
                    "requestId",
                    "connectionId",
                    "documentId",
                    "clientId",
                    "opId",
                    "submissionSeq",
                )
            },
        }
        if result.seq is not None:
            message["seq"] = result.seq
        if result.expected_submission_seq is not None:
            message["expectedSubmissionSeq"] = result.expected_submission_seq
        if result.error_code is not None:
            message["errorCode"] = result.error_code
        internal_message(message, "rebase.result")
        try:
            await asyncio.wait_for(
                self.layer.send(cast(str, envelope["replyChannel"]), message), 0.5
            )
        except (OSError, RedisError, TimeoutError, ChannelFull):
            pass

    async def _hint(self, document_id: str, seq: int) -> None:
        try:
            async with (
                asyncio.timeout(0.5),
                Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
                    settings.VALKEY_URL,
                    socket_connect_timeout=0.25,
                    socket_timeout=0.25,
                ) as redis,
            ):
                await redis.publish(  # pyright: ignore[reportUnknownMemberType]
                    f"rebase:v2:commit:{document_id}",
                    f'{{"documentId":"{document_id}","seq":{seq}}}',
                )
        except (OSError, RedisError, TimeoutError):
            pass

    async def _dispatch(self, message: dict[str, object], size: int, received: float) -> None:
        document_id = cast(str, message["documentId"])
        try:
            async with self._slots:
                if not self.admitting or asyncio.get_running_loop().time() - received > MAX_AGE:
                    await self._reply(message, CommitResult("overloaded"))
                    return
                submission = VerifiedSubmission(
                    UUID(document_id),
                    UUID(cast(str, message["userId"])),
                    UUID(cast(str, message["clientId"])),
                    bytes.fromhex(cast(str, message["credentialHash"])),
                    cast(int, message["routeEpoch"]),
                    UUID(cast(str, message["opId"])),
                    cast(int, message["submissionSeq"]),
                    message["op"],
                )
                shard = shard_for(submission.document_id)
                self._active_shards[shard] += 1
                try:
                    result = await self.rooms.submit(submission)
                finally:
                    self._active_shards[shard] -= 1
                    if not self._active_shards[shard]:
                        del self._active_shards[shard]
                await self._reply(message, result)
                if result.seq is not None:
                    await self._hint(document_id, result.seq)
        finally:
            self._documents[document_id] -= 1
            if not self._documents[document_id]:
                del self._documents[document_id]
            self._bytes -= size

    async def receive(self) -> None:
        loop = asyncio.get_running_loop()
        self.progress = loop.time()
        while True:
            # Read in one dedicated loop. Channel expiry applies before local admission.
            try:
                async with asyncio.timeout(0.75):
                    value = await self.layer.receive(self.address)
            except TimeoutError:
                self.progress = loop.time()
                continue
            self.progress = loop.time()
            try:
                message, size = internal_message(value, "rebase.submit")
            except ProtocolError:
                continue
            document = cast(str, message["documentId"])
            if (
                not self.admitting
                or len(self._tasks) >= MAX_INGRESS
                or self._documents[document] >= MAX_DOCUMENT_INGRESS
                or self._bytes + size > MAX_INGRESS_BYTES
            ):
                await self._reply(message, CommitResult("overloaded"))
                continue
            self._documents[document] += 1
            self._bytes += size
            task = asyncio.create_task(
                self._dispatch(message, size, asyncio.get_running_loop().time())
            )
            self._tasks.add(task)
            task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            exception = task.exception()
            if exception is not None:
                self.failure = exception
                self.admitting = False

    def busy_shard(self, shard: int) -> bool:
        return bool(self._active_shards[shard])

    async def finish_requests(self, timeout: float) -> bool:
        self.admitting = False
        if not self._tasks:
            return True
        _, pending = await asyncio.wait(self._tasks, timeout=timeout)
        return not pending

    async def drain(self, timeout: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        if not await self.finish_requests(timeout):
            return False
        return await self.rooms.drain(max(0, deadline - asyncio.get_running_loop().time()))

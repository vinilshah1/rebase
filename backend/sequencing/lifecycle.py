"""Own a worker's bounded cache, recovery flights and checkpoint queue."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import DatabaseError, connection

from documents.models import Document
from editing.permissions import document_role
from sync.id_list import SavedRun
from sync.protocol import BOUNDS, ProtocolError, decode_operation

from .commit import CommitResult, GuardedEdits, Status, VerifiedSubmission
from .recovery import RoomKey, RoomUnavailable, UnavailableStatus, publish_checkpoint, recover_room
from .shards import shard_for

logger = logging.getLogger(__name__)
CHECKPOINT_QUEUE_SIZE = 32
MAX_RECOVERIES = 2
type Admission = Callable[[UUID, int], Status | None]


@dataclass
class _Entry:
    key: RoomKey
    seq: int
    checkpoint_seq: int
    known_ids: int
    last_used: float
    active: bool = False
    invalidated: bool = False


@dataclass
class _Flight:
    key: RoomKey
    task: asyncio.Task[_Entry]
    invalidated: bool = False


def _run_database[T](function: Callable[..., T], *args: object) -> T:
    try:
        return function(*args)
    finally:
        connection.close()


def _can_report_quarantine(submission: VerifiedSubmission) -> bool:
    document = Document.objects.filter(pk=submission.document_id).first()
    return document is not None and document_role(document, submission.user_id) in {
        "owner",
        "editor",
    }


def _growth(value: object) -> int:
    try:
        operation = decode_operation(value)
    except ProtocolError:
        return 0
    return operation["count"] if operation["kind"] == "insert" else 0


class DurableRooms:
    """The internal entry point for edits after room recovery is available."""

    def __init__(
        self,
        worker_id: UUID,
        *,
        room_limit: int = 128,
        known_id_limit: int = 1_000_000,
        idle_seconds: float = 300,
        checkpoint_interval: int = 1_000,
        admission: Admission | None = None,
    ) -> None:
        self.worker_id = worker_id
        self._edits = GuardedEdits(worker_id)
        self._admission = admission
        self._room_limit = room_limit
        self._known_id_limit = known_id_limit
        self._idle_seconds = idle_seconds
        self._checkpoint_interval = checkpoint_interval
        self._entries: dict[UUID, _Entry] = {}
        self._loads: dict[UUID, _Flight] = {}
        self._checkpoint_queue: asyncio.Queue[_Entry] = asyncio.Queue(CHECKPOINT_QUEUE_SIZE)
        self._checkpoint_pending: set[UUID] = set()
        self._checkpointer: asyncio.Task[None] | None = None
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="room-background")
        self._quarantine_check: asyncio.Future[bool] | None = None
        self._reserved_growth = 0
        self._timer: asyncio.TimerHandle | None = None
        self._closed = False

    def _drop(self, entry: _Entry) -> bool:
        if entry.active or not self._edits.evict_room(entry.key.document_id):
            return False
        del self._entries[entry.key.document_id]
        return True

    def _arm_expiry(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._closed:
            return
        deadline = min(
            (
                entry.last_used + self._idle_seconds
                for entry in self._entries.values()
                if not entry.active
            ),
            default=None,
        )
        if deadline is not None:
            self._timer = asyncio.get_running_loop().call_at(deadline, self._evict_idle)

    def _evict_idle(self) -> None:
        deadline = asyncio.get_running_loop().time() - self._idle_seconds
        for entry in list(self._entries.values()):
            if entry.last_used <= deadline:
                self._drop(entry)
        self._arm_expiry()

    def _make_space(
        self, *, rooms: int, known_ids: int, reserve_current: _Entry | None = None
    ) -> bool:
        def fits() -> bool:
            return (
                len(self._entries) + len(self._loads) + rooms <= self._room_limit
                and sum(entry.known_ids for entry in self._entries.values())
                + self._reserved_growth
                + len(self._loads) * BOUNDS["knownIds"]
                + known_ids
                <= self._known_id_limit
            )

        if fits():
            return True
        for entry in sorted(self._entries.values(), key=lambda item: item.last_used):
            if entry is not reserve_current and self._drop(entry) and fits():
                self._arm_expiry()
                return True
        self._arm_expiry()
        return False

    def invalidate(self, document_id: UUID) -> None:
        """A deletion or access hint may invalidate a room, even during recovery."""
        flight = self._loads.get(document_id)
        if flight is not None:
            flight.invalidated = True
        entry = self._entries.get(document_id)
        if entry is not None:
            entry.invalidated = True
            self._drop(entry)
        self._arm_expiry()

    def invalidate_shard(self, shard: int, epoch: int) -> None:
        keys = [entry.key for entry in self._entries.values()]
        keys.extend(flight.key for flight in self._loads.values())
        for key in keys:
            if key.epoch == epoch and shard_for(key.document_id) == shard:
                self.invalidate(key.document_id)

    async def _recover(self, key: RoomKey) -> _Entry:
        document_id = key.document_id
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(
                self._executor, _run_database, recover_room, self.worker_id, key
            )
            if self._closed or self._loads[document_id].invalidated:
                raise RoomUnavailable("temporarily_unavailable")
            state = result.state
            entry = _Entry(
                key, state.seq, result.checkpoint_seq, state.ids.known_length, loop.time()
            )
            self._edits.adopt_room(document_id, key.epoch, state)
            self._entries[document_id] = entry
            self._schedule_checkpoint(entry)
            self._arm_expiry()
            return entry
        except DatabaseError as exc:
            raise RoomUnavailable("temporarily_unavailable") from exc
        finally:
            del self._loads[document_id]

    async def _get(self, key: RoomKey) -> _Entry | None:
        entry = self._entries.get(key.document_id)
        if entry is not None:
            if not entry.invalidated and entry.key == key:
                return entry
            if entry.key.epoch > key.epoch:
                raise RoomUnavailable("not_owner")
            if not self._drop(entry):
                return None
        flight = self._loads.get(key.document_id)
        if flight is not None:
            return await asyncio.shield(flight.task) if flight.key == key else None
        if len(self._loads) >= MAX_RECOVERIES or not self._make_space(
            rooms=1, known_ids=BOUNDS["knownIds"]
        ):
            return None
        task = asyncio.create_task(self._recover(key))
        # If every waiter cancels, still consume a failed load's exception.
        task.add_done_callback(self._observe_background)
        self._loads[key.document_id] = _Flight(key, task)
        return await asyncio.shield(task)

    @staticmethod
    def _observe_background[T](task: asyncio.Future[T]) -> None:
        if not task.cancelled():
            task.exception()

    async def _unavailable(
        self, submission: VerifiedSubmission, status: UnavailableStatus
    ) -> CommitResult:
        if status == "document_quarantined":
            if self._closed or (
                self._quarantine_check is not None and not self._quarantine_check.done()
            ):
                return CommitResult("temporarily_unavailable")
            future = asyncio.get_running_loop().run_in_executor(
                self._executor, _run_database, _can_report_quarantine, submission
            )
            future.add_done_callback(self._observe_background)
            self._quarantine_check = future
            try:
                authorized = await asyncio.shield(future)
            except DatabaseError:
                return CommitResult("temporarily_unavailable")
            if not authorized:
                return CommitResult("permission_denied")
        return CommitResult(status)

    async def probe(self, window: float) -> bool:
        return await self._edits.probe(window)

    def _admission_status(self, submission: VerifiedSubmission) -> Status | None:
        if self._closed:
            return "temporarily_unavailable"
        if self._admission is not None:
            return self._admission(submission.document_id, submission.route_epoch)
        return None

    async def submit(self, submission: VerifiedSubmission) -> CommitResult:
        if (status := self._admission_status(submission)) is not None:
            return CommitResult(status)
        key = RoomKey(submission.document_id, submission.route_epoch)
        try:
            entry = await self._get(key)
        except RoomUnavailable as exc:
            if (status := self._admission_status(submission)) is not None:
                return CommitResult(status)
            return await self._unavailable(submission, exc.status)
        if (status := self._admission_status(submission)) is not None:
            return CommitResult(status)
        if entry is None or entry.active or entry.invalidated:
            return CommitResult("overloaded")
        if self._entries.get(key.document_id) is not entry:
            return CommitResult("temporarily_unavailable")

        growth = _growth(submission.operation)
        if not self._make_space(rooms=0, known_ids=growth, reserve_current=entry):
            return CommitResult("overloaded")
        entry.active = True
        self._reserved_growth += growth
        try:
            result = await self._edits.submit(submission)
            if result.status == "committed":
                assert result.seq is not None
                entry.seq = result.seq
                entry.known_ids += growth
            return result
        finally:
            entry.active = False
            self._reserved_growth -= growth
            entry.last_used = asyncio.get_running_loop().time()
            if entry.invalidated or not self._edits.has_room(key.document_id):
                self._drop(entry)
            else:
                self._schedule_checkpoint(entry)
            self._arm_expiry()

    def _schedule_checkpoint(self, entry: _Entry) -> None:
        document_id = entry.key.document_id
        if (
            self._closed
            or document_id in self._checkpoint_pending
            or len(self._checkpoint_pending) == CHECKPOINT_QUEUE_SIZE
            or entry.seq - entry.checkpoint_seq < self._checkpoint_interval
        ):
            return
        self._checkpoint_pending.add(document_id)
        self._checkpoint_queue.put_nowait(entry)
        if self._checkpointer is None or self._checkpointer.done():
            self._checkpointer = asyncio.create_task(self._write_checkpoints())

    async def _write_checkpoints(self) -> None:
        while not self._checkpoint_queue.empty():
            entry = self._checkpoint_queue.get_nowait()
            document_id = entry.key.document_id
            saved = False
            try:
                if self._entries.get(document_id) is not entry or entry.invalidated:
                    continue
                if entry.active:
                    continue  # This document's next completion will schedule another attempt.
                entry.active = True
                try:
                    checkpoint = await self._edits.capture_checkpoint(document_id)
                finally:
                    entry.active = False
                    if entry.invalidated:
                        self._drop(entry)
                    self._arm_expiry()
                if checkpoint is None:
                    continue
                saved = await asyncio.get_running_loop().run_in_executor(
                    self._executor,
                    _run_database,
                    publish_checkpoint,
                    self.worker_id,
                    entry.key,
                    checkpoint,
                )
                if saved:
                    entry.checkpoint_seq = checkpoint.seq
            except (DatabaseError, RoomUnavailable):
                logger.warning("Could not write checkpoint for %s", document_id)
            finally:
                self._checkpoint_pending.remove(document_id)
                self._checkpoint_queue.task_done()
                if saved and self._entries.get(document_id) is entry:
                    self._schedule_checkpoint(entry)

    async def snapshot(self, document_id: UUID) -> tuple[int, bytes, list[SavedRun]] | None:
        entry = self._entries.get(document_id)
        if entry is None or entry.invalidated:
            return None
        result = await self._edits.snapshot(document_id)
        if self._entries.get(document_id) is entry and not entry.invalidated:
            return result
        return None

    async def drain(self, timeout: float) -> bool:
        self._closed = True
        self._arm_expiry()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        tasks: set[asyncio.Future[Any]] = {flight.task for flight in self._loads.values()}
        if self._quarantine_check is not None:
            tasks.add(self._quarantine_check)
        if self._checkpointer is not None:
            tasks.add(self._checkpointer)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                return False
        if not await self._edits.drain(max(0, deadline - loop.time())):
            return False
        self._entries.clear()
        self._executor.shutdown()
        return True

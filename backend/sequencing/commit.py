"""Guarded editing and first acceptance for verified identities.

The gateway and durable room loader call this service in later tasks. The
current transport does not dispatch public submissions.
"""

import asyncio
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from django.db import DatabaseError, connection, transaction
from django.db.models import DateTimeField, Func

from documents.models import Document
from editing.identity import EditingAccessDenied
from editing.models import DocumentBunch, DocumentOperation, EditingClient
from editing.permissions import document_role
from editing.receipts import PreparedOperation, find_receipt, matches_receipt
from editing.sessions import bound_client
from sync.id_list import IdListError, SavedRun
from sync.protocol import BOUNDS

from .leases import lock_lease
from .recovery import Checkpoint
from .room import DocumentLimitError, RoomState
from .shards import shard_for

EDIT_HELPERS = 4

type Status = Literal[
    "committed",
    "duplicate",
    "submission_gap",
    "invalid_operation",
    "identity_conflict",
    "client_closed",
    "permission_denied",
    "document_quarantined",
    "not_owner",
    "overloaded",
    "temporarily_unavailable",
]


@dataclass(frozen=True)
class VerifiedSubmission:
    document_id: UUID
    user_id: UUID
    client_id: UUID
    credential_hash: bytes = field(repr=False)
    route_epoch: int
    op_id: UUID
    submission_seq: int
    operation: object = field(repr=False)


@dataclass(frozen=True)
class CommitResult:
    status: Status
    seq: int | None = None
    expected_submission_seq: int | None = None
    error_code: str | None = None
    discard_room: bool = field(default=False, repr=False, compare=False)


@dataclass
class _Room:
    epoch: int
    state: RoomState
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _StaleRoom(RuntimeError):
    pass


def _can_edit(document: Document, user_id: UUID) -> bool:
    return document_role(document, user_id) in {"owner", "editor"}


def _check_receipt(
    client: EditingClient, submission: VerifiedSubmission, operation: PreparedOperation
) -> CommitResult | None:
    ordinal = submission.submission_seq
    receipt = find_receipt(client, submission.op_id, ordinal)
    if receipt is not None:
        if matches_receipt(receipt, submission.op_id, ordinal, operation):
            return CommitResult("duplicate", seq=receipt.seq)
        return CommitResult("identity_conflict")
    expected = client.last_submission_seq + 1
    if ordinal < expected:
        return CommitResult("identity_conflict")
    if ordinal > expected:
        return CommitResult("submission_gap", expected_submission_seq=expected)
    return None


def _commit(
    worker_id: UUID,
    room: _Room,
    submission: VerifiedSubmission,
    operation: PreparedOperation | None,
) -> CommitResult:
    shard = shard_for(submission.document_id)
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            cursor.execute(
                "SELECT set_config('synchronous_commit', 'on', true), "
                "set_config('lock_timeout', '500ms', true), "
                "set_config('statement_timeout', '2s', true)"
            )
        lease, now = lock_lease(shard, for_edit=True)
        if lease.owner_id != worker_id or lease.epoch != room.epoch or not lease.active_at(now):
            return CommitResult("not_owner", discard_room=True)

        document = Document.objects.select_for_update().filter(pk=submission.document_id).first()
        if document is None:
            return CommitResult("permission_denied", discard_room=True)
        if document.shard_id != shard:
            raise _StaleRoom()
        authorized = _can_edit(document, submission.user_id)
        if document.quarantined_at is not None:
            return CommitResult(
                "document_quarantined" if authorized else "permission_denied", discard_room=True
            )
        old_seq = room.state.seq
        if old_seq != document.committed_seq:
            raise _StaleRoom()
        if not authorized:
            return CommitResult("permission_denied")

        try:
            client = bound_client(
                document,
                submission.user_id,
                submission.client_id,
                submission.credential_hash,
                lock=True,
            )
        except EditingAccessDenied:
            return CommitResult("permission_denied")
        if client is not None and client.closed_at is not None:
            return CommitResult("client_closed")
        if (
            operation is None
            or type(submission.submission_seq) is not int
            or not 1 <= submission.submission_seq <= BOUNDS["safeInteger"]
        ):
            return CommitResult("invalid_operation")
        if client is None:
            if submission.submission_seq != 1:
                return CommitResult("submission_gap", expected_submission_seq=1)
        else:
            prior_result = _check_receipt(client, submission, operation)
            if prior_result is not None:
                return prior_result
        if old_seq == BOUNDS["safeInteger"]:
            return CommitResult("invalid_operation")

        new_bunch = None
        wire = operation.wire
        try:
            if wire["kind"] == "insert":
                assert operation.content is not None
                new_id = wire["newId"]
                bunch_id = UUID(new_id["bunchId"])
                ownership = DocumentBunch.objects.filter(
                    document=document, bunch_id=bunch_id
                ).first()
                if ownership is None:
                    new_bunch = bunch_id
                elif ownership.editing_client_id != submission.client_id:
                    return CommitResult("invalid_operation")
                plan = room.state.prepare_insert(wire["beforeId"], new_id, operation.content)
            else:
                plan = room.state.prepare_delete(wire["targetIds"])
        except DocumentLimitError:
            return CommitResult("invalid_operation", error_code="document_limit")
        except IdListError:
            return CommitResult("invalid_operation")

        if client is None:
            client = EditingClient.objects.create(
                id=submission.client_id,
                document=document,
                user_id=submission.user_id,
                resume_secret_hash=submission.credential_hash,
            )
        room.state.apply(plan)
        next_seq = old_seq + 1
        ordinal = submission.submission_seq
        DocumentOperation.objects.create(
            document=document,
            editing_client=client,
            seq=next_seq,
            op_id=submission.op_id,
            submission_seq=ordinal,
            op_type=operation.kind,
            payload=operation.metadata,
            content_utf16=operation.content,
        )
        if new_bunch is not None:
            DocumentBunch.objects.create(
                document=document, bunch_id=new_bunch, editing_client=client
            )
        documents_updated = Document.objects.filter(pk=document.pk, committed_seq=old_seq).update(
            committed_seq=next_seq,
            updated_at=Func(function="clock_timestamp", output_field=DateTimeField()),
        )
        clients_updated = EditingClient.objects.filter(
            pk=client.pk, last_submission_seq=ordinal - 1
        ).update(last_submission_seq=ordinal)
        if documents_updated != 1 or clients_updated != 1:
            raise _StaleRoom()
    return CommitResult("committed", seq=next_seq)


def _database_edit(
    worker_id: UUID,
    room: _Room,
    submission: VerifiedSubmission,
    operation: PreparedOperation | None,
) -> CommitResult:
    try:
        return _commit(worker_id, room, submission, operation)
    finally:
        # Connections belong to their worker thread, and retries start with a fresh session.
        connection.close()


class GuardedEdits:
    """One sequencer's rooms and bounded DB executor, owned by one event loop."""

    def __init__(self, worker_id: UUID) -> None:
        self.worker_id = worker_id
        self._rooms: dict[UUID, _Room] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=EDIT_HELPERS + 1, thread_name_prefix="document-edit"
        )
        self._active = 0
        self._started: dict[UUID, float] = {}
        self._probe: asyncio.Future[None] | None = None
        self._closed = False
        self._idle = asyncio.Event()
        self._idle.set()

    async def probe(self, window: float) -> bool:
        """Reserve a probe slot and detect an edit lane at capacity without progress."""
        loop = asyncio.get_running_loop()
        if self._closed or (
            len(self._started) >= EDIT_HELPERS
            and loop.time() - max(self._started.values()) >= window
        ):
            return False
        if self._probe is None or self._probe.done():
            self._probe = loop.run_in_executor(self._executor, _check_edit_connection)
            self._probe.add_done_callback(_observe_future)
        await asyncio.wait_for(asyncio.shield(self._probe), window)
        return True

    def install_room(
        self,
        document_id: UUID,
        epoch: int,
        seq: int = 0,
        text_utf16: bytes = b"",
        runs: Sequence[SavedRun] = (),
    ) -> None:
        """Install an exclusively owned baseline after trusted recovery or test seeding."""
        self.adopt_room(document_id, epoch, RoomState(seq, text_utf16, list(runs)))

    def adopt_room(self, document_id: UUID, epoch: int, state: RoomState) -> None:
        """Transfer exclusive ownership of a recovered room to the sequencer loop."""
        if self._closed:
            raise RuntimeError("Sequencer is closed")
        if document_id in self._rooms:
            raise RuntimeError("Room already installed")
        if type(epoch) is not int or not 1 <= epoch <= BOUNDS["safeInteger"]:
            raise ValueError("Invalid shard epoch")
        self._rooms[document_id] = _Room(epoch, state)

    def has_room(self, document_id: UUID) -> bool:
        return document_id in self._rooms

    def evict_room(self, document_id: UUID) -> bool:
        room = self._rooms.get(document_id)
        if room is not None:
            if room.lock.locked():
                return False
            del self._rooms[document_id]
        return True

    async def capture_checkpoint(self, document_id: UUID) -> Checkpoint | None:
        room = self._rooms.get(document_id)
        if room is None:
            return None
        async with room.lock:
            if self._rooms.get(document_id) is not room:
                return None
            state = room.state
            return Checkpoint(state.seq, tuple(state.text), state.ids.save())

    async def snapshot(self, document_id: UUID) -> tuple[int, bytes, list[SavedRun]] | None:
        room = self._rooms.get(document_id)
        if room is None:
            return None
        async with room.lock:
            return room.state.snapshot() if self._rooms.get(document_id) is room else None

    async def submit(self, submission: VerifiedSubmission) -> CommitResult:
        document_id = submission.document_id
        room = self._rooms.get(document_id)
        if self._closed or room is None:
            return CommitResult("temporarily_unavailable")
        if room.epoch != submission.route_epoch:
            return CommitResult("not_owner")
        if room.lock.locked() or self._active == EDIT_HELPERS:
            return CommitResult("overloaded")
        operation = PreparedOperation.prepare(submission.operation)
        async with room.lock:
            if self._closed or self._rooms.get(document_id) is not room:
                return CommitResult("temporarily_unavailable")
            if self._active == EDIT_HELPERS:
                return CommitResult("overloaded")
            self._active += 1
            self._started[document_id] = asyncio.get_running_loop().time()
            self._idle.clear()
            cancelled = False
            evict = True
            try:
                future = asyncio.get_running_loop().run_in_executor(
                    self._executor, _database_edit, self.worker_id, room, submission, operation
                )
                while True:
                    try:
                        result = await asyncio.shield(future)
                        break
                    except asyncio.CancelledError:
                        # Repeated caller cancellation must never release a live thread's room.
                        if future.cancelled():
                            raise
                        cancelled = True
                if result.status == "committed":
                    assert result.seq is not None
                    room.state.seq = result.seq
                evict = result.discard_room
                return result
            except (DatabaseError, _StaleRoom):
                return CommitResult("temporarily_unavailable")
            finally:
                self._active -= 1
                del self._started[document_id]
                if not self._active:
                    self._idle.set()
                if evict or cancelled:
                    del self._rooms[document_id]
                if cancelled:
                    raise asyncio.CancelledError

    async def drain(self, timeout: float) -> bool:
        """Stop admitting edits and wait up to the process shutdown deadline.

        On expiry the supervisor must terminate the process. Active helpers
        retain their room locks until they finish or the process exits.
        """
        self._closed = True
        deadline = asyncio.get_running_loop().time() + timeout
        if not self._idle.is_set():
            try:
                await asyncio.wait_for(self._idle.wait(), timeout)
            except TimeoutError:
                return False
        if self._probe is not None and not self._probe.done():
            _, pending = await asyncio.wait(
                [self._probe], timeout=max(0, deadline - asyncio.get_running_loop().time())
            )
            if pending:
                return False
        self.close()
        return True

    def close(self) -> None:
        if self._active or (self._probe is not None and not self._probe.done()):
            raise RuntimeError("Database helpers are still running")
        self._closed = True
        self._rooms.clear()
        self._executor.shutdown()


def _check_edit_connection() -> None:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    finally:
        connection.close()


def _observe_future[T](future: asyncio.Future[T]) -> None:
    if not future.cancelled():
        future.exception()

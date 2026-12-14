"""Guarded editing for verified, already registered identities.

The gateway and durable room loader call this service in later tasks. The
current transport does not dispatch public submissions.
"""

import asyncio
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from hmac import compare_digest
from typing import Literal
from uuid import UUID

from django.db import DatabaseError, connection, transaction
from django.db.models import DateTimeField, Func, Q

from accounts.models import User, Workspace
from documents.models import Document, DocumentPermission, GrantRole
from editing.models import DocumentBunch, DocumentOperation, EditingClient
from sync.id_list import IdListError, SavedRun
from sync.protocol import BOUNDS, Operation, ProtocolError, decode_operation, operation_storage

from .leases import lock_lease
from .room import RoomState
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
    discard_room: bool = field(default=False, repr=False, compare=False)


@dataclass(frozen=True)
class _Operation:
    wire: Operation
    kind: str
    metadata: dict[str, object]
    content: bytes | None

    @classmethod
    def prepare(cls, value: object) -> "_Operation | None":
        try:
            # Copy only the bounded wire operation before giving it to the thread.
            wire = deepcopy(decode_operation(value))
            kind, metadata, content = operation_storage(wire)
        except ProtocolError:
            return None
        return cls(wire, kind, metadata, content)


@dataclass
class _Room:
    epoch: int
    state: RoomState
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _StaleRoom(RuntimeError):
    pass


def _can_edit(document: Document, user_id: UUID) -> bool:
    if not User.objects.filter(pk=user_id, is_active=True).exists():
        return False
    return (
        Workspace.objects.filter(pk=document.workspace_id, owner_id=user_id).exists()
        or DocumentPermission.objects.filter(
            document=document, user_id=user_id, role=GrantRole.EDITOR
        ).exists()
    )


def _check_receipt(
    client: EditingClient, submission: VerifiedSubmission, operation: _Operation
) -> CommitResult | None:
    ordinal = submission.submission_seq
    operations = DocumentOperation.objects.filter(
        document_id=client.document_id, editing_client=client
    )
    receipt = operations.filter(Q(op_id=submission.op_id) | Q(submission_seq=ordinal)).first()
    if receipt is not None:
        if (
            receipt.op_id == submission.op_id
            and receipt.submission_seq == ordinal
            and receipt.op_type == operation.kind
            and receipt.payload == operation.metadata
            and receipt.content_utf16 == operation.content
        ):
            return CommitResult("duplicate", seq=receipt.seq)
        return CommitResult("identity_conflict")
    expected = client.last_submission_seq + 1
    if ordinal < expected:
        return CommitResult("identity_conflict")
    if ordinal > expected:
        return CommitResult("submission_gap", expected_submission_seq=expected)
    return None


def _commit(
    worker_id: UUID, room: _Room, submission: VerifiedSubmission, operation: _Operation | None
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

        client = (
            EditingClient.objects.select_for_update()
            .filter(pk=submission.client_id, document=document, user_id=submission.user_id)
            .first()
        )
        if client is None or not compare_digest(
            client.resume_secret_hash, submission.credential_hash
        ):
            return CommitResult("permission_denied")
        if client.closed_at is not None:
            return CommitResult("client_closed")
        if (
            operation is None
            or type(submission.submission_seq) is not int
            or not 1 <= submission.submission_seq <= BOUNDS["safeInteger"]
        ):
            return CommitResult("invalid_operation")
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
                elif ownership.editing_client_id != client.pk:
                    return CommitResult("invalid_operation")
                plan = room.state.prepare_insert(wire["beforeId"], new_id, operation.content)
            else:
                plan = room.state.prepare_delete(wire["targetIds"])
        except IdListError:
            return CommitResult("invalid_operation")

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
    worker_id: UUID, room: _Room, submission: VerifiedSubmission, operation: _Operation | None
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
            max_workers=EDIT_HELPERS, thread_name_prefix="document-edit"
        )
        self._active = 0
        self._closed = False
        self._idle = asyncio.Event()
        self._idle.set()

    def install_room(
        self,
        document_id: UUID,
        epoch: int,
        seq: int = 0,
        text_utf16: bytes = b"",
        runs: Sequence[SavedRun] = (),
    ) -> None:
        """Install an exclusively owned baseline after trusted recovery or test seeding."""
        if self._closed:
            raise RuntimeError("Sequencer is closed")
        if document_id in self._rooms:
            raise RuntimeError("Room already installed")
        if type(epoch) is not int or not 1 <= epoch <= BOUNDS["safeInteger"]:
            raise ValueError("Invalid shard epoch")
        self._rooms[document_id] = _Room(epoch, RoomState(seq, text_utf16, list(runs)))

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
        operation = _Operation.prepare(submission.operation)
        async with room.lock:
            if self._closed or self._rooms.get(document_id) is not room:
                return CommitResult("temporarily_unavailable")
            if self._active == EDIT_HELPERS:
                return CommitResult("overloaded")
            self._active += 1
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
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except TimeoutError:
            return False
        self.close()
        return True

    def close(self) -> None:
        if self._active:
            raise RuntimeError("Database helpers are still running")
        self._closed = True
        self._rooms.clear()
        self._executor.shutdown()

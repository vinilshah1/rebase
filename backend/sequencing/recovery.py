"""Load durable rooms and publish checkpoints under the shard and document guard."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from django.db import connection, transaction
from django.db.models import Func, IntegerField, TextField
from django.db.models.functions import Cast

from documents.access import invalidate_on_commit
from documents.models import Document
from editing.models import DocumentOperation, DocumentSnapshot
from sync.id_list import IdListError, SavedRun
from sync.protocol import BOUNDS, SNAPSHOT_FORMAT, ProtocolError, operation_from_storage

from .leases import database_time, lock_lease
from .models import ShardOwnership
from .room import RoomInvariantError, RoomState
from .shards import shard_for

logger = logging.getLogger(__name__)
TAIL_PAGE = 128
type UnavailableStatus = Literal[
    "not_owner", "permission_denied", "document_quarantined", "temporarily_unavailable"
]


class RoomUnavailable(Exception):
    status: UnavailableStatus

    def __init__(self, status: UnavailableStatus) -> None:
        self.status = status
        super().__init__(status)


class CorruptHistory(Exception):
    pass


@dataclass(frozen=True)
class RoomKey:
    document_id: UUID
    epoch: int


@dataclass(frozen=True)
class RecoveredRoom:
    state: RoomState
    checkpoint_seq: int


@dataclass(frozen=True)
class Checkpoint:
    seq: int
    units: tuple[str, ...]
    runs: list[SavedRun]


def _guarded_document(worker_id: UUID, key: RoomKey) -> tuple[Document, datetime]:
    shard = shard_for(key.document_id)
    lease, now = lock_lease(shard, for_edit=True)
    if lease.owner_id != worker_id or lease.epoch != key.epoch or not lease.active_at(now):
        raise RoomUnavailable("not_owner")
    document = Document.objects.select_for_update().filter(pk=key.document_id).first()
    if document is None:
        raise RoomUnavailable("permission_denied")
    if document.shard_id != shard:
        raise RoomUnavailable("temporarily_unavailable")
    return document, now


def _read_baseline(worker_id: UUID, key: RoomKey, *, repair: bool) -> tuple[RecoveredRoom, int]:
    shard = shard_for(key.document_id)
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        lease = (
            ShardOwnership.objects.filter(pk=shard)
            .values_list("owner_id", "epoch", "lease_expires_at")
            .first()
        )
        if lease is None or lease[0] != worker_id or lease[1] != key.epoch:
            raise RoomUnavailable("not_owner")
        expires_at = cast(datetime | None, lease[2])
        if expires_at is None or expires_at <= database_time():
            raise RoomUnavailable("not_owner")
        document = Document.objects.filter(pk=key.document_id).first()
        if document is None:
            raise RoomUnavailable("permission_denied")
        if document.shard_id != shard:
            raise RoomUnavailable("temporarily_unavailable")
        if document.quarantined_at is not None and not repair:
            raise RoomUnavailable("document_quarantined")

        high_water = document.committed_seq
        if not repair:
            snapshots = DocumentSnapshot.objects.filter(document=document, seq__lte=high_water)
            candidates = list(snapshots.order_by("-seq").values_list("seq", flat=True)[:2])
            for seq in candidates:
                snapshot = (
                    snapshots.annotate(
                        json_bytes=Func(
                            Cast("id_list_state", TextField()),
                            function="octet_length",
                            output_field=IntegerField(),
                        )
                    )
                    .filter(seq=seq, json_bytes__lte=BOUNDS["snapshotBytes"])
                    .first()
                )
                try:
                    if snapshot is None or snapshot.format_version != SNAPSHOT_FORMAT:
                        raise ProtocolError("Unsupported snapshot format")
                    state = RoomState(seq, bytes(snapshot.text_utf16), snapshot.id_list_state)
                except (ProtocolError, IdListError):
                    logger.warning(
                        "Discarded invalid checkpoint for %s at sequence %s", key.document_id, seq
                    )
                else:
                    return RecoveredRoom(state, seq), high_water
        return RecoveredRoom(RoomState(0, b"", []), 0), high_water


def _replay(document_id: UUID, state: RoomState, high_water: int) -> None:
    # The tail below the observed watermark is immutable. Page it outside the
    # baseline transaction so a large history cannot hold a DB snapshot open.
    while state.seq < high_water:
        page = list(
            DocumentOperation.objects.filter(
                document_id=document_id, seq__gt=state.seq, seq__lte=high_water
            ).order_by("seq")[:TAIL_PAGE]
        )
        if not page:
            raise CorruptHistory()
        for row in page:
            if row.seq != state.seq + 1:
                raise CorruptHistory()
            try:
                operation = operation_from_storage(row.op_type, row.payload, row.content_utf16)
                if operation["kind"] == "insert":
                    assert row.content_utf16 is not None
                    plan = state.prepare_insert(
                        operation["beforeId"], operation["newId"], bytes(row.content_utf16)
                    )
                else:
                    plan = state.prepare_delete(operation["targetIds"])
                state.apply(plan)
            except (ProtocolError, IdListError, RoomInvariantError) as exc:
                raise CorruptHistory() from exc
            state.seq = row.seq


def _record_quarantine(worker_id: UUID, key: RoomKey, high_water: int) -> None:
    with transaction.atomic(durable=True):
        document, now = _guarded_document(worker_id, key)
        if document.committed_seq != high_water:
            raise RoomUnavailable("temporarily_unavailable")
        if document.quarantined_at is None:
            document.quarantined_at = now
            document.save(update_fields=["quarantined_at"])
            invalidate_on_commit(document.pk)
    logger.error(
        "Quarantined corrupt editing history for %s at sequence %s", key.document_id, high_water
    )


def recover_room(worker_id: UUID, key: RoomKey) -> RecoveredRoom:
    recovered, high_water = _read_baseline(worker_id, key, repair=False)
    try:
        _replay(key.document_id, recovered.state, high_water)
    except CorruptHistory:
        _record_quarantine(worker_id, key, high_water)
        raise RoomUnavailable("document_quarantined") from None
    with transaction.atomic(durable=True):
        document, _ = _guarded_document(worker_id, key)
        if document.quarantined_at is not None:
            raise RoomUnavailable("document_quarantined")
        if document.committed_seq != high_water:
            raise RoomUnavailable("temporarily_unavailable")
    return recovered


def publish_checkpoint(worker_id: UUID, key: RoomKey, checkpoint: Checkpoint) -> bool:
    text = "".join(checkpoint.units).encode("utf-16-le", "surrogatepass")
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        cursor.execute("SET LOCAL synchronous_commit = on")
        document, _ = _guarded_document(worker_id, key)
        if document.quarantined_at is not None or checkpoint.seq > document.committed_seq:
            return False
        snapshots = DocumentSnapshot.objects.filter(document=document)
        latest = snapshots.order_by("-seq").values_list("seq", flat=True).first()
        if latest is not None and checkpoint.seq <= latest:
            return False
        DocumentSnapshot.objects.create(
            document=document,
            seq=checkpoint.seq,
            text_utf16=text,
            id_list_state=checkpoint.runs,
            format_version=SNAPSHOT_FORMAT,
        )
        retained = list(snapshots.order_by("-seq").values_list("seq", flat=True)[:2])
        snapshots.exclude(seq__in=retained).delete()
    return True


def clear_quarantine(worker_id: UUID, key: RoomKey) -> None:
    """Validate a restored log from sequence zero before clearing quarantine."""
    recovered, high_water = _read_baseline(worker_id, key, repair=True)
    _replay(key.document_id, recovered.state, high_water)
    seq, text, runs = recovered.state.snapshot()
    with transaction.atomic(durable=True):
        document, _ = _guarded_document(worker_id, key)
        if document.committed_seq != high_water:
            raise RoomUnavailable("temporarily_unavailable")
        if document.quarantined_at is not None:
            DocumentSnapshot.objects.filter(document=document).delete()
            if seq:
                DocumentSnapshot.objects.create(
                    document=document,
                    seq=seq,
                    text_utf16=text,
                    id_list_state=runs,
                    format_version=SNAPSHOT_FORMAT,
                )
            document.quarantined_at = None
            document.save(update_fields=["quarantined_at"])
            invalidate_on_commit(document.pk)

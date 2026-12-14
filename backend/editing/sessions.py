"""Durable identity progress, receipt recovery and explicit session close."""

from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest
from typing import cast
from uuid import UUID

from django.db import connection, transaction

from documents.access import record_access_change
from documents.models import Document
from sync.protocol import BOUNDS

from .identity import EditingAccessDenied, VerifiedIdentity
from .models import EditingClient
from .permissions import document_role
from .receipts import PreparedOperation, ReceiptHead, find_receipt, matches_receipt


@dataclass(frozen=True)
class EditingProgress:
    high_water: int
    next_submission_seq: int | None
    can_edit: bool
    closed: bool
    receipt_seq: int | None = None
    head_conflict: bool = False


def bound_client(
    document: Document, user_id: UUID, client_id: UUID, credential_hash: bytes, *, lock: bool
) -> EditingClient | None:
    """Find this identity without acquiring locks on another document's clients."""
    if len(credential_hash) != 32:
        raise EditingAccessDenied()
    clients = EditingClient.objects.filter(document=document, user_id=user_id, pk=client_id)
    if lock:
        clients = clients.select_for_update()
    client = clients.first()
    if client is not None:
        if not compare_digest(client.resume_secret_hash, credential_hash):
            raise EditingAccessDenied()
    elif EditingClient.objects.filter(pk=client_id).exists():
        raise EditingAccessDenied()
    return client


def progress_in_snapshot(
    document: Document, identity: VerifiedIdentity, head: ReceiptHead | None = None
) -> EditingProgress:
    """Resolve progress from the caller's authorized, consistent database snapshot."""
    role = document_role(document, identity.user_id)
    if document.pk != identity.document_id or document.quarantined_at is not None or role is None:
        raise EditingAccessDenied()
    client = bound_client(
        document, identity.user_id, identity.client_id, identity.credential_hash, lock=False
    )
    if client is None:
        can_edit = role != "viewer"
        return EditingProgress(
            document.committed_seq,
            1 if can_edit else None,
            can_edit,
            False,
            head_conflict=head is not None and head.submission_seq != 1,
        )

    high_water = document.committed_seq
    expected = client.last_submission_seq + 1
    next_ordinal = expected if expected <= BOUNDS["safeInteger"] else None
    closed = client.closed_at is not None
    can_edit = role != "viewer" and not closed and next_ordinal is not None
    if head is None:
        return EditingProgress(high_water, next_ordinal, can_edit, closed)
    receipt = find_receipt(client, head.op_id, head.submission_seq)
    if receipt is None:
        return EditingProgress(
            high_water,
            next_ordinal,
            can_edit,
            closed,
            head_conflict=head.submission_seq != expected,
        )
    prepared = PreparedOperation.prepare(head.operation)
    if (
        prepared is not None
        and receipt.seq <= high_water
        and matches_receipt(receipt, head.op_id, head.submission_seq, prepared)
    ):
        return EditingProgress(high_water, next_ordinal, can_edit, closed, receipt_seq=receipt.seq)
    return EditingProgress(high_water, next_ordinal, can_edit, closed, head_conflict=True)


def read_progress(identity: VerifiedIdentity, head: ReceiptHead | None = None) -> EditingProgress:
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        document = Document.objects.filter(pk=identity.document_id).first()
        if document is None:
            raise EditingAccessDenied()
        return progress_in_snapshot(document, identity, head)


def close_identity(identity: VerifiedIdentity) -> None:
    with transaction.atomic(durable=True):
        document = Document.objects.select_for_update().filter(pk=identity.document_id).first()
        if document is None or document_role(document, identity.user_id) is None:
            raise EditingAccessDenied()
        client = bound_client(
            document, identity.user_id, identity.client_id, identity.credential_hash, lock=True
        )
        if client is not None and client.closed_at is not None:
            return
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            (closed_at,) = cast(tuple[datetime], cursor.fetchone())
        if client is None:
            EditingClient.objects.create(
                id=identity.client_id,
                document=document,
                user_id=identity.user_id,
                resume_secret_hash=identity.credential_hash,
                closed_at=closed_at,
            )
        else:
            client.closed_at = closed_at
            client.save(update_fields=["closed_at"])
        record_access_change(document)

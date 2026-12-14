"""Recheck the Django session and document ACL on the primary database."""

from dataclasses import dataclass
from typing import cast
from uuid import UUID

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils.crypto import constant_time_compare

from accounts.models import User
from documents.models import Document
from editing.identity import (
    EditingAccessDenied,
    IdentityRateLimited,
    VerifiedIdentity,
    issue_identity,
    verify_identity,
)
from editing.models import DocumentOperation, DocumentSnapshot
from editing.permissions import DocumentRole, document_role
from editing.receipts import ReceiptHead
from editing.sessions import EditingProgress, progress_in_snapshot
from sync.protocol import (
    BOUNDS,
    ProtocolError,
    SavedRun,
    encode_frame,
    operation_from_storage,
    snapshot_from_storage,
)

READ_PAGE = 128


class GatewayDenied(Exception):
    pass


@dataclass(frozen=True)
class Access:
    document: Document
    user_id: UUID
    role: DocumentRole


@dataclass(frozen=True)
class Bootstrap:
    access: Access
    identity: VerifiedIdentity | None
    new_credential: str | None
    progress: EditingProgress
    base: int
    mode: str
    text: bytes
    runs: list[SavedRun]


def access(session_key: str, document_id: UUID) -> Access:
    session = SessionStore(session_key=session_key).load()
    auth_backend = session.get(BACKEND_SESSION_KEY)
    claimed = session.get(SESSION_KEY)
    session_hash = session.get(HASH_SESSION_KEY)
    if (
        auth_backend not in settings.AUTHENTICATION_BACKENDS
        or not isinstance(claimed, str)
        or not isinstance(session_hash, str)
        or not session_hash
    ):
        raise GatewayDenied("permission_denied")
    try:
        user = User.objects.filter(pk=UUID(claimed), is_active=True).first()
    except (TypeError, ValueError, ValidationError):
        raise GatewayDenied("permission_denied") from None
    if user is None or not (
        constant_time_compare(session_hash, user.get_session_auth_hash())
        or any(
            constant_time_compare(session_hash, key)
            for key in user.get_session_auth_fallback_hash()
        )
    ):
        raise GatewayDenied("permission_denied")
    document = Document.objects.filter(pk=document_id).first()
    if document is None:
        raise GatewayDenied("permission_denied")
    role = document_role(document, user.pk)
    if role is None:
        raise GatewayDenied("permission_denied")
    if document.quarantined_at is not None:
        raise GatewayDenied("document_quarantined")
    return Access(document, user.pk, role)


def bootstrap(session_key: str, document_id: UUID, hello: dict[str, object], ip: str) -> Bootstrap:
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        allowed = access(session_key, document_id)
        document, user_id = allowed.document, allowed.user_id
        identity = None
        credential = None
        try:
            if "clientId" in hello:
                identity = verify_identity(
                    document_id,
                    user_id,
                    UUID(cast(str, hello["clientId"])),
                    cast(str, hello["resumeSecret"]),
                )
            elif allowed.role != "viewer":
                issued = issue_identity(document_id, user_id, ip)
                if issued is not None:
                    credential = issued.credential
                    identity = verify_identity(document_id, user_id, issued.client_id, credential)
            head = cast(dict[str, object] | None, hello.get("head"))
            receipt_head = (
                None
                if head is None
                else ReceiptHead(
                    UUID(cast(str, head["opId"])),
                    cast(int, head["submissionSeq"]),
                    head["op"],
                )
            )
            progress = (
                EditingProgress(document.committed_seq, None, False, False)
                if identity is None
                else progress_in_snapshot(document, identity, receipt_head)
            )
        except EditingAccessDenied:
            raise GatewayDenied("invalid_resume") from None
        except IdentityRateLimited:
            raise GatewayDenied("temporarily_unavailable") from None

        last_seq = cast(int | None, hello.get("lastSeq"))
        if (
            hello["hasConfirmedState"] is True
            and last_seq is not None
            and 0 <= last_seq <= document.committed_seq
        ):
            return Bootstrap(allowed, identity, credential, progress, last_seq, "delta", b"", [])
        snapshots = DocumentSnapshot.objects.filter(
            document=document, seq__lte=document.committed_seq
        )
        for seq in snapshots.order_by("-seq").values_list("seq", flat=True)[:2]:
            snapshot = snapshots.get(seq=seq)
            text = bytes(snapshot.text_utf16)
            try:
                runs = snapshot_from_storage(text, snapshot.id_list_state, snapshot.format_version)
            except ProtocolError:
                continue
            return Bootstrap(allowed, identity, credential, progress, seq, "full", text, runs)
        return Bootstrap(allowed, identity, credential, progress, 0, "full", b"", [])


def read_events(
    session_key: str,
    document_id: UUID,
    last: int,
    high_water: int | None,
    client_id: UUID | None,
) -> tuple[Access, int, list[dict[str, object]]]:
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        allowed = access(session_key, document_id)
        target = allowed.document.committed_seq if high_water is None else high_water
        if target > allowed.document.committed_seq or last > target:
            raise GatewayDenied("temporarily_unavailable")
        rows = list(
            DocumentOperation.objects.filter(
                document_id=document_id,
                seq__gt=last,
                seq__lte=target,
            ).order_by("seq")[:READ_PAGE]
        )
        if last < target and not rows:
            raise GatewayDenied("temporarily_unavailable")
        events: list[dict[str, object]] = []
        encoded = 0
        for row in rows:
            if row.seq != last + len(events) + 1:
                raise GatewayDenied("temporarily_unavailable")
            try:
                op = operation_from_storage(row.op_type, row.payload, row.content_utf16)
            except ProtocolError:
                raise GatewayDenied("temporarily_unavailable") from None
            event: dict[str, object] = {"type": "committed", "seq": row.seq, "op": op}
            if client_id is not None and row.editing_client_id == client_id:
                event["ownReceipt"] = {"opId": str(row.op_id), "submissionSeq": row.submission_seq}
            size = len(encode_frame(event, "server"))
            if encoded + size > 4 * BOUNDS["frameBytes"]:
                break
            encoded += size
            events.append(event)
        return allowed, target, events

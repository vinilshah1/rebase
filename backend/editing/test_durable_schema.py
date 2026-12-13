from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.test import Client
from django.utils import timezone

if not apps.is_installed("editing"):
    pytest.skip("Requires the migrated PostgreSQL production settings", allow_module_level=True)

from accounts.models import User, Workspace  # noqa: E402
from documents import views  # noqa: E402
from documents.models import Document, DocumentPermission  # noqa: E402
from editing.models import (  # noqa: E402
    DocumentBunch,
    DocumentOperation,
    DocumentSnapshot,
    EditingClient,
)
from sequencing.shards import shard_for  # noqa: E402
from sync.protocol import (  # noqa: E402
    decode_snapshot,
    encode_text,
    operation_from_storage,
    operation_storage,
    snapshot_from_storage,
)

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def new_document(workspace: Workspace, title: str) -> Document:
    document_id = uuid4()
    return Document.objects.create(
        id=document_id, workspace=workspace, shard_id=shard_for(document_id), title=title
    )


def user(name: str) -> User:
    return User.objects.create(username=name, email=f"{name}@example.test")


def editing_client(document: Document, owner: User, *, closed: bool = False) -> EditingClient:
    return EditingClient.objects.create(
        document=document,
        user=owner,
        resume_secret_hash=bytes(range(32)),
        closed_at=timezone.now() if closed else None,
    )


def populate(document: Document, owner: User, editor: User) -> None:
    closed = editing_client(document, owner, closed=True)
    other = editing_client(document, editor)
    bunch_id = uuid4()
    DocumentBunch.objects.create(document=document, bunch_id=bunch_id, editing_client=closed)
    DocumentPermission.objects.create(document=document, user=editor, role="editor")
    content = "😀\ud800\0\n"
    operation = {
        "kind": "insert",
        "beforeId": None,
        "newId": {"bunchId": str(bunch_id), "counter": 1},
        "count": 5,
        "contentB64": encode_text(content),
    }
    kind, payload, raw = operation_storage(operation)
    assert operation_from_storage(kind, payload, raw) == operation
    DocumentOperation.objects.create(
        document=document,
        seq=1,
        editing_client=closed,
        op_id=uuid4(),
        submission_seq=1,
        op_type=kind,
        payload=payload,
        content_utf16=raw,
    )
    delete = {"kind": "delete", "targetIds": [{"bunchId": str(bunch_id), "counter": 1}]}
    kind, payload, raw = operation_storage(delete)
    DocumentOperation.objects.create(
        document=document,
        seq=2,
        editing_client=other,
        op_id=uuid4(),
        submission_seq=1,
        op_type=kind,
        payload=payload,
        content_utf16=raw,
    )
    initial_runs = [
        {"bunchId": str(bunch_id), "startCounter": 1, "count": 5, "isDeleted": False},
    ]
    text, runs = decode_snapshot(encode_text(content), initial_runs, 1)
    DocumentSnapshot.objects.create(
        document=document,
        seq=1,
        text_utf16=text,
        id_list_state=runs,
    )
    text, runs = decode_snapshot(
        encode_text("\ude00\ud800\0\n"),
        [
            {"bunchId": str(bunch_id), "startCounter": 1, "count": 1, "isDeleted": True},
            {"bunchId": str(bunch_id), "startCounter": 2, "count": 4, "isDeleted": False},
        ],
        1,
    )
    DocumentSnapshot.objects.create(
        document=document,
        seq=2,
        text_utf16=text,
        id_list_state=runs,
    )
    Document.objects.filter(pk=document.pk).update(
        committed_seq=2,
        quarantined_at=timezone.now(),
    )


def counts(document_id: UUID) -> tuple[int, int, int, int, int, int]:
    return (
        Document.objects.filter(pk=document_id).count(),
        EditingClient.objects.filter(document_id=document_id).count(),
        DocumentBunch.objects.filter(document_id=document_id).count(),
        DocumentOperation.objects.filter(document_id=document_id).count(),
        DocumentSnapshot.objects.filter(document_id=document_id).count(),
        DocumentPermission.objects.filter(document_id=document_id).count(),
    )


def test_permanent_deletion_removes_all_durable_records_atomically() -> None:
    owner, editor = user("owner"), user("editor")
    workspace = Workspace.objects.create(owner=owner, name="Personal")
    Workspace.objects.create(owner=editor, name="Personal")
    document = new_document(workspace, "Remove")
    keep = new_document(workspace, "Keep")
    populate(document, owner, editor)
    populate(keep, owner, editor)
    document_id: UUID = document.pk
    keep_id: UUID = keep.pk
    route = f"/api/v1/documents/{document_id}"

    def delete(signed_in: User) -> int:
        client = Client(HTTP_HOST=settings.TURNSTILE_HOSTNAME, enforce_csrf_checks=True)
        client.force_login(signed_in)
        csrf = client.get("/api/v1/auth/csrf", secure=True).json()["csrfToken"]
        return client.delete(
            route,
            secure=True,
            HTTP_ORIGIN=settings.PUBLIC_ORIGIN,
            HTTP_X_CSRFTOKEN=csrf,
        ).status_code

    assert delete(editor) == 404
    expected = (1, 2, 1, 2, 2, 1)
    assert counts(document_id) == expected
    schedule = views.invalidate_on_commit

    def fail_after_cleanup(deleted_id: UUID) -> None:
        assert counts(deleted_id) == (0, 0, 0, 0, 0, 0)
        schedule(deleted_id)
        raise OperationalError("injected rollback")

    with (
        patch("documents.views.invalidate_on_commit", side_effect=fail_after_cleanup),
        patch("documents.access._publish_access_hint") as publish,
    ):
        assert delete(owner) == 503
        publish.assert_not_called()
    assert counts(document_id) == expected

    with patch("documents.access._publish_access_hint") as publish:
        assert delete(owner) == 204
        publish.assert_called_once_with(document_id)
    assert counts(document_id) == (0, 0, 0, 0, 0, 0)
    assert counts(keep_id) == expected
    snapshots = list(DocumentSnapshot.objects.filter(document_id=keep_id).order_by("seq"))
    latest = snapshots[-1]
    saved = snapshot_from_storage(latest.text_utf16, latest.id_list_state, latest.format_version)
    assert saved[0]["isDeleted"] is True
    assert delete(owner) == 404
    with pytest.raises(IntegrityError), transaction.atomic():
        EditingClient.objects.create(
            document_id=document_id,
            user=owner,
            resume_secret_hash=b"x" * 32,
        )
    assert counts(document_id) == (0, 0, 0, 0, 0, 0)


def test_scoped_constraints_receipt_uniqueness_and_immutable_rows() -> None:
    owner = user("owner")
    workspace = Workspace.objects.create(owner=owner, name="Personal")
    document = new_document(workspace, "First")
    unrelated = new_document(workspace, "Second")
    client = editing_client(document, owner)
    other = editing_client(unrelated, owner)
    bunch = uuid4()
    payload = {"targetIds": [{"bunchId": str(bunch), "counter": 1}]}
    common = {"document": document, "op_type": "delete", "payload": payload}
    op_id = uuid4()
    operation = DocumentOperation.objects.create(
        **common,
        seq=1,
        editing_client=client,
        submission_seq=1,
        op_id=op_id,
    )
    DocumentBunch.objects.create(document=document, bunch_id=bunch, editing_client=client)
    DocumentSnapshot.objects.create(document=document, seq=1, text_utf16=b"", id_list_state=[])

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentBunch.objects.create(document=document, bunch_id=uuid4(), editing_client=other)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            **common,
            seq=2,
            editing_client=other,
            submission_seq=2,
            op_id=uuid4(),
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            **common,
            seq=2,
            editing_client=client,
            submission_seq=2,
            op_id=op_id,
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            **common,
            seq=2,
            editing_client=client,
            submission_seq=1,
            op_id=uuid4(),
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            **common,
            seq=0,
            editing_client=client,
            submission_seq=2,
            op_id=uuid4(),
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            **common,
            seq=2,
            editing_client=client,
            submission_seq=2,
            op_id=uuid4(),
            content_utf16=b"aa",
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.create(
            document=document,
            seq=2,
            editing_client=client,
            submission_seq=2,
            op_id=uuid4(),
            op_type="insert",
            payload={"beforeId": None, "newId": {}, "count": 2},
            content_utf16=b"a\0",
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        EditingClient.objects.create(document=document, user=owner, resume_secret_hash=b"short")

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentSnapshot.objects.create(
            document=document,
            seq=2,
            text_utf16=b"odd",
            id_list_state=[],
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentBunch.objects.filter(document=document).update(editing_client=other)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentOperation.objects.filter(pk=operation.pk).update(submission_seq=3)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentSnapshot.objects.filter(document=document).update(text_utf16=b"x\0")

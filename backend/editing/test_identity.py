import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.core.signing import b62_encode
from django.db import OperationalError
from django.test import Client, override_settings

if not apps.is_installed("editing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from accounts import throttle  # noqa: E402
from accounts.models import User, Workspace  # noqa: E402
from documents.models import Document, DocumentPermission  # noqa: E402
from editing.identity import (  # noqa: E402
    IDENTITY_LIFETIME,
    EditingAccessDenied,
    VerifiedIdentity,
    issue_identity,
    verify_identity,
)
from editing.models import DocumentBunch, DocumentOperation, EditingClient  # noqa: E402
from editing.receipts import ReceiptHead  # noqa: E402
from editing.sessions import close_identity, read_progress  # noqa: E402
from sequencing import commit  # noqa: E402
from sequencing.commit import CommitResult, GuardedEdits, VerifiedSubmission  # noqa: E402
from sequencing.leases import acquire_shard  # noqa: E402
from sequencing.models import SequencerWorker  # noqa: E402
from sequencing.shards import shard_for  # noqa: E402
from sequencing.test_guarded_commit import (  # noqa: E402
    backend_pid,
    on_database_thread,
    wait_for_lock,
)
from sync.protocol import encode_text  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


@dataclass(frozen=True)
class Scenario:
    document: Document
    editor: User
    viewer: User
    credential: str
    identity: VerifiedIdentity
    worker: UUID
    epoch: int
    bunch: UUID

    def submission(self, ordinal: int = 1) -> VerifiedSubmission:
        return VerifiedSubmission(
            self.document.pk,
            self.editor.pk,
            self.identity.client_id,
            self.identity.credential_hash,
            self.epoch,
            uuid4(),
            ordinal,
            {
                "kind": "insert",
                "beforeId": None,
                "newId": {"bunchId": str(self.bunch), "counter": 0},
                "count": 2,
                "contentB64": encode_text("\ud800\0"),
            },
        )

    def service(self) -> GuardedEdits:
        service = GuardedEdits(self.worker)
        service.install_room(self.document.pk, self.epoch)
        return service

    def close_using_http(self, credential: str | None = None) -> int:
        client = Client(enforce_csrf_checks=True, HTTP_HOST=settings.TURNSTILE_HOSTNAME)
        client.force_login(self.editor)
        client.get("/api/v1/auth/csrf", secure=True)
        csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(
            f"/api/v1/documents/{self.document.pk}/editing-clients/{self.identity.client_id}/close",
            {"resumeSecret": self.credential if credential is None else credential},
            "application/json",
            secure=True,
            headers={"Origin": settings.PUBLIC_ORIGIN, "X-CSRFToken": csrf},
        )
        return response.status_code


@pytest.fixture
def scenario() -> Scenario:
    throttle._buckets.clear()  # pyright: ignore[reportPrivateUsage]
    owner = User.objects.create(username="owner", email="owner@example.test")
    editor = User.objects.create(username="editor", email="editor@example.test")
    viewer = User.objects.create(username="viewer", email="viewer@example.test")
    workspace = Workspace.objects.create(owner=owner, name="Personal")
    document_id = uuid4()
    document = Document.objects.create(
        id=document_id, workspace=workspace, title="Document", shard_id=shard_for(document_id)
    )
    DocumentPermission.objects.create(document=document, user=editor, role="editor")
    DocumentPermission.objects.create(document=document, user=viewer, role="viewer")
    worker = SequencerWorker.objects.create()
    epoch = acquire_shard(worker.pk, document.shard_id)
    issued = issue_identity(document.pk, editor.pk, "192.0.2.10")
    assert issued is not None and epoch is not None
    identity = verify_identity(document.pk, editor.pk, issued.client_id, issued.credential)
    return Scenario(
        document, editor, viewer, issued.credential, identity, worker.pk, epoch, uuid4()
    )


def test_credential_binding_rotation_expiration_and_viewer(scenario: Scenario) -> None:
    identity = scenario.identity
    document = scenario.document
    assert issue_identity(document.pk, scenario.viewer.pk, "192.0.2.11") is None
    assert not EditingClient.objects.exists()
    assert read_progress(identity).next_submission_seq == 1
    for document_id, user_id, client_id, credential in (
        (uuid4(), identity.user_id, identity.client_id, scenario.credential),
        (document.pk, scenario.viewer.pk, identity.client_id, scenario.credential),
        (document.pk, identity.user_id, uuid4(), scenario.credential),
        (document.pk, identity.user_id, identity.client_id, scenario.credential + "a"),
    ):
        with pytest.raises(EditingAccessDenied):
            verify_identity(document_id, user_id, client_id, credential)
    with override_settings(
        EDITING_SIGNING_KEY="new-key-for-editing-identity-verification",
        EDITING_SIGNING_KEY_FALLBACKS=[settings.EDITING_SIGNING_KEY],
    ):
        assert (
            verify_identity(document.pk, identity.user_id, identity.client_id, scenario.credential)
            == identity
        )

    old = b62_encode(int(time.time() - IDENTITY_LIFETIME.total_seconds() - 5))
    with patch("django.core.signing.TimestampSigner.timestamp", return_value=old):
        expired = issue_identity(document.pk, scenario.editor.pk, "192.0.2.10")
    assert expired is not None
    with pytest.raises(EditingAccessDenied):
        verify_identity(document.pk, identity.user_id, expired.client_id, expired.credential)
    assert not EditingClient.objects.exists()


def test_first_rejections_leave_no_client_and_commit_is_atomic(scenario: Scenario) -> None:
    service = scenario.service()
    submission = scenario.submission()
    try:
        assert asyncio.run(service.submit(scenario.submission(2))) == CommitResult(
            "submission_gap", expected_submission_seq=1
        )
        invalid = replace(
            submission,
            operation={"kind": "delete", "targetIds": [{"bunchId": str(uuid4()), "counter": 0}]},
        )
        assert asyncio.run(service.submit(invalid)).status == "invalid_operation"
        assert not EditingClient.objects.exists()
        with patch.object(DocumentBunch.objects, "create", side_effect=OperationalError()):
            assert asyncio.run(service.submit(submission)).status == "temporarily_unavailable"
        assert not EditingClient.objects.exists()
        assert not DocumentOperation.objects.exists()
        assert not DocumentBunch.objects.exists()
        service.install_room(scenario.document.pk, scenario.epoch)
        assert asyncio.run(service.submit(submission)) == CommitResult("committed", seq=1)
    finally:
        service.close()
    client = EditingClient.objects.get()
    assert client.pk == scenario.identity.client_id
    assert client.resume_secret_hash == scenario.identity.credential_hash
    assert client.last_submission_seq == 1


def test_read_receipt_after_close_and_downgrade(scenario: Scenario) -> None:
    submission = scenario.submission()
    head = ReceiptHead(submission.op_id, submission.submission_seq, submission.operation)
    service = scenario.service()
    try:
        assert asyncio.run(service.submit(submission)).status == "committed"
        assert asyncio.run(service.submit(submission)) == CommitResult("duplicate", seq=1)
        receipt = read_progress(scenario.identity, head)
        assert receipt.receipt_seq == 1 and receipt.next_submission_seq == 2
        assert read_progress(scenario.identity, replace(head, op_id=uuid4())).head_conflict

        DocumentPermission.objects.filter(document=scenario.document, user=scenario.editor).update(
            role="viewer"
        )
        receipt = read_progress(scenario.identity, head)
        assert receipt.receipt_seq == 1 and not receipt.can_edit
        assert scenario.close_using_http() == 204
        receipt = read_progress(scenario.identity, head)
        assert receipt.receipt_seq == 1 and receipt.closed and not receipt.can_edit
        assert asyncio.run(service.submit(scenario.submission(2))).status == "permission_denied"
        DocumentPermission.objects.filter(document=scenario.document, user=scenario.editor).delete()
        with pytest.raises(EditingAccessDenied):
            read_progress(scenario.identity, head)
    finally:
        service.close()


def test_http_close_is_csrf_protected_and_idempotent_for_an_unused_identity(
    scenario: Scenario,
) -> None:
    document = scenario.document
    client = Client(enforce_csrf_checks=True, HTTP_HOST=settings.TURNSTILE_HOSTNAME)
    client.force_login(scenario.editor)
    response = client.post(
        f"/api/v1/documents/{document.pk}/editing-clients/{scenario.identity.client_id}/close",
        {"resumeSecret": scenario.credential},
        "application/json",
        secure=True,
    )
    assert response.status_code == 403
    assert scenario.close_using_http("wrong-credential") == 404
    assert not EditingClient.objects.exists()
    assert scenario.close_using_http() == 204
    assert scenario.close_using_http() == 204
    assert EditingClient.objects.count() == 1
    assert EditingClient.objects.get().closed_at is not None
    document.refresh_from_db()
    assert document.access_version == 1
    service = scenario.service()
    try:
        assert asyncio.run(service.submit(scenario.submission())).status == "client_closed"
    finally:
        service.close()
    assert not DocumentOperation.objects.exists()


def test_commit_wins_document_lock_then_close_keeps_receipt(scenario: Scenario) -> None:
    ready = Event()
    release = Event()
    commit_pid: list[int] = []
    can_edit = commit._can_edit  # pyright: ignore[reportPrivateUsage]
    service = scenario.service()

    def pause(document: Document, user_id: UUID) -> bool:
        commit_pid.append(backend_pid())
        ready.set()
        assert release.wait(4)
        return can_edit(document, user_id)

    submission = scenario.submission()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(commit, "_can_edit", pause):
            editing = pool.submit(lambda: asyncio.run(service.submit(submission)))
            try:
                assert ready.wait(3)
                closing = pool.submit(on_database_thread, scenario.close_using_http)
                wait_for_lock(commit_pid[0])
            finally:
                release.set()
            assert editing.result(4) == CommitResult("committed", seq=1)
            assert closing.result(4) == 204
        receipt = read_progress(
            scenario.identity, ReceiptHead(submission.op_id, 1, submission.operation)
        )
        assert receipt.closed and receipt.receipt_seq == 1
        assert asyncio.run(service.submit(scenario.submission(2))).status == "client_closed"
    finally:
        service.close()


@pytest.mark.parametrize("registered", [False, True])
def test_deleted_document_cannot_be_registered_closed_or_resumed(
    scenario: Scenario, registered: bool
) -> None:
    service = scenario.service()
    submission = scenario.submission()
    try:
        if registered:
            assert asyncio.run(service.submit(submission)).status == "committed"
        Document.objects.get(pk=scenario.identity.document_id).delete()
        assert asyncio.run(service.submit(submission)).status == "permission_denied"
        assert scenario.close_using_http() == 404
        with pytest.raises(EditingAccessDenied):
            read_progress(scenario.identity)
        with pytest.raises(EditingAccessDenied):
            close_identity(scenario.identity)
        assert not EditingClient.objects.exists() and not DocumentOperation.objects.exists()
    finally:
        service.close()


def test_lost_first_result_recovers_the_committed_receipt(scenario: Scenario) -> None:
    submission = scenario.submission()
    service = scenario.service()
    original_commit = commit._commit  # pyright: ignore[reportPrivateUsage]

    def lose_first_result(
        worker: UUID,
        room: commit._Room,  # pyright: ignore[reportPrivateUsage]
        request: VerifiedSubmission,
        operation: commit.PreparedOperation | None,
    ) -> CommitResult:
        assert original_commit(worker, room, request, operation).status == "committed"
        raise OperationalError("Injected loss after the first commit")

    try:
        with patch.object(commit, "_commit", lose_first_result):
            assert asyncio.run(service.submit(submission)).status == "temporarily_unavailable"
        assert asyncio.run(service.snapshot(scenario.document.pk)) is None
        progress = read_progress(
            scenario.identity, ReceiptHead(submission.op_id, 1, submission.operation)
        )
        assert progress.receipt_seq == 1 and progress.next_submission_seq == 2
        service.install_room(
            scenario.document.pk,
            scenario.epoch,
            1,
            b"\x00\xd8\x00\x00",
            [{"bunchId": str(scenario.bunch), "startCounter": 0, "count": 2, "isDeleted": False}],
        )
        assert asyncio.run(service.submit(submission)) == CommitResult("duplicate", seq=1)
        assert EditingClient.objects.count() == DocumentOperation.objects.count() == 1
    finally:
        service.close()


def test_close_wins_document_lock_against_first_registration(scenario: Scenario) -> None:
    from editing import sessions

    ready = Event()
    release = Event()
    closing_pid: list[int] = []
    record_change = sessions.record_access_change
    service = scenario.service()

    def pause(document: Document) -> None:
        closing_pid.append(backend_pid())
        ready.set()
        assert release.wait(4)
        record_change(document)

    try:
        with (
            ThreadPoolExecutor(max_workers=2) as pool,
            patch.object(sessions, "record_access_change", pause),
        ):
            closing = pool.submit(on_database_thread, scenario.close_using_http)
            try:
                assert ready.wait(3)
                first = pool.submit(lambda: asyncio.run(service.submit(scenario.submission())))
                wait_for_lock(closing_pid[0])
            finally:
                release.set()
            assert closing.result(4) == 204
            assert first.result(4).status == "client_closed"
        assert EditingClient.objects.get().last_submission_seq == 0
        assert not DocumentOperation.objects.exists()
    finally:
        service.close()

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from threading import Event
from typing import cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.db import InternalError, OperationalError, connection, transaction
from psycopg.errors import TransactionTimeout

if not apps.is_installed("editing"):
    pytest.skip("Requires the production PostgreSQL settings", allow_module_level=True)

from accounts.models import User, Workspace  # noqa: E402
from documents.models import Document, DocumentPermission  # noqa: E402
from editing.models import DocumentBunch, DocumentOperation, EditingClient  # noqa: E402
from editing.receipts import PreparedOperation  # noqa: E402
from sequencing import commit  # noqa: E402
from sequencing.commit import CommitResult, GuardedEdits, VerifiedSubmission  # noqa: E402
from sequencing.leases import acquire_shard  # noqa: E402
from sequencing.models import SequencerWorker, ShardOwnership  # noqa: E402
from sequencing.room import EditPlan, RoomState  # noqa: E402
from sequencing.shards import shard_for  # noqa: E402
from sync.id_list import SavedRun  # noqa: E402
from sync.protocol import encode_text  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
HASH = bytes(range(32))


@dataclass(frozen=True)
class Case:
    document: Document
    worker: SequencerWorker
    editor: User
    client: EditingClient
    epoch: int
    bunch: UUID

    def submission(
        self,
        ordinal: int = 1,
        *,
        client_id: UUID | None = None,
        operation: object = None,
    ) -> VerifiedSubmission:
        if operation is None:
            operation = {
                "kind": "insert",
                "beforeId": None,
                "newId": {"bunchId": str(self.bunch), "counter": ordinal},
                "count": 2,
                "contentB64": encode_text("\ud800\0"),
            }
        return VerifiedSubmission(
            self.document.pk,
            self.editor.pk,
            client_id or self.client.pk,
            HASH,
            self.epoch,
            uuid4(),
            ordinal,
            operation,
        )

    def service(
        self, seq: int = 0, text: bytes = b"", runs: list[SavedRun] | None = None
    ) -> GuardedEdits:
        service = GuardedEdits(self.worker.pk)
        service.install_room(self.document.pk, self.epoch, seq, text, runs or [])
        return service


@pytest.fixture
def case() -> Case:
    owner = User.objects.create(username="owner", email="owner@example.test")
    editor = User.objects.create(username="editor", email="editor@example.test")
    workspace = Workspace.objects.create(owner=owner, name="Personal")
    document_id = uuid4()
    document = Document.objects.create(
        id=document_id, workspace=workspace, title="Document", shard_id=shard_for(document_id)
    )
    DocumentPermission.objects.create(document=document, user=editor, role="editor")
    client = EditingClient.objects.create(document=document, user=editor, resume_secret_hash=HASH)
    worker = SequencerWorker.objects.create()
    epoch = acquire_shard(worker.pk, document.shard_id)
    assert epoch is not None
    return Case(document, worker, editor, client, epoch, uuid4())


def stored(case: Case) -> tuple[int, int, int, int]:
    case.document.refresh_from_db()
    case.client.refresh_from_db()
    return (
        case.document.committed_seq,
        case.client.last_submission_seq,
        DocumentOperation.objects.filter(document=case.document).count(),
        DocumentBunch.objects.filter(document=case.document).count(),
    )


def on_database_thread[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    finally:
        connection.close()


def test_commit_receipt_noop_utf16_and_fail_closed_identity(case: Case) -> None:
    service = case.service()
    submission = case.submission()

    async def exercise() -> None:
        try:
            assert (
                await service.submit(replace(submission, credential_hash=b"!" * 32))
            ).status == ("permission_denied")
            assert await service.submit(replace(submission, submission_seq=2)) == CommitResult(
                "submission_gap", expected_submission_seq=1
            )
            assert await service.submit(submission) == CommitResult("committed", seq=1)
            assert await service.submit(submission) == CommitResult("duplicate", seq=1)
            assert (
                await service.submit(replace(submission, operation=case.submission(2).operation))
            ).status == ("identity_conflict")
            target = {"bunchId": str(case.bunch), "counter": 1}
            invalid = {"kind": "delete", "targetIds": [target, {**target, "counter": 9}]}
            assert (
                await service.submit(case.submission(2, operation=invalid))
            ).status == "invalid_operation"
            delete = {"kind": "delete", "targetIds": [target]}
            assert await service.submit(case.submission(2, operation=delete)) == CommitResult(
                "committed", seq=2
            )
            assert await service.submit(case.submission(3, operation=delete)) == CommitResult(
                "committed", seq=3
            )
            snapshot = await service.snapshot(case.document.pk)
            assert snapshot is not None and snapshot[:2] == (3, b"\0\0")
            assert [run["isDeleted"] for run in snapshot[2]] == [True, False]
        finally:
            service.close()

    asyncio.run(exercise())
    assert stored(case) == (3, 3, 3, 1)
    assert (
        DocumentOperation.objects.get(document=case.document, seq=1).content_utf16 == b"\0\xd8\0\0"
    )


def test_stale_room_and_epoch_cannot_answer_a_receipt(case: Case) -> None:
    original = case.submission()
    service = case.service()
    assert asyncio.run(service.submit(original)).status == "committed"
    service.close()

    stale = case.service()
    assert asyncio.run(stale.submit(original)).status == "temporarily_unavailable"
    assert asyncio.run(stale.snapshot(case.document.pk)) is None
    stale.close()

    fresh = case.service(
        seq=1,
        text=b"\0\xd8\0\0",
        runs=[{"bunchId": str(case.bunch), "startCounter": 1, "count": 2, "isDeleted": False}],
    )
    ShardOwnership.objects.filter(pk=case.document.shard_id).update(epoch=case.epoch + 1)
    assert asyncio.run(fresh.submit(original)).status == "not_owner"
    assert asyncio.run(fresh.snapshot(case.document.pk)) is None
    fresh.close()
    assert stored(case) == (1, 1, 1, 1)


def test_invalid_bunch_cannot_be_reused_by_another_client(case: Case) -> None:
    other = EditingClient.objects.create(
        document=case.document, user=case.editor, resume_secret_hash=HASH
    )
    service = case.service()
    try:
        assert asyncio.run(service.submit(case.submission())).status == "committed"
        operation = case.submission(4).operation
        result = asyncio.run(
            service.submit(case.submission(client_id=other.pk, operation=operation))
        )
        assert result.status == "invalid_operation"
        other.refresh_from_db()
        assert other.last_submission_seq == 0
        assert stored(case) == (1, 1, 1, 1)
    finally:
        service.close()


def test_conditional_watermark_drift_rolls_back_operation_and_bunch(case: Case) -> None:
    create = DocumentOperation.objects.create

    def drift(**values: object) -> DocumentOperation:
        result = create(**values)
        Document.objects.filter(pk=case.document.pk).update(committed_seq=7)
        return result

    service = case.service()
    try:
        with patch.object(DocumentOperation.objects, "create", side_effect=drift):
            result = asyncio.run(service.submit(case.submission()))
        assert result.status == "temporarily_unavailable"
        assert stored(case) == (0, 0, 0, 0)
        assert asyncio.run(service.snapshot(case.document.pk)) is None
    finally:
        service.close()


def backend_pid() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cast(tuple[int], cursor.fetchone())[0]


def wait_for_lock(blocking_pid: int) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('rebase.test_blocker', %s, true)", [str(blocking_pid)])
        cursor.execute(
            """
            DO $$
            DECLARE deadline timestamptz := clock_timestamp() + interval '1 second';
            BEGIN
              LOOP
                EXIT WHEN EXISTS (
                  SELECT 1 FROM pg_stat_activity
                  WHERE current_setting('rebase.test_blocker')::int = ANY(pg_blocking_pids(pid))
                );
                IF clock_timestamp() >= deadline THEN
                  RAISE EXCEPTION 'Expected a real database lock waiter';
                END IF;
                PERFORM pg_sleep(0.005);
              END LOOP;
            END $$;
            """,  # the PID is passed in a transaction-local setting by the caller
        )


def test_guard_checks_database_time_after_waiting_for_shard_lock(case: Case) -> None:
    service = case.service()
    helper_started = Event()
    lock_lease = commit.lock_lease

    def enter(shard: int, *, for_edit: bool) -> object:
        helper_started.set()
        return lock_lease(shard, for_edit=for_edit)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(commit, "lock_lease", enter):
            with transaction.atomic():
                ShardOwnership.objects.select_for_update(no_key=True).get(pk=case.document.shard_id)
                pid = backend_pid()
                future = pool.submit(lambda: asyncio.run(service.submit(case.submission())))
                assert helper_started.wait(3)
                wait_for_lock(pid)
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE shard_ownership SET lease_expires_at = clock_timestamp() "
                        "WHERE shard_id = %s",
                        [case.document.shard_id],
                    )
            assert future.result(3).status == "not_owner"
        assert stored(case) == (0, 0, 0, 0)
    finally:
        service.close()


def test_takeover_waits_for_guard_admitted_before_expiry(case: Case) -> None:
    helper_locked = Event()
    release = Event()
    check = commit._can_edit  # pyright: ignore[reportPrivateUsage]
    service = case.service()
    replacement = SequencerWorker.objects.create()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE shard_ownership SET lease_expires_at = clock_timestamp() + "
            "interval '1 second' WHERE shard_id = %s",
            [case.document.shard_id],
        )

    def hold(document: Document, user_id: UUID) -> bool:
        helper_locked.set()
        assert release.wait(4)
        return check(document, user_id)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(commit, "_can_edit", hold):
            future = pool.submit(lambda: asyncio.run(service.submit(case.submission())))
            try:
                assert helper_locked.wait(3)
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_sleep(GREATEST(0, extract(epoch FROM "
                        "(lease_expires_at - clock_timestamp())))) FROM shard_ownership "
                        "WHERE shard_id = %s",
                        [case.document.shard_id],
                    )
                with pytest.raises(OperationalError):
                    acquire_shard(replacement.pk, case.document.shard_id)
            finally:
                release.set()
            assert future.result(3) == CommitResult("committed", seq=1)
        assert acquire_shard(replacement.pk, case.document.shard_id) == case.epoch + 1
        assert asyncio.run(service.submit(case.submission())).status == "not_owner"
        assert stored(case) == (1, 1, 1, 1)
    finally:
        service.close()


@pytest.mark.parametrize("delete", [False, True], ids=["revoke", "delete"])
@pytest.mark.parametrize("edit_first", [False, True], ids=["mutation-first", "edit-first"])
def test_document_lock_orders_commit_against_acl_and_deletion(
    case: Case, delete: bool, edit_first: bool
) -> None:
    service = case.service()
    ready = Event()
    release = Event()
    mutator_started = Event()
    editor_pid: list[int] = []
    check = commit._can_edit  # pyright: ignore[reportPrivateUsage]
    lock_lease = commit.lock_lease

    def change(document: Document) -> None:
        if delete:
            document.delete()
        else:
            DocumentPermission.objects.filter(document=document, user=case.editor).delete()

    def hold(document: Document, user_id: UUID) -> bool:
        editor_pid.append(backend_pid())
        ready.set()
        assert release.wait(4)
        return check(document, user_id)

    def enter(shard: int, *, for_edit: bool) -> object:
        locked = lock_lease(shard, for_edit=for_edit)
        ready.set()
        return locked

    def mutate() -> None:
        with transaction.atomic():
            mutator_started.set()
            document = Document.objects.select_for_update().get(pk=case.document.pk)
            change(document)

    def submit() -> CommitResult:
        return asyncio.run(service.submit(case.submission()))

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            if edit_first:
                with patch.object(commit, "_can_edit", hold):
                    edit = pool.submit(submit)
                    try:
                        assert ready.wait(3)
                        mutation = pool.submit(on_database_thread, mutate)
                        assert mutator_started.wait(3)
                        wait_for_lock(editor_pid[0])
                    finally:
                        release.set()
                    assert edit.result(3).status == "committed"
                    mutation.result(3)
            else:
                with patch.object(commit, "lock_lease", enter), transaction.atomic():
                    document = Document.objects.select_for_update().get(pk=case.document.pk)
                    edit = pool.submit(submit)
                    assert ready.wait(3)
                    wait_for_lock(backend_pid())
                    change(document)
                assert edit.result(3).status == "permission_denied"
        rows = DocumentOperation.objects.filter(document_id=case.document.pk)
        assert rows.count() == int(edit_first and not delete)
        if delete:
            assert not Document.objects.filter(pk=case.document.pk).exists()
            assert not EditingClient.objects.filter(pk=case.client.pk).exists()
            assert not DocumentBunch.objects.filter(document_id=case.document.pk).exists()
    finally:
        service.close()


@pytest.mark.parametrize("size", [150_000, 200_000])
def test_tentative_room_stays_private_across_repeated_cancellation(case: Case, size: int) -> None:
    saved = [
        {"bunchId": str(case.bunch), "startCounter": 0, "count": 1, "isDeleted": False},
        {"bunchId": str(case.bunch), "startCounter": 1, "count": size - 1, "isDeleted": True},
    ]
    service = case.service(text=b"A\0", runs=cast(list[SavedRun], saved))
    entered = Event()
    settle = Event()
    apply = RoomState.apply

    def hold(room: RoomState, plan: EditPlan) -> None:
        text = room.text
        elements = room.ids._elements  # pyright: ignore[reportPrivateUsage]
        first = elements[0]
        apply(room, plan)
        assert room.text is text
        assert room.ids._elements is elements  # pyright: ignore[reportPrivateUsage]
        assert elements[0] is first and first.is_deleted
        assert room.seq == 0 and room.ids.known_length == size and not room.text
        entered.set()
        assert settle.wait(4)

    async def exercise() -> None:
        before = await service.snapshot(case.document.pk)
        assert before is not None and before[1] == b"A\0"
        if size == 200_000:
            growth = case.submission(
                operation={
                    "kind": "insert",
                    "beforeId": None,
                    "newId": {"bunchId": str(uuid4()), "counter": 0},
                    "count": 1,
                    "contentB64": encode_text("B"),
                }
            )
            assert (await service.submit(growth)).status == "invalid_operation"
            assert await service.snapshot(case.document.pk) == before
        submission = case.submission(
            operation={
                "kind": "delete",
                "targetIds": [{"bunchId": str(case.bunch), "counter": 0}],
            }
        )
        edit = asyncio.create_task(service.submit(submission))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            snapshot = asyncio.create_task(service.snapshot(case.document.pk))
            await asyncio.sleep(0)
            assert not snapshot.done()
            for _ in range(3):
                edit.cancel()
                await asyncio.sleep(0)
                assert not edit.done()
            assert (await service.submit(submission)).status == "overloaded"
            with pytest.raises(RuntimeError, match="already installed"):
                service.install_room(case.document.pk, case.epoch)
            assert not await service.drain(0.01)
            assert (await service.submit(submission)).status == "temporarily_unavailable"
        finally:
            settle.set()
            with pytest.raises(asyncio.CancelledError):
                await edit
        assert await snapshot is None
        assert await service.drain(1)
        assert before[1] == b"A\0" and before[2][0]["isDeleted"] is False

    try:
        with patch.object(RoomState, "apply", hold):
            asyncio.run(exercise())
        assert stored(case) == (1, 1, 1, 0)
    finally:
        service.close()


def test_guarded_document_lock_timeout_discards_the_room(case: Case) -> None:
    service = case.service()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Document.objects.select_for_update().get(pk=case.document.pk)
                future = pool.submit(lambda: asyncio.run(service.submit(case.submission())))
                assert future.result(4).status == "temporarily_unavailable"
        assert asyncio.run(service.snapshot(case.document.pk)) is None
        assert stored(case) == (0, 0, 0, 0)
    finally:
        service.close()


def test_killed_database_helper_reconnects_with_pre_begin_timeout(case: Case) -> None:
    service = case.service()
    pid: list[int] = []
    holding = Event()
    proceed = Event()
    create = DocumentOperation.objects.create

    def before_insert(**values: object) -> DocumentOperation:
        pid.append(backend_pid())
        holding.set()
        assert proceed.wait(4)
        return create(**values)

    try:
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(DocumentOperation.objects, "create", side_effect=before_insert),
        ):
            future = pool.submit(lambda: asyncio.run(service.submit(case.submission())))
            try:
                assert holding.wait(3)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_terminate_backend(%s, 1000)", [pid[0]])
                    assert cursor.fetchone() == (True,)
            finally:
                proceed.set()
            assert future.result(4).status == "temporarily_unavailable"
        assert stored(case) == (0, 0, 0, 0)
        assert asyncio.run(service.snapshot(case.document.pk)) is None
        service.install_room(case.document.pk, case.epoch)

        def verify_timeout(**values: object) -> DocumentOperation:
            with connection.cursor() as cursor:
                cursor.execute("SHOW transaction_timeout")
                assert cursor.fetchone() == ("5s",)
            return create(**values)

        with patch.object(DocumentOperation.objects, "create", side_effect=verify_timeout):
            assert asyncio.run(service.submit(case.submission())).status == "committed"
    finally:
        service.close()


def test_ambiguous_commit_returns_retry_then_exact_receipt(case: Case) -> None:
    service = case.service()
    submission = case.submission()
    real_commit = commit._commit  # pyright: ignore[reportPrivateUsage]

    def lose_reply(
        worker: UUID,
        room: commit._Room,  # pyright: ignore[reportPrivateUsage]
        request: VerifiedSubmission,
        operation: PreparedOperation | None,
    ) -> CommitResult:
        assert real_commit(worker, room, request, operation).status == "committed"
        raise OperationalError("Injected connection loss after COMMIT")

    try:
        with patch.object(commit, "_commit", side_effect=lose_reply):
            assert asyncio.run(service.submit(submission)).status == "temporarily_unavailable"
        assert asyncio.run(service.snapshot(case.document.pk)) is None
        assert stored(case) == (1, 1, 1, 1)
        service.install_room(
            case.document.pk,
            case.epoch,
            1,
            b"\0\xd8\0\0",
            [{"bunchId": str(case.bunch), "startCounter": 1, "count": 2, "isDeleted": False}],
        )
        assert asyncio.run(service.submit(submission)) == CommitResult("duplicate", seq=1)
    finally:
        service.close()


CRASH_PROBE = """
import asyncio
import os
import sys
from unittest.mock import patch
from uuid import UUID

import django
django.setup()

from editing.models import DocumentBunch, DocumentOperation
from sequencing import commit
from sequencing.commit import GuardedEdits, VerifiedSubmission
from sync.protocol import encode_text

point, epoch, *ids = sys.argv[1:]
worker, document, user, client, op_id, bunch = map(UUID, ids)
submission = VerifiedSubmission(
    document, user, client, bytes(range(32)), int(epoch), op_id, 1,
    {"kind": "insert", "beforeId": None, "newId": {"bunchId": str(bunch), "counter": 1},
     "count": 2, "contentB64": encode_text(chr(0xd800) + chr(0))},
)
service = GuardedEdits(worker)
service.install_room(document, int(epoch))
if point == "after-commit":
    real_commit = commit._commit

    def die(*args):
        result = real_commit(*args)
        if result.status == "committed":
            os._exit(73)
        return result

    fault = patch.object(commit, "_commit", side_effect=die)
else:
    manager = DocumentOperation.objects if point == "before-insert" else DocumentBunch.objects
    fault = patch.object(manager, "create", side_effect=lambda **values: os._exit(73))
with fault:
    result = asyncio.run(service.submit(submission))
raise AssertionError(result)
"""


@pytest.mark.parametrize("point", ["before-insert", "before-commit", "after-commit"])
def test_process_crash_keeps_only_committed_edits(case: Case, point: str) -> None:
    submission = case.submission()
    database = cast(str, connection.settings_dict["NAME"])
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            CRASH_PROBE,
            point,
            str(case.epoch),
            str(case.worker.pk),
            str(case.document.pk),
            str(case.editor.pk),
            str(case.client.pk),
            str(submission.op_id),
            str(case.bunch),
        ],
        env={**os.environ, "REBASE_DB_NAME": database},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert probe.returncode == 73, probe.stderr
    if point != "after-commit":
        assert stored(case) == (0, 0, 0, 0)
        service = case.service()
        expected = "committed"
    else:
        assert stored(case) == (1, 1, 1, 1)
        service = case.service(
            1,
            b"\0\xd8\0\0",
            [{"bunchId": str(case.bunch), "startCounter": 1, "count": 2, "isDeleted": False}],
        )
        expected = "duplicate"
    try:
        assert asyncio.run(service.submit(submission)).status == expected
        assert stored(case) == (1, 1, 1, 1)
    finally:
        service.close()


def test_server_transaction_timeout_releases_guard_with_helper_still_stalled(case: Case) -> None:
    service = case.service()
    replacement = SequencerWorker.objects.create()
    database_disconnected = Event()
    settle = Event()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE shard_ownership SET lease_expires_at = clock_timestamp() + "
            "interval '1 second' WHERE shard_id = %s",
            [case.document.shard_id],
        )

    def stall(**values: object) -> DocumentOperation:
        try:
            with connection.cursor() as cursor:
                # Isolate the connection's hard pre-BEGIN timeout from the smaller local timers.
                cursor.execute("SET LOCAL statement_timeout = 0")
                cursor.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
                cursor.execute("SELECT pg_sleep(10)")
        except InternalError as exc:
            assert isinstance(exc.__cause__, TransactionTimeout)
            database_disconnected.set()
            assert settle.wait(4)
            raise
        raise AssertionError("The server failed to enforce transaction_timeout")

    try:
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(DocumentOperation.objects, "create", side_effect=stall),
        ):
            future = pool.submit(lambda: asyncio.run(service.submit(case.submission())))
            try:
                assert database_disconnected.wait(8)
                assert not future.done()
                assert acquire_shard(replacement.pk, case.document.shard_id) == case.epoch + 1
            finally:
                settle.set()
            assert future.result(4).status == "temporarily_unavailable"
        assert stored(case) == (0, 0, 0, 0)
        assert asyncio.run(service.snapshot(case.document.pk)) is None
    finally:
        service.close()

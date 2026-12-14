import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.apps import apps
from django.db import OperationalError

if not apps.is_installed("editing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from documents.models import Document, DocumentPermission  # noqa: E402
from editing import test_identity  # noqa: E402
from editing.models import DocumentBunch, DocumentOperation, DocumentSnapshot, EditingClient  # noqa: E402
from editing.test_identity import Scenario  # noqa: E402
from sequencing import lifecycle, recovery  # noqa: E402
from sequencing.commit import CommitResult  # noqa: E402
from sequencing.leases import acquire_shard  # noqa: E402
from sequencing.lifecycle import DurableRooms  # noqa: E402
from sequencing.models import ShardOwnership  # noqa: E402
from sequencing.recovery import (  # noqa: E402
    Checkpoint,
    CorruptHistory,
    RoomKey,
    RoomUnavailable,
    clear_quarantine,
    publish_checkpoint,
    recover_room,
)
from sequencing.shards import shard_for  # noqa: E402
from sync.protocol import encode_text  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
scenario = test_identity.scenario


def test_restart_recovers_from_invalid_newest_checkpoint_then_replays_tail(
    scenario: Scenario,
) -> None:
    doc = scenario.document
    service = scenario.service()
    first = scenario.submission()
    target = {"bunchId": str(scenario.bunch), "counter": 0}
    second = replace(scenario.submission(2), operation={"kind": "delete", "targetIds": [target]})
    try:
        assert asyncio.run(service.submit(first)).status == "committed"
        assert asyncio.run(service.submit(second)).status == "committed"
    finally:
        service.close()
    # Adjacent unmerged runs are valid at a checkpoint.
    DocumentSnapshot.objects.create(
        document=doc,
        seq=1,
        text_utf16=b"\0\xd8\0\0",
        id_list_state=[
            {"bunchId": str(scenario.bunch), "startCounter": 0, "count": 1, "isDeleted": False},
            {"bunchId": str(scenario.bunch), "startCounter": 1, "count": 1, "isDeleted": False},
        ],
    )
    DocumentSnapshot.objects.create(document=doc, seq=2, text_utf16=b"X\0", id_list_state=[])
    restored = recover_room(scenario.worker, RoomKey(doc.pk, scenario.epoch))
    assert restored.checkpoint_seq == 1
    assert restored.state.snapshot()[:2] == (2, b"\0\0")

    async def replay() -> None:
        rooms = DurableRooms(scenario.worker)
        try:
            assert await rooms.submit(second) == CommitResult("duplicate", seq=2)
            third = replace(
                scenario.submission(3),
                operation={
                    "kind": "insert",
                    "beforeId": target,
                    "newId": {"bunchId": str(scenario.bunch), "counter": 2},
                    "count": 1,
                    "contentB64": encode_text("Z"),
                },
            )
            assert await rooms.submit(third) == CommitResult("committed", seq=3)
            snapshot = await rooms.snapshot(doc.pk)
            assert snapshot is not None and snapshot[:2] == (3, b"Z\0\0\0")
        finally:
            assert await rooms.drain(3)

    asyncio.run(replay())
    doc.refresh_from_db()
    assert doc.quarantined_at is None


def seed_corrupt_tail(scenario: Scenario) -> None:
    client = EditingClient.objects.create(
        id=scenario.identity.client_id,
        document=scenario.document,
        user=scenario.editor,
        resume_secret_hash=scenario.identity.credential_hash,
        last_submission_seq=1,
    )
    DocumentOperation.objects.create(
        document=scenario.document,
        editing_client=client,
        seq=1,
        op_id=uuid4(),
        submission_seq=1,
        op_type="delete",
        payload={"targetIds": [{"bunchId": str(uuid4()), "counter": 0}]},
    )
    Document.objects.filter(pk=scenario.document.pk).update(committed_seq=1)


def test_corrupt_history_fails_closed_until_a_validated_restore(scenario: Scenario) -> None:
    seed_corrupt_tail(scenario)
    key = RoomKey(scenario.document.pk, scenario.epoch)
    with pytest.raises(RoomUnavailable, match="document_quarantined"):
        recover_room(scenario.worker, key)
    scenario.document.refresh_from_db()
    assert scenario.document.quarantined_at is not None
    with pytest.raises(CorruptHistory):
        clear_quarantine(scenario.worker, key)
    scenario.document.refresh_from_db()
    assert scenario.document.quarantined_at is not None

    # Replace the damaged row with the authoritative record from the backup.
    DocumentOperation.objects.filter(document=scenario.document).delete()
    DocumentBunch.objects.create(
        document=scenario.document,
        editing_client_id=scenario.identity.client_id,
        bunch_id=scenario.bunch,
    )
    DocumentOperation.objects.create(
        document=scenario.document,
        editing_client_id=scenario.identity.client_id,
        seq=1,
        submission_seq=1,
        op_id=uuid4(),
        op_type="insert",
        content_utf16=b"R\0",
        payload={
            "beforeId": None,
            "newId": {"bunchId": str(scenario.bunch), "counter": 0},
            "count": 1,
        },
    )
    clear_quarantine(scenario.worker, key)
    scenario.document.refresh_from_db()
    assert scenario.document.quarantined_at is None
    assert recover_room(scenario.worker, key).state.snapshot()[:2] == (1, b"R\0")


@pytest.mark.parametrize("change", ["epoch", "watermark", "deletion"])
def test_stale_recovery_never_quarantines_a_changed_or_deleted_document(
    scenario: Scenario, change: str
) -> None:
    seed_corrupt_tail(scenario)
    key = RoomKey(scenario.document.pk, scenario.epoch)
    mark = recovery._record_quarantine  # pyright: ignore[reportPrivateUsage]
    observed = Event()
    release = Event()

    def hold(worker: object, observed_key: RoomKey, high_water: int) -> None:
        observed.set()
        assert release.wait(4)
        assert worker == scenario.worker
        mark(scenario.worker, observed_key, high_water)

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        patch.object(recovery, "_record_quarantine", hold),
    ):
        result = pool.submit(recover_room, scenario.worker, key)
        try:
            assert observed.wait(3)
            if change == "epoch":
                ShardOwnership.objects.filter(pk=scenario.document.shard_id).update(
                    epoch=key.epoch + 1
                )
            elif change == "watermark":
                Document.objects.filter(pk=key.document_id).update(committed_seq=2)
            else:
                Document.objects.get(pk=key.document_id).delete()
        finally:
            release.set()
        with pytest.raises(RoomUnavailable):
            result.result(4)
    assert not Document.objects.filter(pk=key.document_id, quarantined_at__isnull=False).exists()


def test_checkpoint_keeps_two_versions_and_failure_leaves_edits_available(
    scenario: Scenario,
) -> None:
    async def edit() -> None:
        rooms = DurableRooms(scenario.worker, checkpoint_interval=1)
        target = {"bunchId": str(scenario.bunch), "counter": 0}
        first = scenario.submission()
        try:
            with patch.object(lifecycle, "publish_checkpoint", side_effect=OperationalError()):
                assert (await rooms.submit(first)).status == "committed"
                await rooms._checkpoint_queue.join()  # pyright: ignore[reportPrivateUsage]
                assert (await rooms.submit(first)).status == "duplicate"
                await rooms._checkpoint_queue.join()  # pyright: ignore[reportPrivateUsage]
            for ordinal in (2, 3, 4):
                submission = replace(
                    scenario.submission(ordinal),
                    operation={
                        "kind": "delete",
                        "targetIds": [target],
                    },
                )
                assert await rooms.submit(submission) == CommitResult("committed", seq=ordinal)
                await rooms._checkpoint_queue.join()  # pyright: ignore[reportPrivateUsage]
        finally:
            assert await rooms.drain(3)

    asyncio.run(edit())
    assert list(
        DocumentSnapshot.objects.filter(document=scenario.document)
        .order_by("seq")
        .values_list("seq", flat=True)
    ) == [3, 4]
    assert DocumentOperation.objects.filter(document=scenario.document).count() == 4


def test_checkpoint_refuses_deleted_or_stale_epoch_document(scenario: Scenario) -> None:
    doc = scenario.document
    key = RoomKey(doc.pk, scenario.epoch)
    checkpoint = Checkpoint(0, (), [])
    ShardOwnership.objects.filter(pk=doc.shard_id).update(epoch=key.epoch + 1)
    with pytest.raises(RoomUnavailable, match="not_owner"):
        publish_checkpoint(scenario.worker, key, checkpoint)
    Document.objects.get(pk=doc.pk).delete()
    with pytest.raises(RoomUnavailable, match="permission_denied"):
        publish_checkpoint(scenario.worker, RoomKey(doc.pk, key.epoch + 1), checkpoint)
    assert not DocumentSnapshot.objects.exists()


def test_single_flight_busy_capacity_and_idle_eviction(scenario: Scenario) -> None:
    original = recover_room
    loading = Event()
    release = Event()
    document_id = uuid4()
    other = Document.objects.create(
        id=document_id,
        title="Other",
        workspace_id=scenario.document.workspace_id,
        shard_id=shard_for(document_id),
    )
    DocumentPermission.objects.create(document=other, user=scenario.editor, role="editor")
    other_epoch = (
        scenario.epoch
        if other.shard_id == scenario.document.shard_id
        else (acquire_shard(scenario.worker, other.shard_id))
    )
    assert other_epoch is not None
    first = scenario.submission()
    other_submission = replace(
        first, document_id=other.pk, route_epoch=other_epoch, client_id=uuid4()
    )

    def hold(worker: object, key: RoomKey) -> object:
        assert worker == scenario.worker
        if key.document_id == scenario.document.pk:
            loading.set()
            assert release.wait(4)
        return original(scenario.worker, key)

    async def exercise() -> None:
        rooms = DurableRooms(scenario.worker, room_limit=1, idle_seconds=0.05)
        try:
            one = asyncio.create_task(rooms.submit(first))
            assert await asyncio.to_thread(loading.wait, 3)
            two = asyncio.create_task(rooms.submit(first))
            await asyncio.sleep(0)
            assert (await rooms.submit(other_submission)).status == "overloaded"
            release.set()
            results = [await one, await two]
            assert sum(result.status == "committed" for result in results) == 1
            assert all(
                result.status in {"committed", "overloaded", "duplicate"} for result in results
            )
            assert await rooms.snapshot(scenario.document.pk) is not None
            await asyncio.sleep(0.08)
            assert await rooms.snapshot(scenario.document.pk) is None
            assert (await rooms.submit(other_submission)).status == "committed"
        finally:
            release.set()
            assert await rooms.drain(3)

    with patch.object(lifecycle, "recover_room", side_effect=hold) as recover:
        asyncio.run(exercise())
    assert recover.call_count == 2


def test_invalidating_recovery_discards_room_before_first_submission(scenario: Scenario) -> None:
    reached = Event()
    release = Event()
    original = recover_room

    def hold(worker: object, key: RoomKey) -> object:
        assert worker == scenario.worker
        room = original(scenario.worker, key)
        reached.set()
        assert release.wait(4)
        return room

    async def exercise() -> None:
        rooms = DurableRooms(scenario.worker)
        try:
            task = asyncio.create_task(rooms.submit(scenario.submission()))
            assert await asyncio.to_thread(reached.wait, 3)
            rooms.invalidate(scenario.document.pk)
            release.set()
            assert (await task).status == "temporarily_unavailable"
            assert await rooms.snapshot(scenario.document.pk) is None
        finally:
            release.set()
            assert await rooms.drain(3)

    with patch.object(lifecycle, "recover_room", side_effect=hold):
        asyncio.run(exercise())
    assert not DocumentOperation.objects.exists()


def test_database_failure_during_recovery_does_not_quarantine(scenario: Scenario) -> None:
    async def recover() -> None:
        rooms = DurableRooms(scenario.worker)
        try:
            with patch.object(recovery, "_replay", side_effect=OperationalError()):
                result = await rooms.submit(scenario.submission())
            assert result.status == "temporarily_unavailable"
            assert (await rooms.submit(scenario.submission())).status == "committed"
        finally:
            assert await rooms.drain(3)

    asyncio.run(recover())
    scenario.document.refresh_from_db()
    assert scenario.document.quarantined_at is None

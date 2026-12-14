import asyncio
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from channels.layers import get_channel_layer
from django.apps import apps
from django.db import transaction

if not apps.is_installed("sequencing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from accounts.models import User, Workspace  # noqa: E402
from documents.models import Document  # noqa: E402
from sequencing import commit  # noqa: E402
from sequencing.commit import EDIT_HELPERS, VerifiedSubmission  # noqa: E402
from sequencing.leases import (  # noqa: E402
    MEMBERSHIP_WINDOW,
    acquire_shard,
    database_time,
    heartbeat_worker,
    lock_lease,
    prune_workers,
    register_worker,
    release_shard,
    renew_shard,
)
from sequencing.models import SequencerWorker, ShardOwnership  # noqa: E402
from sequencing.shards import shard_for  # noqa: E402
from sequencing.test_guarded_commit import on_database_thread  # noqa: E402
from sequencing.worker import LocalLease, SequencerRuntime, WorkerUnavailable  # noqa: E402
from sync.transport import SequencerTransport  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


async def database[T](function: Callable[[], T]) -> T:
    return await asyncio.to_thread(on_database_thread, function)


async def until(condition: Callable[[], bool], timeout: float = 4) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def test_expired_epoch_cannot_renew_release_or_revive_membership() -> None:
    owner, replacement, unreferenced, target, live = (uuid4() for _ in range(5))
    for worker in (owner, replacement, unreferenced, target, live):
        register_worker(worker)
    assert acquire_shard(owner, 0) == 1
    expired = database_time() - MEMBERSHIP_WINDOW
    SequencerWorker.objects.filter(pk__in=(owner, target, unreferenced)).update(
        last_heartbeat_at=expired,
    )
    ShardOwnership.objects.filter(pk=0).update(lease_expires_at=expired, target_owner=target)
    assert not heartbeat_worker(owner)
    assert not renew_shard(owner, 0, 1)
    assert not release_shard(owner, 0, 1)
    assert acquire_shard(owner, 0) is None
    assert prune_workers() == 1
    assert set(SequencerWorker.objects.values_list("pk", flat=True)) == {
        owner, replacement, target, live,
    }
    assert acquire_shard(replacement, 0) == 2
    assert not release_shard(owner, 0, 1)
    assert release_shard(replacement, 0, 2)
    row = ShardOwnership.objects.get(pk=0)
    assert row.unowned_since is not None and row.unowned_since > expired and row.epoch == 2
    assert prune_workers() == 1  # The old owner is now unreferenced. The target is retained.


def test_lease_update_lock_allows_document_foreign_key_progress() -> None:
    user = User.objects.create(username="owner", email="owner@example.test")
    workspace = Workspace.objects.create(owner=user, name="Personal")
    document_id = uuid4()
    shard = shard_for(document_id)
    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        lock_lease(shard, for_edit=False)
        created = executor.submit(on_database_thread, lambda: Document.objects.create(
            id=document_id, workspace_id=workspace.pk, title="Document", shard_id=shard,
        ))
        assert created.result(timeout=1).shard_id == shard


async def test_shared_edit_guard_makes_renewal_unknown_until_a_known_retry() -> None:
    worker = uuid4()
    layer = cast(SequencerTransport, get_channel_layer())
    runtime = SequencerRuntime(worker, layer)
    release = Event()
    held = Event()

    def hold_guard() -> None:
        with transaction.atomic():
            lock_lease(0, for_edit=True)
            held.set()
            assert release.wait(4)

    await database(lambda: register_worker(worker))
    assert await database(lambda: acquire_shard(worker, 0)) == 1
    now = asyncio.get_running_loop().time()
    lease = LocalLease(1, now + 10, now)
    runtime.leases[0] = lease
    guard = asyncio.create_task(database(hold_guard))
    try:
        assert await asyncio.to_thread(held.wait, 1)
        await runtime._renew(0, lease)  # pyright: ignore[reportPrivateUsage]
        assert not lease.verified and lease.deadline == now + 10
        assert await runtime.membership_lane.call(heartbeat_worker, worker)
        release.set()
        await guard
        await runtime._renew(0, lease)  # pyright: ignore[reportPrivateUsage]
        assert lease.verified and lease.deadline > now + 10
    finally:
        release.set()
        await guard
        await runtime.lease_lane.close(1)
        await runtime.membership_lane.close(1)
        await runtime.ingress.drain(1)
        await layer.close_pools()


@pytest.mark.parametrize("fault", ["receive", "event_loop", "edit_pool"])
async def test_supervisor_stops_healthy_membership_lane_when_work_stalls(fault: str) -> None:
    worker = uuid4()
    layer = cast(SequencerTransport, get_channel_layer())
    runtime = SequencerRuntime(worker, layer)
    ready = asyncio.Event()
    stop = asyncio.Event()
    fail_receive = asyncio.Event()
    unstick_edits = Event()
    edit_tasks: list[asyncio.Task[commit.CommitResult]] = []
    receive = layer.receive

    async def receive_or_fail(channel: str) -> object:
        if fail_receive.is_set():
            raise WorkerUnavailable("Injected receive task death")
        return await receive(channel)

    def wedge_edit(*_: object) -> commit.CommitResult:
        assert unstick_edits.wait(6)
        return commit.CommitResult("temporarily_unavailable")

    with patch.object(layer, "receive", receive_or_fail), patch.object(
        commit, "_database_edit", wedge_edit
    ):
        main = asyncio.create_task(runtime.run(stop, ready.set))
        try:
            await asyncio.wait_for(ready.wait(), 4)
            await until(lambda: bool(runtime.leases))
            before = await database(
                lambda: SequencerWorker.objects.get(pk=worker).last_heartbeat_at
            )
            if fault == "receive":
                fail_receive.set()
            elif fault == "event_loop":
                time.sleep(2.05)
            else:
                edits = runtime.ingress.rooms._edits  # pyright: ignore[reportPrivateUsage]
                for _ in range(EDIT_HELPERS):
                    document = uuid4()
                    edits.install_room(document, 1)
                    submission = VerifiedSubmission(
                        document, worker, uuid4(), b"x" * 32, 1, uuid4(), 1,
                        {"kind": "delete", "targetIds": [{"bunchId": str(uuid4()), "counter": 0}]},
                    )
                    edit_tasks.append(asyncio.create_task(edits.submit(submission)))
                await until(lambda: not runtime.ingress.admitting)
                unstick_edits.set()
                await asyncio.gather(*edit_tasks)
            with pytest.raises(WorkerUnavailable):
                await asyncio.wait_for(asyncio.shield(main), 5)
            membership = await database(lambda: SequencerWorker.objects.get(pk=worker))
            assert membership.last_heartbeat_at == before and membership.draining
            assert not runtime.ingress.admitting
        finally:
            unstick_edits.set()
            stop.set()
            await asyncio.gather(main, *edit_tasks, return_exceptions=True)

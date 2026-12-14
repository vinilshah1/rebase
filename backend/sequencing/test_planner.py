import asyncio
import json
import os
import signal
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from threading import Event
from typing import cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from channels.layers import ChannelLayerManager, get_channel_layer
from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction

if not apps.is_installed("sequencing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from accounts.models import User, Workspace  # noqa: E402
from documents.models import Document  # noqa: E402
from editing.identity import issue_identity, verify_identity  # noqa: E402
from sequencing import worker as worker_module  # noqa: E402
from sequencing.commit import VerifiedSubmission  # noqa: E402
from sequencing.leases import (  # noqa: E402
    TARGET_GRACE,
    LeaseGrant,
    acquire_shard,
    claim_shard,
    database_time,
    lock_lease,
    mark_draining,
    register_worker,
    scan_shards,
    transfer_shard,
)
from sequencing.models import SequencerWorker, ShardOwnership, ShardPlan  # noqa: E402
from sequencing.planner import PLANNER_LOCK, STABILIZATION, replan  # noqa: E402
from sequencing.shards import SHARD_COUNT, shard_for  # noqa: E402
from sequencing.test_guarded_commit import on_database_thread  # noqa: E402
from sequencing.test_worker import database  # noqa: E402
from sequencing.worker import FALLBACK_DWELL, LocalLease, SequencerRuntime  # noqa: E402
from sync.protocol import encode_text  # noqa: E402
from sync.transport import SequencerTransport  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_planner_lock_stabilization_and_owner_retention() -> None:
    first, second, arriving = sorted(uuid4() for _ in range(3))
    register_worker(first)
    register_worker(second)
    for index in range(SHARD_COUNT):
        assert acquire_shard(first if index < 32 else second, index) == 1

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [PLANNER_LOCK])
            assert executor.submit(on_database_thread, replan).result(timeout=1) == "busy"
    assert replan() == "applied"
    before = dict(ShardOwnership.objects.values_list("shard_id", "target_owner_id"))
    assert Counter(before.values()) == {first: 32, second: 32}

    register_worker(arriving)
    assert replan() == "stabilizing"
    assert dict(ShardOwnership.objects.values_list("shard_id", "target_owner_id")) == before
    ShardPlan.objects.filter(pk=1).update(observed_since=database_time() - STABILIZATION)
    assert replan() == "applied"
    after = dict(ShardOwnership.objects.values_list("shard_id", "target_owner_id"))
    assert Counter(after.values()) == {first: 22, second: 21, arriving: 21}
    assert sum(before[shard] != after[shard] for shard in before) == 21
    assert replan() == "unchanged"

    out = StringIO()
    call_command("shard_status", stdout=out)
    status = json.loads(out.getvalue())
    assert status["generation"] == 2 and not status["uncoveredShards"]
    assert len(status["shards"]) == 64
    out = StringIO()
    call_command("rebalance_shards", stdout=out)
    assert out.getvalue().strip() == "unchanged"


def test_nonresponsive_target_grace_fallback_and_transfer_recheck() -> None:
    owner, target, fallback = (uuid4() for _ in range(3))
    for worker in (owner, target, fallback):
        register_worker(worker)
    assert acquire_shard(owner, 0) == 1
    now = database_time()
    ShardOwnership.objects.filter(pk=0).update(
        target_owner=target, lease_expires_at=now - timedelta(milliseconds=1),
    )
    assert claim_shard(fallback, 0) is None
    ShardOwnership.objects.filter(pk=0).update(lease_expires_at=now - TARGET_GRACE)
    grant = claim_shard(fallback, 0)
    assert grant is not None and grant.epoch == 2 and grant.fallback
    assert not transfer_shard(owner, 0, 1)

    mark_draining(target)
    assert not transfer_shard(fallback, 0, 2)
    assert ShardOwnership.objects.filter(pk=0, owner_id=fallback, epoch=2).exists()
    ShardOwnership.objects.filter(pk=0).update(target_owner=owner)
    assert transfer_shard(fallback, 0, 2)
    assert claim_shard(fallback, 0) is None
    assert acquire_shard(owner, 0) == 3


async def test_fallback_waits_until_dwell_before_draining() -> None:
    runtime = SequencerRuntime(uuid4(), cast(SequencerTransport, get_channel_layer()))
    target = uuid4()
    lease = LocalLease(2, FALLBACK_DWELL + 12, 5, fallback_until=FALLBACK_DWELL)
    runtime._reconcile_target(lease, target, (target,), FALLBACK_DWELL - 0.1)  # pyright: ignore[reportPrivateUsage]
    assert lease.drain_deadline is None
    runtime._reconcile_target(lease, target, (target,), FALLBACK_DWELL)  # pyright: ignore[reportPrivateUsage]
    assert lease.drain_deadline is not None
    runtime._reconcile_target(lease, target, (), FALLBACK_DWELL + 0.1)  # pyright: ignore[reportPrivateUsage]
    assert lease.drain_deadline is None and not lease.verified
    await runtime._shutdown()  # pyright: ignore[reportPrivateUsage]


async def test_shutdown_releases_claim_committed_before_cancellation() -> None:
    runtime = SequencerRuntime(uuid4(), cast(SequencerTransport, get_channel_layer()))
    ready = asyncio.Event()
    stop = asyncio.Event()
    committed = Event()
    release_reply = Event()

    def claim_then_pause(owner: UUID, shard: int) -> LeaseGrant | None:
        result = claim_shard(owner, shard)
        assert result is not None
        committed.set()
        assert release_reply.wait(4)
        return result

    with patch.object(worker_module, "claim_shard", claim_then_pause):
        task = asyncio.create_task(runtime.run(stop, ready.set))
        try:
            await asyncio.wait_for(ready.wait(), 4)
            assert await asyncio.to_thread(committed.wait, 3)
            assert not runtime.leases
            stop.set()
            async with asyncio.timeout(1):
                while not await database(lambda: SequencerWorker.objects.filter(
                    pk=runtime.worker_id, draining=True,
                ).exists()):
                    await asyncio.sleep(0.01)
            release_reply.set()
            await asyncio.wait_for(task, 5)
            assert not await database(lambda: ShardOwnership.objects.filter(
                owner_id=runtime.worker_id,
            ).exists())
        finally:
            release_reply.set()
            stop.set()
            await asyncio.gather(task, return_exceptions=True)


async def balanced(workers: set[UUID]) -> None:
    expected = dict.fromkeys(workers, SHARD_COUNT // len(workers))
    async with asyncio.timeout(32):
        while True:
            now, rows, eligible = await database(scan_shards)
            if set(eligible) == workers and all(
                row.active_at(now) and row.owner_id == row.target_id for row in rows.values()
            ):
                actual = Counter(row.owner_id for row in rows.values())
                if actual == expected:
                    return
            await asyncio.sleep(0.1)


async def test_workers_scale_two_to_four_to_two_and_follow_actual_owners() -> None:
    runtimes: list[SequencerRuntime] = []
    stops: list[asyncio.Event] = []
    tasks: list[asyncio.Task[None]] = []

    async def start() -> None:
        layer = cast(SequencerTransport, ChannelLayerManager().make_backend("default"))
        runtime = SequencerRuntime(uuid4(), layer)
        stop = asyncio.Event()
        ready = asyncio.Event()
        runtimes.append(runtime)
        stops.append(stop)
        tasks.append(asyncio.create_task(runtime.run(stop, ready.set)))
        await asyncio.wait_for(ready.wait(), 4)

    def submissions() -> list[tuple[UUID, VerifiedSubmission]]:
        now, rows, _ = scan_shards()
        account = User.objects.create(username="owner", email="owner@example.test")
        workspace = Workspace.objects.create(owner=account, name="Personal")
        result: list[tuple[UUID, VerifiedSubmission]] = []
        for runtime in runtimes[:2]:
            key = next(
                shard for shard, lease in rows.items() if lease.owner_id == runtime.worker_id
            )
            document_id = uuid4()
            while shard_for(document_id) != key:
                document_id = uuid4()
            assert rows[key].active_at(now)
            Document.objects.create(
                id=document_id, workspace=workspace, title="Document", shard_id=key
            )
            issued = issue_identity(document_id, account.pk, "192.0.2.10")
            assert issued is not None
            verified = verify_identity(document_id, account.pk, issued.client_id, issued.credential)
            result.append((runtime.worker_id, VerifiedSubmission(
                document_id, account.pk, verified.client_id, verified.credential_hash,
                rows[key].epoch, uuid4(), 1,
                {
                    "kind": "insert", "beforeId": None,
                    "newId": {"bunchId": str(uuid4()), "counter": 0}, "count": 1,
                    "contentB64": encode_text("x"),
                },
            )))
        return result

    try:
        await start()
        await start()
        await balanced({runtime.worker_id for runtime in runtimes})
        for owner, submission in await database(submissions):
            owner_runtime = next(runtime for runtime in runtimes if runtime.worker_id == owner)
            other = next(runtime for runtime in runtimes if runtime.worker_id != owner)
            assert (await other.ingress.rooms.submit(submission)).status == "not_owner"
            assert (await owner_runtime.ingress.rooms.submit(submission)).status == "committed"

        await asyncio.gather(start(), start())
        await balanced({runtime.worker_id for runtime in runtimes})
        stops[2].set()
        stops[3].set()
        await asyncio.wait_for(asyncio.gather(*tasks[2:]), 7)
        assert await database(lambda: not ShardOwnership.objects.filter(
            owner_id__in=[runtime.worker_id for runtime in runtimes[2:]],
        ).exists())
        await balanced({runtime.worker_id for runtime in runtimes[:2]})
    finally:
        for stop in stops:
            stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("graceful", [True, False])
async def test_real_process_sigterm_releases_and_crash_is_fenced(graceful: bool) -> None:
    environment = {**os.environ, "REBASE_DB_NAME": settings.DATABASES["default"]["NAME"]}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "manage.py", "runsequencer", env=environment,
        cwd=Path(__file__).resolve().parents[1],
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    assert process.stdout is not None
    release_guard = Event()
    guard_held = Event()
    guard: asyncio.Task[None] | None = None
    try:
        line = await asyncio.wait_for(process.stdout.readline(), 5)
        assert line.startswith(b"Sequencer listening on seq.")
        owner = UUID(line.decode("ascii").strip().rsplit(".", 1)[1])

        def active() -> tuple[int, int] | None:
            return ShardOwnership.objects.filter(owner_id=owner).order_by("shard_id").values_list(
                "shard_id", "epoch",
            ).first()

        async with asyncio.timeout(5):
            while (leased := await database(active)) is None:
                await asyncio.sleep(0.02)

        def hold_write_guard() -> None:
            with transaction.atomic():
                lock_lease(leased[0], for_edit=True)
                guard_held.set()
                assert release_guard.wait(4)

        if not graceful:
            guard = asyncio.create_task(database(hold_write_guard))
            assert await asyncio.to_thread(guard_held.wait, 1)
        process.send_signal(signal.SIGTERM)
        if not graceful:
            async with asyncio.timeout(1):
                while not await database(lambda: SequencerWorker.objects.filter(
                    pk=owner, draining=True,
                ).exists()):
                    await asyncio.sleep(0.01)
            process.kill()
        assert await asyncio.wait_for(process.wait(), 8) == (0 if graceful else -signal.SIGKILL)
        release_guard.set()
        if guard is not None:
            await guard
        membership = await database(lambda: SequencerWorker.objects.get(pk=owner))
        assert membership.draining
        if graceful:
            assert await database(active) is None
        else:
            shard, epoch = leased
            other = uuid4()
            await database(lambda: register_worker(other))
            assert await database(lambda: acquire_shard(other, shard)) is None
            await database(lambda: ShardOwnership.objects.filter(pk=shard).update(
                lease_expires_at=database_time() - TARGET_GRACE,
            ))
            assert await database(lambda: acquire_shard(other, shard)) == epoch + 1
            assert not await database(lambda: transfer_shard(owner, shard, epoch))
    finally:
        release_guard.set()
        if guard is not None:
            await guard
        if process.returncode is None:
            process.kill()
            await process.wait()

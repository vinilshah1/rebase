"""Start the process-addressed sequencer receive loop."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import cast
from uuid import UUID, uuid4

from channels.layers import get_channel_layer
from django.core.management.base import BaseCommand
from django.db import DatabaseError, connection
from django.db.models import Q

from sequencing.ingress import SequencerIngress
from sequencing.leases import acquire_shard, database_time, renew_shard
from sequencing.models import SequencerWorker, ShardOwnership
from sync.transport import SequencerTransport as SequencerTransport


def _refresh(worker_id: UUID) -> dict[int, int]:
    now = database_time()
    SequencerWorker.objects.filter(pk=worker_id, draining=False).update(last_heartbeat_at=now)
    leases = dict(
        ShardOwnership.objects.filter(owner_id=worker_id).values_list("shard_id", "epoch")
    )
    active: dict[int, int] = {}
    available = set(
        ShardOwnership.objects.filter(
            Q(owner_id__isnull=True) | Q(lease_expires_at__lte=now)
        ).values_list("shard_id", flat=True)
    )
    for shard in sorted(leases.keys() | available):
        epoch = leases.get(shard)
        if epoch is not None and renew_shard(worker_id, shard, epoch):
            active[shard] = epoch
        else:
            acquired = acquire_shard(worker_id, shard)
            if acquired is not None:
                active[shard] = acquired
    return active


def _refresh_and_close(worker_id: UUID) -> dict[int, int]:
    try:
        return _refresh(worker_id)
    finally:
        connection.close()


class Command(BaseCommand):
    help = "Run the guarded production sequencer on a process-addressed channel."

    def handle(self, *args: object, **options: object) -> None:
        worker_id = uuid4()
        now = database_time()
        SequencerWorker.objects.create(pk=worker_id, started_at=now, last_heartbeat_at=now)
        connection.close()
        try:
            asyncio.run(self.receive(worker_id))
        except KeyboardInterrupt:
            pass
        finally:
            SequencerWorker.objects.filter(pk=worker_id).update(draining=True)
            connection.close()

    async def receive(self, worker_id: UUID) -> None:
        layer = cast(SequencerTransport, get_channel_layer())
        ingress = SequencerIngress(worker_id, layer)
        loop = asyncio.get_running_loop()
        maintenance = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sequencer-leases")

        async def maintain(initial: dict[int, int]) -> None:
            prior = initial
            while True:
                await asyncio.sleep(3)
                try:
                    actual = await loop.run_in_executor(maintenance, _refresh_and_close, worker_id)
                    for shard, epoch in prior.items():
                        if actual.get(shard) != epoch:
                            ingress.rooms.invalidate_shard(shard, epoch)
                    ingress.admitting = True
                    prior = actual
                except DatabaseError:
                    ingress.admitting = False

        try:
            await asyncio.wait_for(
                layer.send(ingress.address, {"type": "runtime.startup"}), timeout=0.5
            )
            await asyncio.wait_for(layer.receive(ingress.address), timeout=3)
            active = await loop.run_in_executor(maintenance, _refresh_and_close, worker_id)
            self.stdout.write(f"Sequencer listening on {ingress.address}")
            self.stdout.flush()
            async with asyncio.TaskGroup() as group:
                group.create_task(maintain(active))
                group.create_task(ingress.receive())
        finally:
            drained = await ingress.drain(5)
            maintenance.shutdown(wait=False)
            await layer.close_pools()
            if not drained:
                # Active helper threads cannot be abandoned safely in this process.
                import os

                os._exit(1)

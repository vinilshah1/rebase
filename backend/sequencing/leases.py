"""PostgreSQL shard fencing shared by edit admission and lease acquisition."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from django.db import connection, transaction
from django.db.models import Exists, OuterRef

from .models import SequencerWorker, ShardOwnership
from .shards import SHARD_COUNT

LEASE_DURATION = timedelta(seconds=15)
MEMBERSHIP_WINDOW = timedelta(seconds=12)
TARGET_GRACE = timedelta(seconds=3)


@dataclass(frozen=True)
class ShardLease:
    owner_id: UUID | None
    epoch: int
    expires_at: datetime | None
    target_id: UUID | None
    unowned_since: datetime | None

    def active_at(self, now: datetime) -> bool:
        return self.expires_at is not None and self.expires_at > now


@dataclass(frozen=True)
class LeaseGrant:
    epoch: int
    fallback: bool


def lock_lease(shard: int, *, for_edit: bool) -> tuple[ShardLease, datetime]:
    """Read the database clock only after the conflicting shard row lock is acquired."""
    lock = "FOR SHARE" if for_edit else "FOR NO KEY UPDATE"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT owner_id, epoch, lease_expires_at, target_owner_id, unowned_since "
            f"FROM shard_ownership WHERE shard_id = %s {lock}",
            [shard],
        )
        values = cast(
            tuple[UUID | None, int, datetime | None, UUID | None, datetime | None],
            cursor.fetchone(),
        )
    return ShardLease(*values), database_time()


def database_time() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        (now,) = cast(tuple[datetime], cursor.fetchone())
    return now


def eligible_workers(now: datetime) -> tuple[UUID, ...]:
    return tuple(
        SequencerWorker.objects.filter(
            draining=False, last_heartbeat_at__gte=now - MEMBERSHIP_WINDOW
        ).order_by("id").values_list("id", flat=True)[:SHARD_COUNT]
    )


def register_worker(worker_id: UUID) -> None:
    now = database_time()
    SequencerWorker.objects.create(pk=worker_id, started_at=now, last_heartbeat_at=now)


def heartbeat_worker(worker_id: UUID) -> bool:
    with transaction.atomic(durable=True):
        worker = SequencerWorker.objects.select_for_update(no_key=True).filter(pk=worker_id).first()
        now = database_time()
        if worker is None or worker.last_heartbeat_at < now - MEMBERSHIP_WINDOW:
            return False
        worker.last_heartbeat_at = now
        worker.save(update_fields=["last_heartbeat_at"])
    return True


def mark_draining(worker_id: UUID) -> None:
    SequencerWorker.objects.filter(pk=worker_id).update(draining=True)


def prune_workers() -> int:
    """Remove a bounded batch of expired memberships without touching ownership."""
    with transaction.atomic(durable=True):
        now = database_time()
        candidates = list(
            SequencerWorker.objects.filter(last_heartbeat_at__lt=now - MEMBERSHIP_WINDOW)
            .filter(
                ~Exists(ShardOwnership.objects.filter(owner=OuterRef("pk"))),
                ~Exists(ShardOwnership.objects.filter(target_owner=OuterRef("pk"))),
            )
            .select_for_update(skip_locked=True)
            .order_by("last_heartbeat_at", "id").values_list("pk", flat=True)[:SHARD_COUNT]
        )
        removed, _ = SequencerWorker.objects.filter(pk__in=candidates).delete()
    return removed


def read_shards(*, lock: bool = False) -> dict[int, ShardLease]:
    shards = ShardOwnership.objects.order_by("shard_id")
    if lock:
        shards = shards.select_for_update(no_key=True)
    rows = shards.values_list(
        "shard_id", "owner_id", "epoch", "lease_expires_at", "target_owner_id", "unowned_since"
    )
    return {
        shard: ShardLease(owner, epoch, expires, target, unowned)
        for shard, owner, epoch, expires, target, unowned in rows
    }


def scan_shards() -> tuple[datetime, dict[int, ShardLease], tuple[UUID, ...]]:
    now = database_time()
    return now, read_shards(), eligible_workers(now)


def acquire_shard(worker_id: UUID, shard: int) -> int | None:
    """Acquire an available shard for a registered worker, returning its committed epoch."""
    grant = claim_shard(worker_id, shard)
    return grant.epoch if grant is not None else None


def claim_shard(worker_id: UUID, shard: int) -> LeaseGrant | None:
    if not 0 <= shard < SHARD_COUNT:
        raise ValueError("Invalid shard")
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '200ms'")
        lease, now = lock_lease(shard, for_edit=False)
        if lease.active_at(now):
            return None
        eligible = eligible_workers(now)
        if worker_id not in eligible:
            return None
        available_since = lease.expires_at or lease.unowned_since
        fallback = lease.target_id in eligible and lease.target_id != worker_id
        if fallback and (available_since is None or now < available_since + TARGET_GRACE):
            return None
        epoch = lease.epoch + 1
        ShardOwnership.objects.filter(pk=shard).update(
            owner_id=worker_id,
            epoch=epoch,
            lease_expires_at=now + LEASE_DURATION,
            unowned_since=None,
        )
    return LeaseGrant(epoch, fallback)


def renew_shard(worker_id: UUID, shard: int, epoch: int) -> bool:
    """Renew a still-valid lease using the same row lock as acquisition."""
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '200ms'")
        lease, now = lock_lease(shard, for_edit=False)
        if lease.owner_id != worker_id or lease.epoch != epoch or not lease.active_at(now):
            return False
        ShardOwnership.objects.filter(pk=shard).update(lease_expires_at=now + LEASE_DURATION)
    return True


def release_shard(worker_id: UUID, shard: int, epoch: int, *, transfer: bool = False) -> bool:
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '200ms'")
        lease, now = lock_lease(shard, for_edit=False)
        if lease.owner_id != worker_id or lease.epoch != epoch or not lease.active_at(now):
            return False
        if transfer and (
            lease.target_id == worker_id or lease.target_id not in eligible_workers(now)
        ):
            return False
        ShardOwnership.objects.filter(pk=shard).update(
            owner=None, lease_expires_at=None, unowned_since=now,
        )
    return True


def transfer_shard(worker_id: UUID, shard: int, epoch: int) -> bool:
    return release_shard(worker_id, shard, epoch, transfer=True)

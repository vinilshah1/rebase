"""PostgreSQL shard fencing shared by edit admission and lease acquisition."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from django.db import connection, transaction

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


def acquire_shard(worker_id: UUID, shard: int) -> int | None:
    """Acquire an available shard for a registered worker, returning its committed epoch."""
    if not 0 <= shard < SHARD_COUNT:
        raise ValueError("Invalid shard")
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '200ms'")
        lease, now = lock_lease(shard, for_edit=False)
        if lease.active_at(now):
            return None
        eligible = set(
            SequencerWorker.objects.filter(
                draining=False, last_heartbeat_at__gte=now - MEMBERSHIP_WINDOW
            )
            .order_by("id")
            .values_list("id", flat=True)[:SHARD_COUNT]
        )
        if worker_id not in eligible:
            return None
        available_since = lease.expires_at or lease.unowned_since
        if (
            lease.target_id in eligible
            and lease.target_id != worker_id
            and (available_since is None or now < available_since + TARGET_GRACE)
        ):
            return None
        epoch = lease.epoch + 1
        ShardOwnership.objects.filter(pk=shard).update(
            owner_id=worker_id,
            epoch=epoch,
            lease_expires_at=now + LEASE_DURATION,
            unowned_since=None,
        )
    return epoch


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

"""Deterministic shard placement using an advisory-locked membership plan."""

from collections import deque
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from django.db import connection, transaction

from .leases import ShardLease, database_time, eligible_workers, read_shards
from .models import ShardOwnership, ShardPlan

PLANNER_LOCK = 73190001
STABILIZATION = timedelta(seconds=3)
type PlanStatus = Literal["busy", "stabilizing", "unchanged", "applied"]


def plan_targets(
    shards: dict[int, ShardLease], members: tuple[UUID, ...], now: datetime
) -> dict[int, UUID | None]:
    if not members:
        return dict.fromkeys(shards)

    members = tuple(sorted(members))
    quotient, remainder = divmod(len(shards), len(members))
    capacity = {owner: quotient + (index < remainder) for index, owner in enumerate(members)}
    targets: dict[int, UUID | None] = {}
    for shard, lease in sorted(shards.items()):
        owner = lease.owner_id
        if owner is not None and capacity.get(owner, 0) > 0 and lease.active_at(now):
            targets[shard] = owner
            capacity[owner] -= 1
    for shard, lease in sorted(shards.items()):
        target = lease.target_id
        if shard not in targets and target is not None and capacity.get(target, 0) > 0:
            targets[shard] = target
            capacity[target] -= 1
    remaining = deque(owner for owner, free in capacity.items() for _ in range(free))
    for shard in sorted(shards.keys() - targets.keys()):
        targets[shard] = remaining.popleft()
    return targets


def replan() -> PlanStatus:
    with transaction.atomic(durable=True), connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [PLANNER_LOCK])
        result = cursor.fetchone()
        if result is None or result[0] is not True:
            return "busy"
        cursor.execute("SET LOCAL lock_timeout = '200ms'")
        plan = ShardPlan.objects.get(pk=1)
        now = database_time()
        members = eligible_workers(now)
        member_ids = [str(member) for member in members]
        if plan.observed_members != member_ids:
            plan.observed_members = member_ids
            plan.observed_since = now
            plan.save(update_fields=["observed_members", "observed_since"])
        if plan.generation and now - plan.observed_since < STABILIZATION:
            return "stabilizing"

        existing = read_shards()
        if plan.applied_members == member_ids and _valid_targets(existing, members):
            return "unchanged"

        shards = read_shards(lock=True)
        now = database_time()
        if eligible_workers(now) != members:
            # The next tick observes the new membership before publishing a plan.
            return "stabilizing"
        targets = plan_targets(shards, members, now)
        generation = plan.generation + 1
        changed = [
            ShardOwnership(shard_id=shard, target_owner_id=target, assignment_generation=generation)
            for shard, target in targets.items() if shards[shard].target_id != target
        ]
        if changed:
            ShardOwnership.objects.bulk_update(changed, ["target_owner", "assignment_generation"])
        plan.generation = generation
        plan.applied_members = member_ids
        plan.save(update_fields=["generation", "applied_members"])
    return "applied"


def _valid_targets(shards: dict[int, ShardLease], members: tuple[UUID, ...]) -> bool:
    if not members:
        return all(shard.target_id is None for shard in shards.values())
    counts = dict.fromkeys(members, 0)
    for shard in shards.values():
        target = shard.target_id
        if target is None or target not in counts:
            return False
        counts[target] += 1
    quotient, remainder = divmod(len(shards), len(members))
    return all(counts[worker] == quotient + (i < remainder) for i, worker in enumerate(members))

from uuid import uuid4

from django.db import models
from django.db.models import Q
from django.utils import timezone

from .shards import SHARD_COUNT


class SequencerWorker(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    started_at = models.DateTimeField(default=timezone.now)
    last_heartbeat_at = models.DateTimeField(default=timezone.now)
    draining = models.BooleanField(default=False)

    class Meta:
        db_table = "sequencer_workers"


class ShardOwnership(models.Model):
    shard_id = models.PositiveSmallIntegerField(primary_key=True)
    owner = models.ForeignKey(
        SequencerWorker, on_delete=models.PROTECT, null=True, related_name="owned_shards"
    )
    target_owner = models.ForeignKey(
        SequencerWorker, on_delete=models.PROTECT, null=True, related_name="target_shards"
    )
    epoch = models.PositiveBigIntegerField(default=0)
    lease_expires_at = models.DateTimeField(null=True)
    unowned_since = models.DateTimeField(null=True)
    assignment_generation = models.PositiveBigIntegerField(default=0)

    class Meta:
        db_table = "shard_ownership"
        constraints = [
            models.CheckConstraint(condition=Q(shard_id__lt=SHARD_COUNT), name="shard_id_range"),
            models.CheckConstraint(
                condition=(
                    Q(owner__isnull=True, lease_expires_at__isnull=True)
                    | Q(owner__isnull=False, lease_expires_at__isnull=False)
                ),
                name="shard_owner_lease_pair",
            ),
        ]


class ShardPlan(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    generation = models.PositiveBigIntegerField(default=0)
    observed_members = models.JSONField(default=list)
    observed_since = models.DateTimeField(default=timezone.now)
    applied_members = models.JSONField(default=list)

    class Meta:
        db_table = "shard_plan"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="shard_plan_singleton"),
        ]

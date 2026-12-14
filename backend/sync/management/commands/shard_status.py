import json

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from sequencing.leases import database_time, eligible_workers, read_shards
from sequencing.models import ShardPlan


class Command(BaseCommand):
    help = "Show actual and target shard placement, lease deadlines and epochs as JSON."

    def handle(self, *args: object, **options: object) -> None:
        with transaction.atomic(durable=True), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            now = database_time()
            plan = ShardPlan.objects.get(pk=1)
            members = eligible_workers(now)
            shards = read_shards()
        self.stdout.write(json.dumps({
            "databaseTime": now.isoformat(),
            "generation": plan.generation,
            "eligibleWorkers": [str(worker) for worker in members],
            "uncoveredShards": [shard for shard, row in shards.items() if not row.active_at(now)],
            "shards": [
                {
                    "shard": shard,
                    "owner": str(row.owner_id) if row.owner_id is not None else None,
                    "target": str(row.target_id) if row.target_id is not None else None,
                    "epoch": row.epoch,
                    "expiresAt": row.expires_at.isoformat() if row.expires_at else None,
                    "active": row.active_at(now),
                }
                for shard, row in shards.items()
            ],
        }, indent=2))

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from sequencing.planner import replan


class Command(BaseCommand):
    help = "Run one shard-planner tick with normal membership stabilization."

    def handle(self, *args: object, **options: object) -> None:
        try:
            self.stdout.write(replan())
        except DatabaseError:
            raise CommandError("Shard planner could not complete this tick") from None

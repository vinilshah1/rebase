from uuid import UUID

from django.core.management.base import BaseCommand, CommandError, CommandParser

from sequencing.recovery import CorruptHistory, RoomKey, RoomUnavailable, clear_quarantine


class Command(BaseCommand):
    help = "Verify restored editing history and clear quarantine with the worker's current lease."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("document", type=UUID)
        parser.add_argument("worker", type=UUID)
        parser.add_argument("epoch", type=int)

    def handle(self, *args: object, **options: object) -> None:
        document = options["document"]
        worker = options["worker"]
        epoch = options["epoch"]
        assert isinstance(document, UUID) and isinstance(worker, UUID) and isinstance(epoch, int)
        try:
            clear_quarantine(worker, RoomKey(document, epoch))
        except CorruptHistory as exc:
            raise CommandError("Editing history failed validation") from exc
        except RoomUnavailable as exc:
            raise CommandError(f"Could not validate editing history ({exc.status})") from exc
        self.stdout.write("Editing history validated")

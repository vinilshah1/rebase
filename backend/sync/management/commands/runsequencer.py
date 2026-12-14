"""Start the supervised process-addressed sequencer."""

import asyncio
import os
import signal
from typing import cast
from uuid import uuid4

from channels.layers import get_channel_layer
from django.core.management.base import BaseCommand, CommandError

from sequencing.worker import SequencerRuntime, UnsafeShutdown, WorkerUnavailable
from sync.transport import SequencerTransport


class Command(BaseCommand):
    help = "Run the guarded production sequencer on a process-addressed channel."

    def handle(self, *args: object, **options: object) -> None:
        try:
            asyncio.run(self.serve())
        except WorkerUnavailable as exc:
            raise CommandError(str(exc)) from None

    async def serve(self) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signum, stop.set)
        runtime = SequencerRuntime(uuid4(), cast(SequencerTransport, get_channel_layer()))

        def ready() -> None:
            self.stdout.write(f"Sequencer listening on {runtime.ingress.address}")
            self.stdout.flush()

        try:
            await runtime.run(stop, ready)
        except UnsafeShutdown as exc:
            self.stderr.write(str(exc))
            self.stderr.flush()
            # A still-running helper may hold a transaction and prevent interpreter shutdown.
            os._exit(1)
        finally:
            for signum in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(signum)

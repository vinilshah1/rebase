"""Start the process-addressed sequencer receive loop."""

import asyncio
from typing import Protocol, cast
from uuid import uuid4

from channels.layers import get_channel_layer
from django.core.management.base import BaseCommand
from django.db import connection


class SequencerTransport(Protocol):
    async def send(self, channel: str, message: dict[str, object]) -> None: ...
    async def receive(self, channel: str) -> object: ...
    async def close_pools(self) -> None: ...


class Command(BaseCommand):
    help = "Run the production sequencer transport loop."

    def handle(self, *args: object, **options: object) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        connection.close()
        try:
            asyncio.run(self.receive())
        except KeyboardInterrupt:
            pass

    async def receive(self) -> None:
        layer = cast(SequencerTransport, get_channel_layer())
        address = f"seq.{uuid4().hex}"
        try:
            # Confirm the actual transport before reporting startup.
            await asyncio.wait_for(layer.send(address, {"type": "runtime.startup"}), timeout=0.5)
            await asyncio.wait_for(layer.receive(address), timeout=3)
            self.stdout.write(f"Sequencer listening on {address}")
            self.stdout.flush()
            while True:
                await layer.receive(address)
                self.stderr.write("Discarded message before production submission is enabled")
        finally:
            await layer.close_pools()

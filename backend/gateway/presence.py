"""Bounded, best-effort Valkey publishing for ephemeral cursor frames."""

import asyncio
import time
import unicodedata
from typing import Protocol, cast
from uuid import UUID

from django.conf import settings
from redis.asyncio import Redis
from redis.exceptions import RedisError

from sync.protocol import BOUNDS, encode_frame

PRESENCE_PREFIX = "rebase:v2:presence:"
TTL_MS = BOUNDS["presenceTtlMs"]
UPDATE_INTERVAL = 1 / BOUNDS["presenceUpdatesPerSecond"]
MAX_MESSAGE_BYTES = 4096
LEAVE_PREFIX = "leave:"
COLORS = ("lake", "mulberry", "pine", "ochre")


def wall_ms() -> int:
    return time.time_ns() // 1_000_000


def display_name(value: str) -> str:
    return (
        "".join(char for char in value if not unicodedata.category(char).startswith("C"))
        .strip()[:100] or "Collaborator"
    )


class Publisher(Protocol):
    async def publish(self, channel: str, message: str) -> int: ...


class PresencePublisher:
    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._pending: dict[str, tuple[UUID, int, str]] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def offer(self, document_id: UUID, frame: dict[str, object], *, leave: bool) -> None:
        key = cast(str, frame["presenceId"])
        if self._closed or (key not in self._pending and len(self._pending) >= self._capacity):
            return
        text = encode_frame(frame, "server")
        self._pending[key] = (
            document_id,
            cast(int, frame["expiresAt"]) + (TTL_MS if leave else 0),
            f"{LEAVE_PREFIX}{text}" if leave else text,
        )
        self._wake.set()
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        async with Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            settings.VALKEY_URL, socket_connect_timeout=0.25, socket_timeout=0.25
        ) as redis:  # pyright: ignore[reportUnknownMemberType]
            publisher = cast(Publisher, redis)
            while not self._closed:
                if not self._pending:
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                document_id, deadline, text = self._pending.pop(next(iter(self._pending)))
                if wall_ms() >= deadline:
                    continue
                try:
                    async with asyncio.timeout(0.25):
                        await publisher.publish(f"{PRESENCE_PREFIX}{document_id}", text)
                except (OSError, RedisError, TimeoutError):
                    self._pending.clear()
                    await asyncio.sleep(0.25)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._pending.clear()

"""Run against the disposable PostgreSQL and Valkey services from the README."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier
from typing import cast
from uuid import uuid4

import pytest
from channels.exceptions import ChannelFull
from channels.layers import get_channel_layer
from django.db import connections
from pytest_django.plugin import DjangoDbBlocker
from redis.asyncio import Redis
from redis.exceptions import AuthenticationError, ConnectionError

from sync.management.commands.runsequencer import SequencerTransport

pytestmark = pytest.mark.skipif(
    os.environ.get("REBASE_TEST_RUNTIME") != "1", reason="Requires isolated runtime services"
)


def test_postgresql_connections_and_executor_lanes(django_db_blocker: DjangoDbBlocker) -> None:
    # Edit, gateway, lease and heartbeat can all reach PostgreSQL independently.
    lane_sizes = (4, 8, 1, 1)
    all_connected = Barrier(sum(lane_sizes), timeout=10)

    def check_connection() -> int:
        database = connections["default"]
        try:
            backend_pids: list[int] = []
            for attempt in range(2):
                with database.cursor() as cursor:
                    cursor.execute("SHOW transaction_timeout")
                    assert cursor.fetchone() == ("5s",)
                    cursor.execute("SELECT pg_backend_pid(), current_setting('server_version_num')")
                    row = cursor.fetchone()
                    assert row is not None
                    pid, version = row
                    assert 180000 <= int(version) < 190000
                    backend_pids.append(int(pid))
                if attempt == 0:
                    database.close()
            assert backend_pids[0] != backend_pids[1]
            all_connected.wait()
            return backend_pids[1]
        finally:
            database.close()

    with django_db_blocker.unblock(), ExitStack() as stack:
        lanes = [stack.enter_context(ThreadPoolExecutor(size)) for size in lane_sizes]
        futures = [
            lane.submit(check_connection)
            for lane, size in zip(lanes, lane_sizes, strict=True)
            for _ in range(size)
        ]
        assert len({future.result() for future in futures}) == sum(lane_sizes)


async def test_valkey_acl_tls_and_channels() -> None:
    url = os.environ["REBASE_VALKEY_URL"]
    assert url.startswith("rediss://")
    async with Redis(
        host=os.environ["REBASE_TEST_VALKEY_HOST"],
        port=int(os.environ["REBASE_TEST_VALKEY_PORT"]),
        ssl=True,
        ssl_ca_certs=os.environ["REBASE_TEST_VALKEY_CA"],
    ) as unauthenticated:
        with pytest.raises(AuthenticationError):
            await unauthenticated.execute_command("PING")  # pyright: ignore[reportUnknownMemberType]
    async with Redis(
        host=os.environ["REBASE_TEST_VALKEY_HOST"],
        port=int(os.environ["REBASE_TEST_VALKEY_PORT"]),
    ) as plaintext:
        with pytest.raises(ConnectionError):
            await plaintext.execute_command("PING")  # pyright: ignore[reportUnknownMemberType]

    layer = cast(SequencerTransport, get_channel_layer())
    sender = f"seq.{uuid4().hex}"
    reply = f"gw.{uuid4().hex}"
    message: dict[str, object] = {"type": "rebase.runtime", "payload": b"\x00\xff", "reply": reply}
    try:
        for name in (sender, reply):
            await asyncio.wait_for(layer.send(name, message), timeout=0.5)
            assert await asyncio.wait_for(layer.receive(name), timeout=2) == message
        for _ in range(512):
            await asyncio.wait_for(layer.send(sender, message), timeout=0.5)
        with pytest.raises(ChannelFull):
            await layer.send(sender, message)
        await asyncio.sleep(11)  # Exercise the configured 10-second expiry.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(layer.receive(sender), timeout=0.5)
        await layer.send(sender, message)
        assert await asyncio.wait_for(layer.receive(sender), timeout=2) == message
    finally:
        await layer.close_pools()

import asyncio
import socket
from collections.abc import Callable
from typing import cast

import pytest
import uvicorn
from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, Scope

from .writer import DeliveryStopped, SocketWriter


async def test_outgoing_limits_include_the_frame_already_in_progress() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    reasons: list[str] = []

    async def send(text: str) -> None:
        entered.set()
        await release.wait()

    async def fail(reason: str) -> None:
        reasons.append(reason)

    writer = SocketWriter(send, fail, lambda: True, max_frames=2, max_bytes=8)
    try:
        assert writer.offer("abcd", guarded=True)
        await asyncio.wait_for(entered.wait(), 1)
        assert writer.offer("efgh", guarded=True)
        assert not writer.offer("i", guarded=True)
        await asyncio.sleep(0)
        assert reasons == ["outgoing_overflow"]
    finally:
        release.set()
        await writer.close()


async def test_stale_access_drops_a_document_frame_before_the_socket_write() -> None:
    messages: list[str] = []
    reasons: list[str] = []

    async def send(text: str) -> None:
        messages.append(text)

    async def fail(reason: str) -> None:
        reasons.append(reason)

    writer = SocketWriter(send, fail, lambda: False)
    try:
        await writer.send("ping", guarded=False)
        with pytest.raises(DeliveryStopped):
            await writer.send("editing history", guarded=True)
        assert messages == ["ping"]
        assert reasons == ["access_check_stale"]
    finally:
        await writer.close()


async def test_revocation_purges_a_full_fifo_and_pending_presence_before_control() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    messages: list[str] = []

    async def send(text: str) -> None:
        if text == "in flight":
            entered.set()
            await release.wait()
        messages.append(text)

    async def fail(reason: str) -> None:
        pytest.fail(reason)

    writer = SocketWriter(send, fail, lambda: True, max_frames=2)
    try:
        assert writer.offer("in flight", guarded=True)
        await asyncio.wait_for(entered.wait(), 1)
        waiting = asyncio.create_task(writer.send("queued snapshot", guarded=True))
        await asyncio.sleep(0)
        writer.offer_presence("peer", 1, asyncio.get_running_loop().time() + 6, "presence")
        delivery = writer.terminate("access changed")
        assert not writer.offer("late committed", guarded=True)
        with pytest.raises(DeliveryStopped):
            await waiting
        release.set()
        await asyncio.wait_for(delivery, 1)
        assert messages == ["in flight", "access changed"]
    finally:
        await writer.close()


async def test_presence_is_replaceable_and_ordered_frames_take_priority() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    messages: list[str] = []

    async def send(text: str) -> None:
        if text == "first":
            entered.set()
            await release.wait()
        messages.append(text)

    async def fail(reason: str) -> None:
        pytest.fail(reason)

    writer = SocketWriter(send, fail, lambda: True, max_frames=2)
    try:
        assert writer.offer("first", guarded=True)
        await asyncio.wait_for(entered.wait(), 1)
        expires = asyncio.get_running_loop().time() + 6
        for revision in range(1, 100):
            writer.offer_presence("one peer", revision, expires, str(revision))
        writer.offer_presence("one peer", 2, expires, "stale")
        writer.offer_presence("expired peer", 1, expires - 6, "expired")
        assert writer.offer("second", guarded=True)
        release.set()
        await wait_until(lambda: len(messages) >= 3, 1)
        await writer.close()
        assert messages == ["first", "second", "99"]
    finally:
        await writer.close()


async def wait_until(predicate: Callable[[], bool], timeout: float) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_uvicorn_nonreading_socket_reaches_write_deadline() -> None:
    loop = asyncio.get_running_loop()
    failure: asyncio.Future[str] = loop.create_future()

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        assert scope["type"] == "websocket"
        assert (await receive())["type"] == "websocket.connect"
        await send({"type": "websocket.accept", "subprotocol": None, "headers": []})

        async def write(text: str) -> None:
            await send({"type": "websocket.send", "text": text, "bytes": None})

        async def failed(reason: str) -> None:
            if not failure.done():
                failure.set_result(reason)
            try:
                await asyncio.wait_for(
                    send({"type": "websocket.close", "code": 1013, "reason": None}), 0.5
                )
            except (OSError, TimeoutError):
                pass

        writer = SocketWriter(write, failed, lambda: True, send_timeout=0.15)
        try:
            for _ in range(256):
                await writer.send("x" * 120_000, guarded=True)
        except DeliveryStopped:
            pass
        finally:
            await writer.close()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.setblocking(False)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            lifespan="off",
            ws="auto",
            ws_per_message_deflate=False,
            log_level="critical",
            timeout_graceful_shutdown=2,
        )
    )
    running = asyncio.create_task(server.serve(sockets=[listener]))
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    tcp.setblocking(False)
    stream: asyncio.StreamWriter | None = None
    try:
        await wait_until(lambda: server.started, 3)
        await loop.sock_connect(tcp, listener.getsockname())
        reader, stream = await asyncio.open_connection(sock=tcp)
        stream.write(
            b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
            b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
        )
        await stream.drain()
        response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        assert response.startswith(b"HTTP/1.1 101")
        cast(asyncio.Transport, stream.transport).pause_reading()
        assert await asyncio.wait_for(failure, 5) == "socket_send_timeout"
    finally:
        if stream is not None:
            stream.transport.abort()
        else:
            tcp.close()
        server.should_exit = True
        await asyncio.wait_for(running, 5)
        listener.close()

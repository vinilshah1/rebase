"""A bounded single writer for each WebSocket."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sync.protocol import BOUNDS

SEND_TIMEOUT = 2.0
OLDEST_FRAME = 5.0
type Send = Callable[[str], Awaitable[None]]
type Fail = Callable[[str], Awaitable[None]]


class DeliveryStopped(Exception):
    pass


@dataclass(frozen=True)
class _Frame:
    text: str
    bytes: int
    queued_at: float
    guarded: bool
    sent: asyncio.Future[None] | None


class SocketWriter:
    def __init__(
        self,
        send: Send,
        fail: Fail,
        can_deliver: Callable[[], bool],
        *,
        max_frames: int = BOUNDS["outgoingFrames"],
        max_bytes: int = BOUNDS["outgoingBytes"],
        send_timeout: float = SEND_TIMEOUT,
    ) -> None:
        self._send = send
        self._fail = fail
        self._can_deliver = can_deliver
        self._max_frames = max_frames
        self._max_bytes = max_bytes
        self._send_timeout = send_timeout
        self._queue: asyncio.Queue[_Frame] = asyncio.Queue(maxsize=max_frames)
        self._frames = self._bytes = 0
        self._closed = False
        self._failure: asyncio.Future[None] | None = None
        self._task = asyncio.create_task(self._run())

    def _stop(self, reason: str) -> None:
        if not self._closed:
            self._closed = True
            self._failure = asyncio.ensure_future(self._fail(reason))

    def _enqueue(self, text: str, guarded: bool, waiter: asyncio.Future[None] | None) -> bool:
        if self._closed:
            return False
        size = len(text.encode("utf-8"))
        if self._frames >= self._max_frames or self._bytes + size > self._max_bytes:
            self._stop("outgoing_overflow")
            return False
        frame = _Frame(text, size, asyncio.get_running_loop().time(), guarded, waiter)
        self._frames += 1
        self._bytes += size
        self._queue.put_nowait(frame)
        return True

    def offer(self, text: str, *, guarded: bool) -> bool:
        return self._enqueue(text, guarded, None)

    async def send(self, text: str, *, guarded: bool) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        if not self._enqueue(text, guarded, future):
            raise DeliveryStopped()
        await future

    def _retire(self, frame: _Frame, *, sent: bool) -> None:
        self._frames -= 1
        self._bytes -= frame.bytes
        if frame.sent is not None and not frame.sent.done():
            if sent:
                frame.sent.set_result(None)
            else:
                frame.sent.set_exception(DeliveryStopped())

    async def _run(self) -> None:
        try:
            while not self._closed:
                frame = await self._queue.get()
                sent = False
                try:
                    if self._closed:
                        return
                    if frame.guarded and not self._can_deliver():
                        self._stop("access_check_stale")
                        return
                    age = asyncio.get_running_loop().time() - frame.queued_at
                    remaining = OLDEST_FRAME - age
                    if remaining <= 0:
                        self._stop("outgoing_expired")
                        return
                    try:
                        await asyncio.wait_for(
                            self._send(frame.text), min(self._send_timeout, remaining)
                        )
                    except TimeoutError:
                        self._stop("socket_send_timeout")
                        return
                    except OSError:
                        self._stop("socket_disconnected")
                        return
                    sent = True
                finally:
                    self._retire(frame, sent=sent)
        finally:
            self._closed = True
            while not self._queue.empty():
                self._retire(self._queue.get_nowait(), sent=False)

    async def close(self) -> None:
        self._closed = True
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self._failure is not None:
            await asyncio.gather(self._failure, return_exceptions=True)

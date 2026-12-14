"""A bounded single writer for each WebSocket."""

import asyncio
from collections import deque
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
        self._queue: deque[_Frame] = deque()
        self._presence: dict[str, tuple[int, float, str]] = {}
        self._wake = asyncio.Event()
        self._terminal: str | None = None
        self._frames = self._bytes = 0
        self._closed = False
        self._failure: asyncio.Future[None] | None = None
        self._task = asyncio.create_task(self._run())

    def _stop(self, reason: str) -> None:
        if not self._closed:
            self._closed = True
            self._purge()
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
        self._queue.append(frame)
        self._wake.set()
        return True

    def offer(self, text: str, *, guarded: bool) -> bool:
        return self._enqueue(text, guarded, None)

    def offer_presence(self, identity: str, revision: int, expires: float, text: str) -> None:
        if self._closed:
            return
        previous = self._presence.get(identity)
        if previous is None and len(self._presence) >= BOUNDS["presencePeers"]:
            return
        if previous is None or revision > previous[0]:
            self._presence[identity] = revision, expires, text
            self._wake.set()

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

    def _purge(self) -> None:
        while self._queue:
            self._retire(self._queue.popleft(), sent=False)
        self._presence.clear()
        self._wake.set()

    def terminate(self, text: str) -> asyncio.Task[None]:
        if not self._closed:
            self._closed = True
            self._terminal = text
            self._purge()
        return self._task

    async def _write(self, text: str, remaining: float) -> bool:
        try:
            async with asyncio.timeout(min(self._send_timeout, remaining)):
                await self._send(text)
        except TimeoutError:
            self._stop("socket_send_timeout")
            return False
        except OSError:
            self._stop("socket_disconnected")
            return False
        return True

    async def _run(self) -> None:
        try:
            while not self._closed:
                now = asyncio.get_running_loop().time()
                if not self._queue:
                    if self._presence:
                        _, expires, text = self._presence.pop(next(iter(self._presence)))
                        if expires > now and self._can_deliver():
                            if not await self._write(text, self._send_timeout):
                                return
                        continue
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                frame = self._queue.popleft()
                sent = False
                try:
                    if frame.guarded and not self._can_deliver():
                        self._stop("access_check_stale")
                        return
                    remaining = OLDEST_FRAME - (now - frame.queued_at)
                    if remaining <= 0:
                        self._stop("outgoing_expired")
                        return
                    sent = await self._write(frame.text, remaining)
                    if not sent:
                        return
                finally:
                    self._retire(frame, sent=sent)
            if self._terminal is not None:
                await self._write(self._terminal, self._send_timeout)
        finally:
            self._closed = True
            self._purge()

    async def close(self) -> None:
        self._closed = True
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self._failure is not None:
            await asyncio.gather(self._failure, return_exceptions=True)

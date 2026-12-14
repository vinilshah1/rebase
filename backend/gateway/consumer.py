"""Same-origin v2 WebSocket ingress and ordered delivery."""

import asyncio
from base64 import b64encode
from typing import cast
from uuid import UUID, uuid4

from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.db import DatabaseError
from django.http import parse_cookie

from editing.identity import VerifiedIdentity
from sync.protocol import SNAPSHOT_FORMAT, ProtocolError, decode_frame, encode_frame

from .authorization import (
    Access,
    AccessChanged,
    Bootstrap,
    CommittedEvent,
    GatewayDenied,
    access,
    bootstrap,
    read_events,
    recheck,
)
from .presence import COLORS, TTL_MS, UPDATE_INTERVAL, display_name, wall_ms
from .transport import GatewayBusy, GatewayRuntime
from .writer import DeliveryStopped, SocketWriter

HELLO_LIMIT = 5.0
READY_LIMIT = 10.0
HEARTBEAT = 15.0
PONG_LIMIT = 10.0
ACCESS_INTERVAL = 2.0
ACCESS_DEADLINE = 5.0


class DocumentSocket(AsyncWebsocketConsumer):
    def __init__(self, *, runtime: GatewayRuntime) -> None:
        super().__init__()
        self.runtime = runtime
        self._reserved = False
        self._background: asyncio.Task[None] | None = None
        self._access_close: asyncio.Task[None] | None = None
        self._ready = False
        self._closing = False
        self._access_wake = asyncio.Event()
        self._syncing = False
        self._sync_id: UUID | None = None
        self._identity: VerifiedIdentity | None = None
        self._unresolved: tuple[object, object, object] | None = None
        self._writer: SocketWriter | None = None
        self._connection_id = uuid4()
        self._presence_id = uuid4()
        self._presence_revision = 0
        self._presence_left = False
        self._next_presence = 0.0
        self._cursor = 0
        self._watermark = 0
        self._nonce: str | None = None
        self._can_edit = False
        self._over_limit = 0

    async def connect(self) -> None:
        if "rebase.v2" not in self.scope.get("subprotocols", ()):
            await self.close(code=4400)
            return
        if "url_route" not in self.scope:
            await self.close(code=4400)
            return
        parameters = self.scope["url_route"]["kwargs"]
        self._document_id = cast(UUID, parameters["document_id"])
        headers = cast(list[tuple[bytes, bytes]], self.scope["headers"])
        cookies = "; ".join(value.decode("latin-1") for name, value in headers if name == b"cookie")
        session_key = (
            parse_cookie(cookies).get(settings.SESSION_COOKIE_NAME)
            if len(cookies) <= 8192
            else None
        )
        if not session_key or not self.runtime.reserve(self._document_id):
            await self.close(code=4403 if not session_key else 4503)
            return
        self._reserved = True
        self._session_key = session_key
        observed = asyncio.get_running_loop().time()
        try:
            self._access = await self.runtime.database(access, session_key, self._document_id)
        except (
            DatabaseError,
            GatewayBusy,
            GatewayDenied,
            TimeoutError,
            asyncio.CancelledError,
        ) as exc:
            self.runtime.release(self._document_id)
            self._reserved = False
            if isinstance(exc, asyncio.CancelledError):
                raise
            await self.close(code=4403 if isinstance(exc, GatewayDenied) else 4503)
            return
        now = asyncio.get_running_loop().time()
        self._tokens = 60.0
        self._last_token = now
        self._deadline = now + HELLO_LIMIT
        self._next_ping = now + HEARTBEAT
        self._last_access = observed
        self._access_version = self._access.document.access_version
        await self.accept(subprotocol="rebase.v2")
        self._writer = SocketWriter(self._write_raw, self._writer_failed, self._delivery_fresh)
        self.runtime.fanout.attach(self._document_id, self)
        self._background = asyncio.create_task(self._tick())

    async def disconnect(self, code: int) -> None:
        self._closing = True
        self._leave_presence()
        if self._background is not None:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
        if self._writer is not None:
            await self._writer.close()
        if self._access_close is not None:
            self._access_close.cancel()
            await asyncio.gather(self._access_close, return_exceptions=True)
        if self._reserved:
            self.runtime.fanout.detach(self._document_id, self)
            self.runtime.release(self._document_id)

    @property
    def live(self) -> bool:
        return self._ready and not self._closing

    @property
    def cursor(self) -> int:
        return self._cursor

    def _delivery_fresh(self) -> bool:
        return (
            not self._closing
            and asyncio.get_running_loop().time() - self._last_access < ACCESS_DEADLINE
        )

    def access_hint(self) -> None:
        self._access_wake.set()

    async def _write_raw(self, text: str) -> None:
        await self.send(text_data=text)

    async def _writer_failed(self, reason: str) -> None:
        if self._closing:
            return
        self._closing = True
        self._leave_presence()
        try:
            await asyncio.wait_for(self.close(code=4503, reason=reason), 2)
        except (TimeoutError, OSError):
            pass

    async def _send(self, message: dict[str, object]) -> None:
        if self._writer is None or self._closing:
            raise DeliveryStopped()
        await self._writer.send(
            encode_frame(message, "server"),
            guarded=message["type"] not in {"ping", "pong", "error"},
        )

    def _end_access(self, frame: dict[str, object], code: int) -> None:
        if self._closing:
            return
        self._closing = True
        self._leave_presence()
        writer = self._writer
        delivery = writer.terminate(encode_frame(frame, "server")) if writer else None
        reason = "access_changed" if "canEdit" in frame else None
        self._access_close = asyncio.create_task(self._close_access(delivery, code, reason))

    async def _close_access(
        self, delivery: asyncio.Task[None] | None, code: int, reason: str | None
    ) -> None:
        try:
            if delivery is not None:
                await asyncio.shield(delivery)
        finally:
            try:
                await asyncio.wait_for(self.close(code=code, reason=reason), 2)
            except (TimeoutError, OSError):
                pass

    async def _access_denied(self, exc: GatewayDenied) -> None:
        if isinstance(exc, AccessChanged):
            self._end_access({"type": "access_changed", "canEdit": exc.can_edit}, 4409)
        elif str(exc) == "permission_denied":
            self._end_access({"type": "access_changed", "revoked": True}, 4403)
        elif str(exc) == "document_quarantined":
            self._end_access({"type": "error", "code": str(exc)}, 4403)
        else:
            await self._deny(str(exc))

    async def _deny(self, reason: str, code: int = 4403) -> None:
        if self._closing:
            return
        try:
            await self._send({"type": "error", "code": reason})
        except DeliveryStopped:
            return
        finally:
            if not self._closing:
                self._closing = True
                try:
                    await asyncio.wait_for(self.close(code=code), 2)
                except (TimeoutError, OSError):
                    pass

    async def receive(self, text_data: str | None = None, bytes_data: bytes | None = None) -> None:
        if self._closing:
            return
        try:
            if text_data is None or bytes_data is not None:
                raise ProtocolError("Expected JSON text")
            frame = decode_frame(text_data, "client")
            kind = frame["type"]
            if kind == "hello" and self._sync_id is None and not self._syncing:
                await self._hello(frame)
            elif kind == "sync_ready" and self._sync_id is not None and not self._ready:
                if frame["syncId"] != str(self._sync_id) or frame["lastSeq"] != self._watermark:
                    raise ProtocolError("Incorrect sync_ready")
                self._ready = True
                self.runtime.fanout.mark(self._document_id)
            elif kind == "submit" and self._ready:
                await self._submit(frame)
            elif kind == "resync_request" and self._ready:
                self._closing = True
                await self.close(code=4409)
            elif kind == "pong" and frame["nonce"] == self._nonce:
                self._nonce = None
                self._next_ping = asyncio.get_running_loop().time() + HEARTBEAT
            elif kind == "ping":
                await self._send({"type": "pong", "nonce": frame["nonce"]})
            elif kind == "presence" and self._ready:
                self._receive_presence(frame)
            else:
                raise ProtocolError("Unexpected client frame")
        except DeliveryStopped:
            return
        except ProtocolError:
            await self._deny("invalid_frame", 4400)
        except GatewayDenied as exc:
            await self._access_denied(exc)
        except (DatabaseError, GatewayBusy, TimeoutError):
            await self._deny("temporarily_unavailable", 4503)

    async def _hello(self, frame: dict[str, object]) -> None:
        with self.runtime.sync_slot():
            await self._sync_baseline(frame)

    async def _sync_baseline(self, frame: dict[str, object]) -> None:
        self._syncing = True
        self._sync_total = asyncio.get_running_loop().time() + 300
        self._progress()
        peer = self.scope.get("client")
        ip = peer[0] if peer is not None else "unknown"
        observed = asyncio.get_running_loop().time()
        data = await self.runtime.database(
            bootstrap, self._session_key, self._document_id, frame, ip
        )
        self._validate_access(data.access)
        self._last_access = max(self._last_access, observed)
        self._identity = data.identity
        self._can_edit = data.progress.can_edit
        if data.access.document.access_version < self._access_version:
            await self._check_access()
        else:
            self._access_version = data.access.document.access_version
        self._watermark = data.progress.high_water
        self._cursor = data.base
        self._sync_id = uuid4()
        session: dict[str, object] = {
            "type": "session",
            "clientId": str(data.identity.client_id) if data.identity else None,
            "canEdit": self._can_edit,
            "connectionId": str(self._connection_id),
        }
        if data.new_credential is not None:
            session["resumeSecret"] = data.new_credential
        await self._send(session)
        head = cast(dict[str, object] | None, frame.get("head"))
        receipt = None
        if head is not None and data.progress.receipt_seq is not None:
            receipt = {
                "opId": head["opId"],
                "submissionSeq": head["submissionSeq"],
                "seq": data.progress.receipt_seq,
            }
        await self._send(
            {
                "type": "sync_begin",
                "syncId": str(self._sync_id),
                "mode": data.mode,
                "baseSeq": data.base,
                "highWater": self._watermark,
                "nextExpectedSubmissionSeq": data.progress.next_submission_seq,
                "headReceipt": receipt,
                "canEdit": self._can_edit,
                "formatVersion": SNAPSHOT_FORMAT,
            }
        )
        if data.mode == "full":
            await self._snapshot(data)
        while self._cursor < self._watermark:
            await self._page(self._watermark)
        await self._send(
            {"type": "sync_end", "syncId": str(self._sync_id), "highWater": self._watermark}
        )
        self._syncing = False
        self._deadline = asyncio.get_running_loop().time() + READY_LIMIT

    def _progress(self) -> None:
        self._deadline = min(asyncio.get_running_loop().time() + 30, self._sync_total)

    async def _snapshot(self, data: Bootstrap) -> None:
        sync_id = str(self._sync_id)
        index = 0
        for offset in range(0, len(data.text), 36_000):
            if asyncio.get_running_loop().time() - self._last_access >= ACCESS_INTERVAL:
                await self._check_access()
            text = b64encode(data.text[offset : offset + 36_000]).decode("ascii")
            await self._send(
                {"type": "snapshot_chunk", "syncId": sync_id, "chunkIndex": index, "textB64": text}
            )
            index += 1
            self._progress()
        for offset in range(0, len(data.runs), 256):
            if asyncio.get_running_loop().time() - self._last_access >= ACCESS_INTERVAL:
                await self._check_access()
            await self._send(
                {
                    "type": "snapshot_chunk",
                    "syncId": sync_id,
                    "chunkIndex": index,
                    "idListRuns": data.runs[offset : offset + 256],
                }
            )
            index += 1
            self._progress()
        await self._send(
            {
                "type": "snapshot_end",
                "syncId": sync_id,
                "chunkCount": index,
                "textUnits": len(data.text) // 2,
                "runCount": len(data.runs),
            }
        )

    def _validate_access(self, allowed: Access) -> None:
        if self._access.user_id != allowed.user_id:
            raise GatewayDenied("permission_denied")
        if self._access.role != allowed.role:
            raise AccessChanged(allowed.role != "viewer")

    async def _check_access(self) -> None:
        observed = asyncio.get_running_loop().time()
        editor = self._identity if self._can_edit else None
        allowed = await self.runtime.database(recheck, self._session_key, self._document_id, editor)
        if self._closing:
            raise DeliveryStopped()
        self._validate_access(allowed)
        if (
            editor is None and self._can_edit
            and allowed.document.access_version > self._access_version
        ):
            # A baseline installed an editor identity while this check was in flight.
            await self._check_access()
            return
        self._access_version = max(self._access_version, allowed.document.access_version)
        self._last_access = max(self._last_access, observed)

    async def _page(self, high_water: int) -> None:
        allowed, events = await self.runtime.database(
            read_events,
            self._session_key,
            self._document_id,
            self._cursor,
            high_water,
            self._identity.client_id if self._identity is not None else None,
        )
        self._validate_access(allowed)
        if allowed.document.access_version > self._access_version:
            await self._check_access()
        for event in events:
            await self._send(event)
            self._cursor = cast(int, event["seq"])
            self._progress()

    async def verify_delivery(self, *, force: bool = False) -> bool:
        if not self.live:
            return False
        if not force and asyncio.get_running_loop().time() - self._last_access < ACCESS_INTERVAL:
            return True
        try:
            await self._check_access()
        except GatewayDenied as exc:
            await self._access_denied(exc)
            return False
        except DeliveryStopped:
            return False
        except (DatabaseError, GatewayBusy, TimeoutError):
            if not self._delivery_fresh():
                self._end_access({"type": "error", "code": "temporarily_unavailable"}, 4503)
            return False
        return self.live

    async def delivery_error(self, reason: str) -> None:
        await self._deny(reason, 4409)

    def offer_committed(self, event: CommittedEvent) -> bool:
        if not self.live or self._writer is None or event.seq != self._cursor + 1:
            return False
        frame = event.frame(self._identity.client_id if self._identity is not None else None)
        if not self._writer.offer(encode_frame(frame, "server"), guarded=True):
            return False
        self._cursor = event.seq
        own = cast(dict[str, object] | None, frame.get("ownReceipt"))
        if own is not None and self._unresolved == (
            own["opId"],
            own["submissionSeq"],
            event.operation,
        ):
            self._unresolved = None
        return True

    def _receive_presence(self, frame: dict[str, object]) -> None:
        now = asyncio.get_running_loop().time()
        if (
            not self._delivery_fresh()
            or now < self._next_presence
            or cast(int, frame["confirmedSeq"]) > self._cursor
        ):
            return
        self._next_presence = now + UPDATE_INTERVAL
        self._publish_presence(frame)

    def _leave_presence(self) -> None:
        if self._presence_revision and not self._presence_left:
            self._presence_left = True
            self._publish_presence(
                {"type": "presence", "confirmedSeq": 0, "anchor": None, "head": None},
                leave=True,
            )

    def _publish_presence(self, frame: dict[str, object], *, leave: bool = False) -> None:
        self._presence_revision += 1
        slot = (self._access.user_id.int ^ self._document_id.int) % len(COLORS)
        self.runtime.presence.offer(
            self._document_id,
            {
                **frame,
                "presenceId": str(self._presence_id),
                "revision": self._presence_revision,
                "displayName": display_name(self._access.display_name),
                "color": COLORS[slot],
                "expiresAt": wall_ms() + (0 if leave else TTL_MS),
            },
            leave=leave,
        )

    def offer_presence(self, frame: dict[str, object], text: str, deadline: float) -> None:
        identity = cast(str, frame["presenceId"])
        if (
            self.live and self._writer is not None and self._delivery_fresh()
            and identity != str(self._presence_id)
        ):
            self._writer.offer_presence(identity, cast(int, frame["revision"]), deadline, text)

    async def _submit(self, frame: dict[str, object]) -> None:
        if not self._can_edit or self._identity is None:
            await self._deny("permission_denied")
            return
        now = asyncio.get_running_loop().time()
        self._tokens = min(60.0, self._tokens + (now - self._last_token) * 30)
        self._last_token = now
        if self._tokens < 1:
            self._over_limit += 1
            if self._over_limit >= 3:
                raise GatewayDenied("rate_limited")
            await self._send(
                {
                    "type": "submission_result",
                    "status": "overloaded",
                    "opId": frame["opId"],
                    "submissionSeq": frame["submissionSeq"],
                }
            )
            return
        self._tokens -= 1
        self._over_limit = 0
        head = frame["opId"], frame["submissionSeq"], frame["op"]
        if self._unresolved is not None and self._unresolved != head:
            raise ProtocolError("Only one submitted edit may be unresolved")
        await self._check_access()
        self._unresolved = head
        result = await self.runtime.submit(self._connection_id, self._identity, frame)
        if result["status"] in {"permission_denied", "client_closed", "document_quarantined"}:
            await self._check_access()
        await self._send(result)
        if result["status"] in {"committed", "duplicate"}:
            if cast(int, result["seq"]) <= self._cursor:
                self._unresolved = None
            self.runtime.fanout.mark(self._document_id)

    async def _tick(self) -> None:
        while not self._closing:
            try:
                async with asyncio.timeout(0.25):
                    await self._access_wake.wait()
            except TimeoutError:
                pass
            now = asyncio.get_running_loop().time()
            try:
                hinted = self._access_wake.is_set()
                self._access_wake.clear()
                if not self._delivery_fresh():
                    self._end_access({"type": "error", "code": "temporarily_unavailable"}, 4503)
                    return
                if hinted or now - self._last_access >= ACCESS_INTERVAL - 0.25:
                    await self._check_access()
                if not self._ready and now >= self._deadline:
                    await self._deny("sync_timeout", 4409)
                    return
                if now >= self._next_ping:
                    if self._nonce is not None:
                        await self._deny("heartbeat_timeout", 4409)
                        return
                    self._nonce = uuid4().hex
                    self._next_ping = now + PONG_LIMIT
                    writer = self._writer
                    if writer is not None:
                        writer.offer(
                            encode_frame({"type": "ping", "nonce": self._nonce}, "server"),
                            guarded=False,
                        )
            except GatewayDenied as exc:
                await self._access_denied(exc)
            except DeliveryStopped:
                return
            except (DatabaseError, GatewayBusy, TimeoutError):
                if not self._delivery_fresh():
                    self._end_access(
                        {"type": "error", "code": "temporarily_unavailable"}, 4503
                    )

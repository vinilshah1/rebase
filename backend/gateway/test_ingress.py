import asyncio
from collections.abc import AsyncIterator
from typing import Protocol, cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.apps import apps
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client

if not apps.is_installed("editing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from core.gateway import build_gateway  # noqa: E402
from editing import test_identity  # noqa: E402
from editing.models import DocumentOperation, EditingClient  # noqa: E402
from editing.test_identity import Scenario  # noqa: E402
from gateway import consumer, transport  # noqa: E402
from gateway.transport import GatewayRuntime  # noqa: E402
from sequencing.ingress import SequencerIngress  # noqa: E402
from sequencing.models import ShardOwnership  # noqa: E402
from sequencing.test_guarded_commit import on_database_thread  # noqa: E402
from sync.protocol import decode_frame, encode_frame  # noqa: E402
from sync.transport import SequencerTransport  # noqa: E402

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
scenario = test_identity.scenario


class Peer(Protocol):
    async def connect(self, timeout: float = 1) -> tuple[bool, object]: ...
    async def send_to(
        self, text_data: str | None = None, bytes_data: bytes | None = None
    ) -> None: ...
    async def receive_from(self, timeout: float = 1) -> str: ...
    async def receive_output(self, timeout: float = 1) -> dict[str, object]: ...
    async def disconnect(self, code: int = 1000, timeout: float = 1) -> None: ...


def session_cookie(user: object) -> str:
    assert isinstance(user, test_identity.User)
    client = Client()
    client.force_login(user)
    return client.cookies[settings.SESSION_COOKIE_NAME].value


def peer(
    runtime: GatewayRuntime,
    scenario: Scenario,
    cookie: str,
    *,
    origin: str | None = None,
    subprotocol: str = "rebase.v2",
) -> Peer:
    return cast(
        Peer,
        WebsocketCommunicator(
            build_gateway(runtime),
            f"/ws/v2/documents/{scenario.document.pk}/",
            subprotocols=[subprotocol],
            headers=[
                (b"origin", (settings.PUBLIC_ORIGIN if origin is None else origin).encode("ascii")),
                (b"cookie", f"{settings.SESSION_COOKIE_NAME}={cookie}".encode("ascii")),
            ],
        ),
    )


async def send(socket: Peer, frame: dict[str, object]) -> None:
    await socket.send_to(text_data=encode_frame(frame, "client"))


async def receive(socket: Peer) -> dict[str, object]:
    return decode_frame(await socket.receive_from(timeout=5), "server")


async def hello(
    socket: Peer, frame: dict[str, object] | None = None, *, ready: bool = True
) -> dict[str, object]:
    assert await socket.connect(timeout=4) == (True, "rebase.v2")
    await send(socket, frame or {"type": "hello", "hasConfirmedState": False})
    session = await receive(socket)
    assert session["type"] == "session"
    while True:
        end = await receive(socket)
        if end["type"] == "sync_end":
            break
        assert end["type"] in {"sync_begin", "snapshot_end", "snapshot_chunk", "committed"}
    if ready:
        await send(
            socket, {"type": "sync_ready", "syncId": end["syncId"], "lastSeq": end["highWater"]}
        )
    return session


@pytest.fixture
async def layer() -> AsyncIterator[SequencerTransport]:
    backend = cast(SequencerTransport, get_channel_layer())
    yield backend
    await backend.close_pools()


def edit_frame(scenario: Scenario) -> dict[str, object]:
    submission = scenario.submission()
    return {
        "type": "submit",
        "opId": str(submission.op_id),
        "submissionSeq": 1,
        "op": submission.operation,
    }


async def test_two_gateway_addresses_forward_and_deliver_one_commit(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    editor_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.editor)
    )
    viewer_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.viewer)
    )
    first = GatewayRuntime(layer)
    second = GatewayRuntime(layer)
    worker = SequencerIngress(scenario.worker, layer)
    running = asyncio.create_task(worker.receive())
    editor = peer(first, scenario, editor_session)
    viewer = peer(second, scenario, viewer_session)
    try:
        assert first.reply_address != second.reply_address
        editing = await hello(editor)
        assert editing["canEdit"] is True and isinstance(editing["resumeSecret"], str)
        view = await hello(viewer)
        assert view["clientId"] is None and view["canEdit"] is False
        assert await asyncio.to_thread(on_database_thread, EditingClient.objects.count) == 0

        submitted = edit_frame(scenario)
        await send(editor, submitted)
        messages = [await receive(editor), await receive(editor)]
        by_type = {frame["type"]: frame for frame in messages}
        outcome = by_type["submission_result"]
        assert outcome["status"] == "committed" and outcome["seq"] == 1
        assert by_type["committed"]["ownReceipt"] == {"opId": submitted["opId"], "submissionSeq": 1}
        following = await receive(viewer)
        assert following == {"type": "committed", "seq": 1, "op": submitted["op"]}

        await send(viewer, edit_frame(scenario))
        assert await receive(viewer) == {"type": "error", "code": "permission_denied"}
        assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 1
    finally:
        await editor.disconnect()
        await viewer.disconnect()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await first.close()
        await second.close()
        assert await worker.drain(3)


@pytest.mark.parametrize("bad", ["origin", "protocol", "cookie"])
async def test_upgrade_rejects_wrong_origin_subprotocol_or_session(
    scenario: Scenario, layer: SequencerTransport, bad: str
) -> None:
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.editor))
    runtime = GatewayRuntime(layer)
    socket = peer(
        runtime,
        scenario,
        cookie if bad != "cookie" else "invalid",
        origin="https://untrusted.example" if bad == "origin" else None,
        subprotocol="rebase.v1" if bad == "protocol" else "rebase.v2",
    )
    try:
        assert not (await socket.connect(timeout=4))[0]
    finally:
        await socket.disconnect()
        await runtime.close()


async def test_submit_requires_sync_ready_and_strict_text(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.editor))
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    try:
        await hello(socket, ready=False)
        await send(socket, edit_frame(scenario))
        assert (await receive(socket))["code"] == "invalid_frame"
    finally:
        await socket.disconnect()
    binary = peer(runtime, scenario, cookie)
    try:
        await hello(binary)
        await binary.send_to(bytes_data=b"binary")
        assert (await receive(binary))["code"] == "invalid_frame"
    finally:
        await binary.disconnect()
        await runtime.close()


async def test_revoked_session_cannot_submit_from_an_open_socket(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.editor))
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    try:
        await hello(socket)
        await asyncio.to_thread(
            on_database_thread, lambda: Session.objects.filter(pk=cookie).delete()
        )
        await send(socket, edit_frame(scenario))
        assert await receive(socket) == {"type": "error", "code": "permission_denied"}
        assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 0
    finally:
        await socket.disconnect()
        await runtime.close()


async def test_reply_must_match_connection_document_and_head(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    runtime = GatewayRuntime(layer)
    head = edit_frame(scenario)
    pending = asyncio.create_task(runtime.submit(uuid4(), scenario.identity, head))
    try:
        envelope = cast(
            dict[str, object],
            await asyncio.wait_for(layer.receive(f"seq.{scenario.worker.hex}"), 3),
        )
        reply = {
            key: envelope[key]
            for key in (
                "requestId",
                "connectionId",
                "documentId",
                "clientId",
                "opId",
                "submissionSeq",
            )
        }
        reply.update(type="rebase.result", version=2, status="committed", seq=1)
        for key in ("connectionId", "documentId", "opId"):
            await layer.send(runtime.reply_address, {**reply, key: str(uuid4()), "seq": 5})
        await layer.send(runtime.reply_address, reply)
        assert (await pending)["seq"] == 1
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await runtime.close()


async def test_stale_epoch_is_rejected_by_worker_even_when_gateway_cached_it(
    scenario: Scenario,
    layer: SequencerTransport,
) -> None:
    runtime = GatewayRuntime(layer)
    worker = SequencerIngress(scenario.worker, layer)
    running = asyncio.create_task(worker.receive())
    try:
        route = await runtime._route(scenario.document.pk)  # pyright: ignore[reportPrivateUsage]
        assert route is not None and route.epoch == scenario.epoch
        await asyncio.to_thread(
            on_database_thread,
            lambda: ShardOwnership.objects.filter(pk=scenario.document.shard_id).update(
                epoch=scenario.epoch + 1
            ),
        )
        result = await runtime.submit(uuid4(), scenario.identity, edit_frame(scenario))
        assert result["status"] == "not_owner"
        assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 0
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        assert await worker.drain(3)
        await runtime.close()


async def test_channel_full_and_lost_reply_never_report_commit(
    scenario: Scenario,
    layer: SequencerTransport,
) -> None:
    runtime = GatewayRuntime(layer)
    recipient = f"seq.{scenario.worker.hex}"
    head = edit_frame(scenario)
    try:
        with patch.object(layer, "capacity", 1):
            await layer.send(recipient, {"type": "runtime.test"})
            assert (await runtime.submit(uuid4(), scenario.identity, head))[
                "status"
            ] == "overloaded"
            assert await asyncio.wait_for(layer.receive(recipient), 2) == {"type": "runtime.test"}
        with patch.object(transport, "REPLY_TIMEOUT", 0.05):
            assert (await runtime.submit(uuid4(), scenario.identity, head))[
                "status"
            ] == "temporarily_unavailable"
        envelope = cast(dict[str, object], await asyncio.wait_for(layer.receive(recipient), 2))
        assert envelope["opId"] == head["opId"]
        assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 0
    finally:
        await runtime.close()


async def test_application_heartbeat_closes_an_unresponsive_peer(
    scenario: Scenario,
    layer: SequencerTransport,
) -> None:
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.editor))
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    try:
        with patch.object(consumer, "HEARTBEAT", 0.1), patch.object(consumer, "PONG_LIMIT", 0.1):
            await hello(socket)
            assert (await receive(socket))["type"] == "ping"
            assert (await receive(socket))["code"] == "heartbeat_timeout"
    finally:
        await socket.disconnect()
        await runtime.close()

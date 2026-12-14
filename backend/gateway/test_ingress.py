import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from threading import Event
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
from django.utils import timezone
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import ConnectionError as ValkeyDisconnected

if not apps.is_installed("editing"):
    pytest.skip("Requires production PostgreSQL and Valkey", allow_module_level=True)

from core.gateway import build_gateway  # noqa: E402
from documents.access import ACCESS_PREFIX  # noqa: E402
from documents.models import Document  # noqa: E402
from documents.test_workspace import browser, request  # noqa: E402
from editing import test_identity  # noqa: E402
from editing.models import DocumentOperation, DocumentSnapshot, EditingClient  # noqa: E402
from editing.test_identity import Scenario  # noqa: E402
from gateway import consumer, transport  # noqa: E402
from gateway.authorization import Access, bootstrap, recheck  # noqa: E402
from gateway.presence import PRESENCE_PREFIX, wall_ms  # noqa: E402
from gateway.transport import GatewayRuntime  # noqa: E402
from gateway.writer import SocketWriter  # noqa: E402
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
    async def receive_nothing(self, timeout: float = 0.1, interval: float = 0.01) -> bool: ...
    async def receive_output(self, timeout: float = 1) -> dict[str, object]: ...
    async def disconnect(self, code: int = 1000, timeout: float = 1) -> None: ...


async def database[T, **P](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    return await asyncio.to_thread(on_database_thread, lambda: function(*args, **kwargs))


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


@pytest.mark.parametrize("reason", ["logout", "expiry"])
async def test_revoked_session_closes_an_open_socket(
    scenario: Scenario, layer: SequencerTransport, reason: str
) -> None:
    client = await database(browser, scenario.editor)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    try:
        await hello(socket)
        if reason == "logout":
            response = await database(request, client, "POST", "auth/logout")
            assert response.status_code == 204
            await send(socket, edit_frame(scenario))
        else:
            await asyncio.to_thread(
                on_database_thread,
                lambda: Session.objects.filter(pk=cookie).update(expire_date=timezone.now()),
            )
        assert await receive(socket) == {"type": "access_changed", "revoked": True}
        assert (await socket.receive_output())["code"] == 4403
        assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 0
    finally:
        await socket.disconnect()
        await runtime.close()


async def wait_for_subscription(channel: str, count: int) -> None:
    async with Redis.from_url(settings.VALKEY_URL) as client:  # pyright: ignore[reportUnknownMemberType]
        async with asyncio.timeout(3):
            while True:
                subscribers = cast(
                    list[tuple[bytes, int]], await client.pubsub_numsub(channel)  # pyright: ignore[reportUnknownMemberType]
                )
                if subscribers[0][1] == count:
                    return
                await asyncio.sleep(0.01)


@pytest.mark.parametrize("change", ["downgrade", "close_identity", "revoke", "revoke_without_hint"])
async def test_access_hint_revalidates_idle_sockets_and_rejoin(
    scenario: Scenario, layer: SequencerTransport, change: str
) -> None:
    document = scenario.document
    cookie = await database(session_cookie, scenario.editor)
    owner = await database(lambda: browser(document.workspace.owner))
    route = f"documents/{document.pk}/permissions/{scenario.editor.pk}"
    resume: dict[str, object] = {
        "type": "hello", "hasConfirmedState": False,
        "clientId": str(scenario.identity.client_id), "resumeSecret": scenario.credential,
    }
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    rejoining = peer(runtime, scenario, cookie)
    revoked = change.startswith("revoke")
    try:
        await hello(socket, resume)
        await wait_for_subscription(f"{ACCESS_PREFIX}{document.pk}", 1)
        access_path = (
            patch("documents.access._publish_access_hint") if change == "revoke_without_hint"
            else patch.object(consumer, "ACCESS_INTERVAL", 60)
        )
        with access_path:
            if change == "downgrade":
                response = await database(request, owner, "PUT", route, {"role": "viewer"})
                assert response.status_code == 200
            elif change == "close_identity":
                assert await asyncio.to_thread(on_database_thread, scenario.close_using_http) == 204
            else:
                response = await database(request, owner, "DELETE", route)
                assert response.status_code == 204

            expected = {"revoked": True} if revoked else {"canEdit": False}
            assert await receive(socket) == {"type": "access_changed", **expected}
            assert (await socket.receive_output())["code"] == (4403 if revoked else 4409)
        if revoked:
            assert await rejoining.connect() == (False, 4403)
        else:
            session = await hello(rejoining, resume)
            assert session["canEdit"] is False and session["clientId"] == resume["clientId"]
            assert await rejoining.receive_nothing()
    finally:
        await socket.disconnect()
        await rejoining.disconnect()
        await runtime.close()


async def test_identity_close_observed_while_baseline_was_loading(
    scenario: Scenario, layer: SequencerTransport,
) -> None:
    cookie = await database(session_cookie, scenario.editor)
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    ready = asyncio.Event()
    release = asyncio.Event()
    observed = asyncio.Event()
    db = runtime.database

    async def hold_baseline[T](function: Callable[..., T], *args: object) -> T:
        result = await db(function, *args)
        if function is bootstrap:
            ready.set()
            await release.wait()
        if function is recheck and isinstance(result, Access):
            if result.document.access_version > scenario.document.access_version:
                observed.set()
        return result

    try:
        with patch.object(runtime, "database", hold_baseline):
            assert await socket.connect() == (True, "rebase.v2")
            await wait_for_subscription(f"{ACCESS_PREFIX}{scenario.document.pk}", 1)
            await send(socket, {
                "type": "hello", "hasConfirmedState": False,
                "clientId": str(scenario.identity.client_id), "resumeSecret": scenario.credential,
            })
            await asyncio.wait_for(ready.wait(), 1)
            assert await database(scenario.close_using_http) == 204
            await asyncio.wait_for(observed.wait(), 1)
            release.set()
            assert await receive(socket) == {"type": "access_changed", "canEdit": False}
            assert (await socket.receive_output())["code"] == 4409
    finally:
        release.set()
        await socket.disconnect()
        await runtime.close()


async def test_delete_during_sync_and_live_with_lost_hint(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    document = scenario.document
    cookie = await database(session_cookie, scenario.viewer)
    owner = await database(lambda: browser(document.workspace.owner))
    runtime = GatewayRuntime(layer)
    viewer = peer(runtime, scenario, cookie)
    syncing = peer(runtime, scenario, cookie)
    rejoining = peer(runtime, scenario, cookie)
    snapshot_entered = asyncio.Event()
    live_entered = asyncio.Event()
    queued = asyncio.Event()
    release = asyncio.Event()
    purged = asyncio.Event()
    held: set[SocketWriter] = set()
    stopped: set[SocketWriter] = set()
    hold_initial_sync = False
    write_raw = consumer.DocumentSocket._write_raw  # pyright: ignore[reportPrivateUsage]
    offer = SocketWriter.offer
    terminate = SocketWriter.terminate
    service = await database(scenario.service)

    async def hold_write(socket: consumer.DocumentSocket, text: str) -> None:
        kind = decode_frame(text, "server")["type"]
        if kind == "committed" or (kind == "snapshot_end" and hold_initial_sync):
            writer = socket._writer  # pyright: ignore[reportPrivateUsage]
            assert writer is not None
            held.add(writer)
            (snapshot_entered if kind == "snapshot_end" else live_entered).set()
            await release.wait()
        await write_raw(socket, text)

    def observe_queue(writer: SocketWriter, text: str, *, guarded: bool) -> bool:
        accepted = offer(writer, text, guarded=guarded)
        frame = decode_frame(text, "server")
        if accepted and frame["type"] == "committed" and frame["seq"] == 2:
            queued.set()
        return accepted

    def observe_purge(writer: SocketWriter, text: str) -> asyncio.Task[None]:
        if writer in held:
            stopped.add(writer)
        if len(stopped) == 2:
            purged.set()
        return terminate(writer, text)

    try:
        with (
            patch.object(consumer.DocumentSocket, "_write_raw", hold_write),
            patch.object(SocketWriter, "offer", observe_queue),
            patch.object(SocketWriter, "terminate", observe_purge),
            patch("documents.access._publish_access_hint"),
        ):
            await hello(viewer)
            hold_initial_sync = True
            assert await syncing.connect() == (True, "rebase.v2")
            await send(syncing, {"type": "hello", "hasConfirmedState": False})
            assert (await receive(syncing))["type"] == "session"
            assert (await receive(syncing))["type"] == "sync_begin"
            await asyncio.wait_for(snapshot_entered.wait(), 1)
            assert (await service.submit(scenario.submission())).status == "committed"
            runtime.fanout.mark(document.pk)
            await asyncio.wait_for(live_entered.wait(), 1)
            second = replace(scenario.submission(2), operation={
                "kind": "delete", "targetIds": [{"bunchId": str(scenario.bunch), "counter": 0}],
            })
            assert (await service.submit(second)).status == "committed"
            runtime.fanout.mark(document.pk)
            await asyncio.wait_for(queued.wait(), 1)
            response = await database(request, owner, "DELETE", f"documents/{document.pk}")
            assert response.status_code == 204
            await asyncio.wait_for(purged.wait(), 1)
            release.set()
            assert (await receive(viewer))["seq"] == 1
            assert await receive(viewer) == {"type": "access_changed", "revoked": True}
            assert (await viewer.receive_output())["code"] == 4403
            assert (await receive(syncing))["type"] == "snapshot_end"
            assert await receive(syncing) == {"type": "access_changed", "revoked": True}
            assert (await syncing.receive_output())["code"] == 4403
            assert await rejoining.connect() == (False, 4403)
    finally:
        release.set()
        await viewer.disconnect()
        await syncing.disconnect()
        await rejoining.disconnect()
        await runtime.close()
        service.close()


async def test_access_fails_closed_with_every_database_worker_occupied(
    scenario: Scenario, layer: SequencerTransport,
) -> None:
    cookie = await database(session_cookie, scenario.viewer)
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    release = Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    active = 0

    def count_worker() -> None:
        nonlocal active
        active += 1
        if active == 8:
            entered.set()

    def occupy_worker() -> None:
        loop.call_soon_threadsafe(count_worker)
        release.wait(4)

    work: list[asyncio.Task[None]] = []
    try:
        await hello(socket)
        with patch.object(consumer, "ACCESS_DEADLINE", 1):
            work = [asyncio.create_task(runtime.database(occupy_worker)) for _ in range(8)]
            await asyncio.wait_for(entered.wait(), 1)
            assert await receive(socket) == {"type": "error", "code": "temporarily_unavailable"}
            assert (await socket.receive_output())["code"] == 4503
            assert active == 8 and all(not task.done() for task in work)
    finally:
        release.set()
        await asyncio.gather(*work, return_exceptions=True)
        await socket.disconnect()
        await runtime.close()


async def test_cross_gateway_presence_refresh_after_subscriber_reconnect_and_leave(
    scenario: Scenario, layer: SequencerTransport,
) -> None:
    editor_cookie = await database(session_cookie, scenario.editor)
    viewer_cookie = await database(session_cookie, scenario.viewer)
    first = GatewayRuntime(layer)
    second = GatewayRuntime(layer)
    editor = peer(first, scenario, editor_cookie)
    viewer = peer(second, scenario, viewer_cookie)
    channel = f"{PRESENCE_PREFIX}{scenario.document.pk}"
    presence: dict[str, object] = {
        "type": "presence", "confirmedSeq": 0, "anchor": None, "head": None,
    }
    interrupt = asyncio.Event()
    interrupted = asyncio.Event()
    get_message = PubSub.get_message

    async def interrupt_once(
        pubsub: PubSub, *, ignore_subscribe_messages: bool, timeout: float,
    ) -> object:
        if interrupt.is_set() and not interrupted.is_set():
            interrupted.set()
            raise ValkeyDisconnected()
        return await get_message(  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
            pubsub, ignore_subscribe_messages=ignore_subscribe_messages, timeout=timeout,
        )

    try:
        with patch.object(PubSub, "get_message", interrupt_once):
            session = await hello(editor)
            await hello(viewer)
            await wait_for_subscription(channel, 2)
            await send(editor, presence)
            first_frame = await receive(viewer)
            assert first_frame["type"] == "presence" and first_frame["revision"] == 1
            assert first_frame["displayName"] == scenario.editor.username
            assert first_frame["color"] in {"lake", "mulberry", "pine", "ochre"}
            assert first_frame["presenceId"] not in {session["connectionId"], session["clientId"]}
            assert set(first_frame) == {
                *presence, "displayName", "color", "presenceId", "revision", "expiresAt",
            }
            assert 0 < cast(int, first_frame["expiresAt"]) - wall_ms() <= 6000
            assert await editor.receive_nothing()

            interrupt.set()
            await asyncio.wait_for(interrupted.wait(), 1)
            await wait_for_subscription(channel, 1)
            await wait_for_subscription(channel, 2)
            await send(editor, presence)
            refreshed = await receive(viewer)
            assert refreshed["presenceId"] == first_frame["presenceId"]
            assert refreshed["revision"] == 2
            await editor.disconnect()
            left = await receive(viewer)
            assert left["presenceId"] == first_frame["presenceId"] and left["revision"] == 3
            assert cast(int, left["expiresAt"]) <= wall_ms()
            assert await asyncio.to_thread(on_database_thread, DocumentOperation.objects.count) == 0
    finally:
        await editor.disconnect()
        await viewer.disconnect()
        await first.close()
        await second.close()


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


async def test_resume_before_first_submit_across_gateways_and_handoff_after_sync_ready(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    editor_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.editor)
    )
    viewer_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.viewer)
    )
    initial = GatewayRuntime(layer)
    resuming = GatewayRuntime(layer)
    worker = SequencerIngress(scenario.worker, layer)
    running = asyncio.create_task(worker.receive())
    first_editor = peer(initial, scenario, editor_session)
    editor = peer(resuming, scenario, editor_session)
    viewer = peer(initial, scenario, viewer_session)
    try:
        issued = await hello(first_editor)
        await first_editor.disconnect()
        assert await asyncio.to_thread(on_database_thread, EditingClient.objects.count) == 0

        assert await viewer.connect(timeout=4) == (True, "rebase.v2")
        await send(viewer, {"type": "hello", "hasConfirmedState": False})
        assert (await receive(viewer))["clientId"] is None
        begin = await receive(viewer)
        assert begin["type"] == "sync_begin" and begin["highWater"] == 0
        assert (await receive(viewer))["type"] == "snapshot_end"
        end = await receive(viewer)
        assert end["type"] == "sync_end"

        resumed = await hello(
            editor,
            {
                "type": "hello",
                "hasConfirmedState": True,
                "lastSeq": 0,
                "clientId": issued["clientId"],
                "resumeSecret": issued["resumeSecret"],
            },
        )
        assert resumed["clientId"] == issued["clientId"] and "resumeSecret" not in resumed
        submission = edit_frame(scenario)

        # With no commit hint, the waiting viewer still catches up after handing off its cursor.
        async def drop_hint(document_id: str, seq: int) -> None:
            return

        with patch.object(worker, "_hint", drop_hint):
            await send(editor, submission)
            assert {frame["type"] for frame in [await receive(editor), await receive(editor)]} == {
                "submission_result",
                "committed",
            }
            assert await viewer.receive_nothing(timeout=0.6)
            await send(viewer, {"type": "sync_ready", "syncId": end["syncId"], "lastSeq": 0})
            assert await receive(viewer) == {"type": "committed", "seq": 1, "op": submission["op"]}
    finally:
        await editor.disconnect()
        await viewer.disconnect()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await initial.close()
        await resuming.close()
        assert await worker.drain(3)


async def test_active_viewer_recovers_lost_final_hint_from_primary_poll(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    editor_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.editor)
    )
    viewer_session = await asyncio.to_thread(
        on_database_thread, lambda: session_cookie(scenario.viewer)
    )
    writer = GatewayRuntime(layer)
    listener = GatewayRuntime(layer)
    worker = SequencerIngress(scenario.worker, layer)
    running = asyncio.create_task(worker.receive())
    editor = peer(writer, scenario, editor_session)
    viewer = peer(listener, scenario, viewer_session)
    try:
        await hello(editor)
        await hello(viewer)
        assert await viewer.receive_nothing(timeout=0.6)

        async def drop_hint(document_id: str, seq: int) -> None:
            return

        with patch.object(worker, "_hint", drop_hint):
            submitted = edit_frame(scenario)
            await send(editor, submitted)
            assert await receive(viewer) == {"type": "committed", "seq": 1, "op": submitted["op"]}
            assert await viewer.receive_nothing(timeout=0.6)
    finally:
        await editor.disconnect()
        await viewer.disconnect()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await writer.close()
        await listener.close()
        assert await worker.drain(3)


async def test_live_delivery_refuses_a_gap_without_advancing_cursor(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.viewer))
    runtime = GatewayRuntime(layer)
    viewer = peer(runtime, scenario, cookie)
    try:
        await hello(viewer)
        await asyncio.to_thread(
            on_database_thread,
            lambda: Document.objects.filter(pk=scenario.document.pk).update(committed_seq=1),
        )
        assert await receive(viewer) == {"type": "error", "code": "history_gap"}
    finally:
        await viewer.disconnect()
        await runtime.close()


async def test_gateway_falls_back_from_invalid_checkpoint_and_sends_its_tail(
    scenario: Scenario, layer: SequencerTransport
) -> None:
    def seed() -> None:
        service = scenario.service()
        try:
            assert asyncio.run(service.submit(scenario.submission())).status == "committed"
            second = replace(
                scenario.submission(2),
                operation={
                    "kind": "delete",
                    "targetIds": [{"bunchId": str(scenario.bunch), "counter": 0}],
                },
            )
            assert asyncio.run(service.submit(second)).status == "committed"
        finally:
            service.close()
        DocumentSnapshot.objects.create(
            document=scenario.document,
            seq=1,
            text_utf16=b"\0\xd8\0\0",
            id_list_state=[
                {"bunchId": str(scenario.bunch), "startCounter": 0, "count": 2, "isDeleted": False},
            ],
        )
        DocumentSnapshot.objects.create(
            document=scenario.document,
            seq=2,
            text_utf16=b"A\0",
            id_list_state=[],
        )

    await asyncio.to_thread(on_database_thread, seed)
    cookie = await asyncio.to_thread(on_database_thread, lambda: session_cookie(scenario.viewer))
    runtime = GatewayRuntime(layer)
    socket = peer(runtime, scenario, cookie)
    try:
        assert await socket.connect(timeout=4) == (True, "rebase.v2")
        await send(socket, {"type": "hello", "hasConfirmedState": False})
        assert (await receive(socket))["type"] == "session"
        begin = await receive(socket)
        assert begin["type"] == "sync_begin" and (begin["baseSeq"], begin["highWater"]) == (1, 2)
        assert (await receive(socket))["type"] == "snapshot_chunk"
        assert (await receive(socket))["type"] == "snapshot_chunk"
        assert (await receive(socket))["type"] == "snapshot_end"
        tail = await receive(socket)
        assert tail["type"] == "committed" and tail["seq"] == 2
        assert (await receive(socket))["type"] == "sync_end"
    finally:
        await socket.disconnect()
        await runtime.close()

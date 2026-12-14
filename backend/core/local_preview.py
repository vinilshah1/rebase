"""Serve the built frontend, production API and gateway together on loopback for review."""

import asyncio
from mimetypes import guess_type
from pathlib import Path
from typing import cast

from asgiref.typing import ASGI3Application, ASGIReceiveCallable, ASGISendCallable, Scope

from .gateway import application as gateway

BUNDLE = Path(__file__).resolve().parents[2] / "frontend" / "dist"
LOOPBACK = {"127.0.0.1", "::1"}


async def serve(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
    if scope["type"] == "lifespan":
        await gateway(scope, receive, send)
        return
    if scope["type"] not in {"http", "websocket"}:
        return
    client = scope.get("client")
    if client is None or client[0] not in LOOPBACK:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403, "reason": None})
        else:
            await respond(send, 403, b"Loopback access only.", "text/plain")
        return
    if scope["type"] == "websocket" or scope["path"].startswith("/api/"):
        await gateway(scope, receive, send)
        return
    if scope["method"] not in {"GET", "HEAD"}:
        await respond(send, 405, b"Method not allowed.", "text/plain")
        return

    path = (BUNDLE / scope["path"].lstrip("/")).resolve()
    if not path.is_relative_to(BUNDLE) or not path.is_file():
        if scope["path"].startswith("/assets/"):
            await respond(send, 404, b"Asset unavailable.", "text/plain")
            return
        path = BUNDLE / "index.html"
    try:
        content = await asyncio.to_thread(path.read_bytes)
    except OSError:
        await respond(send, 503, b"Build the frontend with npm run build first.", "text/plain")
        return
    await respond(
        send, 200, content, guess_type(path)[0] or "application/octet-stream",
        head=scope["method"] == "HEAD",
    )


async def respond(
    send: ASGISendCallable, status: int, content: bytes, mime_type: str, *, head: bool = False,
) -> None:
    await send({
        "type": "http.response.start", "status": status, "trailers": False,
        "headers": [
            (b"content-type", mime_type.encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
        ],
    })
    await send({"type": "http.response.body", "body": b"" if head else content, "more_body": False})


application = cast(ASGI3Application, serve)

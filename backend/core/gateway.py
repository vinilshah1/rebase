"""Production ASGI entry point for authenticated v2 WebSockets."""

import os
from collections.abc import Callable
from typing import cast

from asgiref.typing import ASGI3Application, ASGIReceiveCallable, ASGISendCallable, Scope
from channels.layers import get_channel_layer
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from django.conf import settings
from django.core.asgi import get_asgi_application
from django.urls import URLPattern, path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.production")
django_asgi_application = get_asgi_application()

from gateway.consumer import DocumentSocket  # noqa: E402
from gateway.transport import GatewayRuntime  # noqa: E402
from sync.transport import SequencerTransport  # noqa: E402

asgi_path = cast(Callable[[str, object], URLPattern], path)
websocket_router = cast(Callable[[list[URLPattern]], URLRouter], URLRouter)


def build_gateway(runtime: GatewayRuntime) -> ASGI3Application:
    router = ProtocolTypeRouter(
        {
            "http": django_asgi_application,
            "websocket": OriginValidator(
                websocket_router(
                    [
                        asgi_path(
                            "ws/v2/documents/<uuid:document_id>/",
                            DocumentSocket.as_asgi(runtime=runtime),
                        )
                    ]
                ),
                [settings.PUBLIC_ORIGIN],
            ),
        }
    )

    async def serve(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        if scope["type"] != "lifespan":
            await router(scope, receive, send)
            return
        while True:
            event = await receive()
            if event["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif event["type"] == "lifespan.shutdown":
                await runtime.close()
                await runtime.layer.close_pools()
                await send({"type": "lifespan.shutdown.complete"})
                return

    return serve


application = build_gateway(GatewayRuntime(cast(SequencerTransport, get_channel_layer())))

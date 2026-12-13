"""Production WebSocket ASGI entry point."""

import os

from channels.generic.websocket import AsyncWebsocketConsumer
from channels.routing import ProtocolTypeRouter
from channels.security.websocket import OriginValidator
from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.production")
django_asgi_application = get_asgi_application()


class ClosedGateway(AsyncWebsocketConsumer):
    """Reject upgrades until authenticated production routes are available."""

    async def connect(self) -> None:
        await self.close()


application = ProtocolTypeRouter(
    {
        "http": django_asgi_application,
        "websocket": OriginValidator(ClosedGateway.as_asgi(), [settings.PUBLIC_ORIGIN]),
    }
)

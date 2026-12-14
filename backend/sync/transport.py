"""Internal process-addressed Channels messages."""

from typing import Protocol, cast

from .protocol import ProtocolError, encode_frame


class SequencerTransport(Protocol):
    async def send(self, channel: str, message: dict[str, object]) -> None: ...
    async def receive(self, channel: str) -> object: ...
    async def close_pools(self) -> None: ...


def internal_message(value: object, kind: str) -> tuple[dict[str, object], int]:
    if not isinstance(value, dict):
        raise ProtocolError("Unexpected transport envelope")
    message = cast(dict[str, object], value)
    if message.get("type") != kind:
        raise ProtocolError("Unexpected transport envelope")
    encoded = encode_frame(message, "internal")
    return message, len(encoded)

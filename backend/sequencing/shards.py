from hashlib import sha256
from uuid import UUID

SHARD_COUNT = 64


def shard_for(document_id: UUID) -> int:
    return int.from_bytes(sha256(document_id.bytes).digest()[:8], "big") % SHARD_COUNT

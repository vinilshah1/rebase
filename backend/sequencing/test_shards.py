import json
from pathlib import Path
from uuid import UUID

from sequencing.shards import SHARD_COUNT, shard_for


def test_every_shard_matches_shared_uuid_byte_order_vectors() -> None:
    path = Path(__file__).resolve().parents[2] / "shared" / "fixtures" / "shard_vectors.json"
    vectors = json.loads(path.read_text())["vectors"]
    assert {vector["shardId"] for vector in vectors} == set(range(SHARD_COUNT))
    for vector in vectors:
        assert shard_for(UUID(vector["documentId"])) == vector["shardId"]

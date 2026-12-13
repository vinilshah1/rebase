import json
from pathlib import Path
from typing import cast

import pytest

from .id_list import ElementId, IdList
from .protocol import (
    BOUNDS,
    DIRECTIONS,
    ProtocolError,
    WireId,
    decode_frame,
    decode_operation,
    decode_saved_runs,
    decode_snapshot,
    decode_text,
    encode_frame,
    encode_text,
    normalize_editor_text,
    operation_from_storage,
    operation_storage,
    utf16_units,
)

FIXTURE = json.loads(
    (Path(__file__).resolve().parents[2] / "shared/fixtures/protocol_v2_vectors.json").read_text()
)


@pytest.mark.parametrize("case", FIXTURE["frames"], ids=lambda case: case["name"])
def test_wire_vectors(case: dict[str, object]) -> None:
    raw = cast(str, case["raw"]) if "raw" in case else json.dumps(case["value"])
    direction = cast(DIRECTIONS, case["direction"])
    if case["valid"]:
        frame = decode_frame(raw, direction)
        assert frame == case["value"]
        assert decode_frame(encode_frame(frame, direction), direction) == frame
    else:
        with pytest.raises(ProtocolError):
            decode_frame(raw, direction)


@pytest.mark.parametrize("case", FIXTURE["snapshots"], ids=lambda case: case["name"])
def test_snapshot_vectors(case: dict[str, object]) -> None:
    args = case["textB64"], case["runs"], case.get("formatVersion", 1)
    if case["valid"]:
        text, runs = decode_snapshot(*args)
        assert runs == case["runs"]
        assert encode_text("".join(utf16_units(text))) == case["textB64"]
    else:
        with pytest.raises(ProtocolError):
            decode_snapshot(*args)


def identity(wire_id: WireId) -> ElementId:
    return ElementId(wire_id["bunchId"], wire_id["counter"])


@pytest.mark.parametrize("trace", FIXTURE["traces"], ids=lambda trace: str(trace["seed"]))
def test_seeded_replay(trace: dict[str, object]) -> None:
    ids = IdList()
    text: list[str] = []
    for value in cast(list[object], trace["operations"]):
        kind, metadata, content = operation_storage(value)
        operation = operation_from_storage(kind, metadata, content)
        assert operation == value
        if operation["kind"] == "insert":
            before = operation["beforeId"]
            anchor = identity(before) if before else None
            index = ids.visible_index_after(anchor)
            assert content is not None
            text[index:index] = utf16_units(content)
            ids.insert_after(anchor, identity(operation["newId"]), operation["count"])
        else:
            for target in operation["targetIds"]:
                element = identity(target)
                if ids.has(element):
                    del text[ids.index_of(element)]
                ids.delete(element)
        assert len(text) == len(ids)
    assert [ord(unit) for unit in text] == trace["visible"]
    assert [
        {"counter": counter, "isDeleted": deleted} for _, counter, deleted in ids.expand()
    ] == trace["known"]
    assert IdList.load(decode_saved_runs(ids.save())).expand() == ids.expand()


def test_byte_and_operation_bounds() -> None:
    ping = '{"type":"ping","nonce":"ready"}'
    largest = ping.ljust(BOUNDS["frameBytes"])
    assert decode_frame(largest.encode(), "client")["nonce"] == "ready"
    with pytest.raises(ProtocolError, match="byte limit"):
        decode_frame(largest + " ", "client")

    value = FIXTURE["frames"][0]["value"]["op"]
    max_insert = value | {
        "count": BOUNDS["operationUnits"],
        "contentB64": encode_text("x" * BOUNDS["operationUnits"]),
    }
    assert decode_operation(max_insert)["kind"] == "insert"
    with pytest.raises(ProtocolError):
        decode_operation(max_insert | {"count": BOUNDS["operationUnits"] + 1})
    targets = [
        {"bunchId": value["newId"]["bunchId"], "counter": counter}
        for counter in range(BOUNDS["operationUnits"] + 1)
    ]
    assert decode_operation({"kind": "delete", "targetIds": targets[:-1]})["kind"] == "delete"
    with pytest.raises(ProtocolError):
        decode_operation({"kind": "delete", "targetIds": targets})


def test_lf_and_utf16_code_unit_order() -> None:
    normalized = normalize_editor_text("x\r\ny\rz😀\ud800\x00\n")
    assert normalized == "x\ny\nz😀\ud800\x00\n"
    raw = decode_text(encode_text(normalized), 11)
    assert [ord(unit) for unit in utf16_units(raw)][5:] == [0xD83D, 0xDE00, 0xD800, 0, 10]
    # These bytes contain 0x0d 0x00 across two units, which is legal.
    assert utf16_units(decode_text(encode_text("\u0dff\u0100"), 2)) == ["\u0dff", "\u0100"]

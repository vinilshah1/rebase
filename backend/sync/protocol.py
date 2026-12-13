"""Version 2 production wire and snapshot codecs. The PoC protocol is independent."""

import base64
import binascii
import json
import re
import struct
from collections.abc import Mapping
from itertools import pairwise
from pathlib import Path
from typing import Literal, TypedDict, cast

from .id_list import SavedRun

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "shared" / "protocol_v2.json").read_text()
)
BOUNDS: Mapping[str, int] = CONTRACT["bounds"]
PROTOCOL_VERSION: int = CONTRACT["version"]
SNAPSHOT_FORMAT: int = CONTRACT["snapshotFormat"]
RECORDS: Mapping[str, dict[str, str]] = CONTRACT["records"]
FRAMES: Mapping[str, Mapping[str, str | dict[str, str]]] = {
    "client": CONTRACT["clientFrames"],
    "server": CONTRACT["serverFrames"],
    "internal": CONTRACT["internalFrames"],
}
DIRECTIONS = Literal["client", "server", "internal"]
STATUSES = frozenset(cast(list[str], CONTRACT["statuses"]))
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PATTERNS = {
    "uuid": UUID,
    "credential": re.compile(r"[!-~]{1,1024}"),
    "nonce": re.compile(r"[A-Za-z0-9_-]{1,128}"),
    "code": re.compile(r"[a-z][a-z0-9_]{0,63}"),
    "color": re.compile(r"(?:#[0-9a-fA-F]{6}|[a-z][a-z0-9_-]{0,31})"),
    "sha256": re.compile(r"[0-9a-f]{64}"),
    "replyChannel": re.compile(r"gw\.[0-9a-f]{32}"),
}
ENUMS = {
    "insertKind": {"insert"},
    "deleteKind": {"delete"},
    "syncMode": {"full", "delta"},
    "status": STATUSES,
}
INTEGERS = {
    "natural": (0, BOUNDS["safeInteger"]),
    "positive": (1, BOUNDS["safeInteger"]),
    "operationCount": (1, BOUNDS["operationUnits"]),
    "documentCount": (0, BOUNDS["documentUnits"]),
    "snapshotFormat": (SNAPSHOT_FORMAT, SNAPSHOT_FORMAT),
    "protocolVersion": (PROTOCOL_VERSION, PROTOCOL_VERSION),
}
BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")


class ProtocolError(ValueError):
    """Malformed input at a production protocol boundary."""


class WireId(TypedDict):
    bunchId: str
    counter: int


class Insert(TypedDict):
    kind: Literal["insert"]
    beforeId: WireId | None
    newId: WireId
    count: int
    contentB64: str


class Delete(TypedDict):
    kind: Literal["delete"]
    targetIds: list[WireId]


Operation = Insert | Delete
type StorageBytes = bytes | memoryview[int]


def normalize_editor_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def encode_text(text: str) -> str:
    return base64.b64encode(text.encode("utf-16-le", errors="surrogatepass")).decode("ascii")


def utf16_units(data: StorageBytes) -> list[str]:
    if len(data) % 2:
        raise ProtocolError("UTF-16LE requires an even byte count")
    return [chr(unit) for (unit,) in struct.iter_unpack("<H", data)]


def decode_text(value: object, max_units: int) -> bytes:
    if (
        not isinstance(value, str)
        or len(value) > 4 * ((max_units * 2 + 2) // 3)
        or len(value) % 4
        or not BASE64.fullmatch(value)
    ):
        raise ProtocolError("Invalid base64 text")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ProtocolError("Invalid base64 text") from None
    if base64.b64encode(data).decode("ascii") != value:
        raise ProtocolError("Noncanonical base64 text")
    _check_text_bytes(data, max_units)
    return data


def _check_text_bytes(data: StorageBytes, max_units: int) -> None:
    if len(data) % 2 or len(data) > max_units * 2:
        raise ProtocolError("Invalid UTF-16LE text")
    # CR bytes are only special at a UTF-16LE code-unit boundary.
    if any(data[i] == 13 and data[i + 1] == 0 for i in range(0, len(data), 2)):
        raise ProtocolError("Text must use LF line endings")


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ProtocolError("Expected an object")
    return cast(dict[str, object], value)


def _array(value: object, limit: int) -> list[object]:
    if not isinstance(value, list):
        raise ProtocolError("Expected an array")
    values = cast(list[object], value)
    if len(values) > limit:
        raise ProtocolError("Oversized array")
    return values


def _range_end(start: int, count: int) -> int:
    if count and count - 1 > BOUNDS["safeInteger"] - start:
        raise ProtocolError("Element range exceeds safe integers")
    return start + count - 1


def decode_saved_runs(value: object) -> list[SavedRun]:
    values = _array(value, BOUNDS["knownIds"])
    intervals: list[tuple[str, int, int]] = []
    known = visible = 0
    for item in values:
        _record(item, RECORDS["savedRun"])
        run = cast(SavedRun, item)
        count = run["count"]
        start = run["startCounter"]
        end = _range_end(start, count)
        known += count
        if not run["isDeleted"]:
            visible += count
        if known > BOUNDS["knownIds"] or visible > BOUNDS["documentUnits"]:
            raise ProtocolError("Saved runs exceed document limits")
        if count:
            intervals.append((run["bunchId"], start, end))
    intervals.sort()
    for left, right in pairwise(intervals):
        if left[0] == right[0] and right[1] <= left[2]:
            raise ProtocolError("Duplicate saved element IDs")
    return cast(list[SavedRun], values)


def decode_snapshot(
    text_b64: object, runs: object, format_version: object
) -> tuple[bytes, list[SavedRun]]:
    text = decode_text(text_b64, BOUNDS["documentUnits"])
    return text, snapshot_from_storage(text, runs, format_version)


def snapshot_from_storage(
    text: StorageBytes, runs: object, format_version: object
) -> list[SavedRun]:
    _value("snapshotFormat", format_version)
    _check_text_bytes(text, BOUNDS["documentUnits"])
    saved = decode_saved_runs(runs)
    if len(text) // 2 != sum(run["count"] for run in saved if not run["isDeleted"]):
        raise ProtocolError("Snapshot text and visible runs disagree")
    return saved


def decode_operation(value: object) -> Operation:
    obj = _object(value)
    kind = obj.get("kind")
    if kind == "insert":
        _record(obj, RECORDS["insert"])
        insert = cast(Insert, obj)
        _range_end(insert["newId"]["counter"], insert["count"])
        if len(decode_text(insert["contentB64"], BOUNDS["operationUnits"])) != 2 * insert["count"]:
            raise ProtocolError("Insert text and count disagree")
        return insert
    if kind == "delete":
        _record(obj, RECORDS["delete"])
        return cast(Delete, obj)
    raise ProtocolError("Unknown operation kind")


def operation_storage(value: object) -> tuple[str, dict[str, object], bytes | None]:
    """Normalize a wire operation into the JSON metadata and raw bytes stored in PostgreSQL."""
    operation = decode_operation(value)
    if operation["kind"] == "insert":
        return (
            "insert",
            {
                "beforeId": operation["beforeId"],
                "newId": operation["newId"],
                "count": operation["count"],
            },
            decode_text(operation["contentB64"], BOUNDS["operationUnits"]),
        )
    return "delete", {"targetIds": operation["targetIds"]}, None


def operation_from_storage(kind: str, payload: object, content: StorageBytes | None) -> Operation:
    metadata = _object(payload)
    if kind == "insert" and content is not None and set(metadata) == {"beforeId", "newId", "count"}:
        _check_text_bytes(content, BOUNDS["operationUnits"])
        return decode_operation(
            {"kind": kind, **metadata, "contentB64": base64.b64encode(content).decode("ascii")}
        )
    if kind == "delete" and content is None and set(metadata) == {"targetIds"}:
        return decode_operation({"kind": kind, **metadata})
    raise ProtocolError("Invalid stored operation")


def _record(value: object, schema: Mapping[str, str]) -> dict[str, object]:
    obj = _object(value)
    required = {key for key in schema if not key.endswith("?")}
    allowed = {key.removesuffix("?") for key in schema}
    if not required <= obj.keys() <= allowed:
        raise ProtocolError("Invalid object fields")
    for field, val in obj.items():
        _value(schema.get(field, schema.get(field + "?", "")), val)
    return obj


def _value(rule: str, value: object) -> None:
    if rule.endswith("|null"):
        if value is not None:
            _value(rule.removesuffix("|null"), value)
        return
    if rule in INTEGERS:
        low, high = INTEGERS[rule]
        if type(value) is int and low <= value <= high:
            return
    elif rule == "boolean":
        if type(value) is bool:
            return
    elif rule == "true":
        if value is True:
            return
    elif rule in PATTERNS:
        if isinstance(value, str) and PATTERNS[rule].fullmatch(value):
            return
    elif rule in ENUMS:
        if isinstance(value, str) and value in ENUMS[rule]:
            return
    elif rule == "displayName":
        if (
            isinstance(value, str)
            and 1 <= len(value) <= 200
            and not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)
        ):
            return
    elif rule == "operation":
        decode_operation(value)
        return
    elif rule == "savedRuns":
        decode_saved_runs(value)
        return
    elif rule in ("operationText", "snapshotText"):
        limit = "operationUnits" if rule == "operationText" else "documentUnits"
        decode_text(value, BOUNDS[limit])
        return
    elif rule == "targets":
        targets = _array(value, BOUNDS["operationUnits"])
        if targets:
            keys: set[tuple[str, int]] = set()
            for item in targets:
                _record(item, RECORDS["element"])
                target = cast(WireId, item)
                key = (target["bunchId"], target["counter"])
                if key in keys:
                    raise ProtocolError("Duplicate deletion targets")
                keys.add(key)
            return
    elif rule in RECORDS:
        _record(value, RECORDS[rule])
        return
    raise ProtocolError("Invalid protocol field")


def _check_frame(datum: object, direction: DIRECTIONS) -> dict[str, object]:
    obj = _object(datum)
    kind = obj.get("type")
    if not isinstance(kind, str) or kind not in FRAMES[direction]:
        raise ProtocolError("Unknown frame type")
    schema = FRAMES[direction][kind]
    _record(
        {key: val for key, val in obj.items() if key != "type"},
        RECORDS[schema] if isinstance(schema, str) else schema,
    )

    if (
        (
            kind == "hello"
            and (
                ("clientId" in obj) != ("resumeSecret" in obj)
                or ("head" in obj and "clientId" not in obj)
                or (obj["hasConfirmedState"] is True and "lastSeq" not in obj)
            )
        )
        or (
            kind == "session"
            and obj["clientId"] is None
            and (obj["canEdit"] is True or "resumeSecret" in obj)
        )
        or (kind == "sync_begin" and cast(int, obj["baseSeq"]) > cast(int, obj["highWater"]))
        or (kind == "snapshot_chunk" and not ({"textB64", "idListRuns"} & obj.keys()))
        or (kind == "snapshot_end" and cast(int, obj["runCount"]) > BOUNDS["knownIds"])
        or (kind == "access_changed" and ("canEdit" in obj) == ("revoked" in obj))
    ):
        raise ProtocolError("Inconsistent frame fields")

    if kind == "sync_begin":
        receipt = cast(dict[str, int] | None, obj["headReceipt"])
        next_seq = cast(int | None, obj["nextExpectedSubmissionSeq"])
        if (obj["canEdit"] is True and next_seq is None) or (
            receipt is not None
            and (
                receipt["seq"] > cast(int, obj["highWater"])
                or next_seq is None
                or receipt["submissionSeq"] >= next_seq
            )
        ):
            raise ProtocolError("Inconsistent baseline receipt")
    if kind in ("submission_result", "rebase.result"):
        status = obj["status"]
        if (status in ("committed", "duplicate")) != ("seq" in obj) or (
            status == "submission_gap"
        ) != ("expectedSubmissionSeq" in obj):
            raise ProtocolError("Inconsistent result fields")
    return obj


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ProtocolError("Duplicate JSON object key")
    return obj


def _bad_number(value: str) -> object:
    raise ProtocolError("Expected a JSON integer")


def _json_integer(value: str) -> int:
    if value == "-0" or len(value) > 17:
        raise ProtocolError("Invalid JSON integer")
    return int(value)


def _check_depth(value: object, depth: int = 0) -> None:
    if depth > BOUNDS["jsonDepth"]:
        raise ProtocolError("Excessive JSON nesting")
    if isinstance(value, dict):
        for item in cast(dict[str, object], value).values():
            _check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in cast(list[object], value):
            _check_depth(item, depth + 1)


def decode_frame(raw: str | bytes, direction: DIRECTIONS) -> dict[str, object]:
    if len(raw) > BOUNDS["frameBytes"]:
        raise ProtocolError("Frame exceeds byte limit")
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if len(text.encode("utf-8")) > BOUNDS["frameBytes"]:
            raise ProtocolError("Frame exceeds byte limit")
        data = json.loads(
            text,
            object_pairs_hook=_json_pairs,
            parse_int=_json_integer,
            parse_float=_bad_number,
            parse_constant=_bad_number,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ProtocolError("Invalid JSON frame") from None
    _check_depth(data)
    return _check_frame(data, direction)


def encode_frame(value: object, direction: DIRECTIONS) -> str:
    _check_frame(value, direction)
    raw = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    if len(raw) > BOUNDS["frameBytes"]:
        raise ProtocolError("Frame exceeds byte limit")
    return raw

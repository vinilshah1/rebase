from collections import OrderedDict
from hashlib import sha256
from threading import Lock
from time import monotonic

CAPACITY = 5
REFILL_SECONDS = 12
MAX_KEYS = 8192
_buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
_lock = Lock()


def allow_attempt(scope: str, ip: str, *identifiers: str) -> bool:
    keys = [f"{scope}:ip:{ip}"]
    for identifier in identifiers:
        if identifier:
            digest = sha256(identifier.encode("utf-8")).hexdigest()
            keys.append(f"{scope}:account:{digest}")
    with _lock:
        now = monotonic()
        while _buckets and now - next(iter(_buckets.values()))[1] >= CAPACITY * REFILL_SECONDS:
            _buckets.popitem(last=False)
        for key in dict.fromkeys(keys):
            if key not in _buckets and len(_buckets) == MAX_KEYS:
                return False
            tokens, last = _buckets.pop(key, (float(CAPACITY), now))
            tokens = min(CAPACITY, tokens + (now - last) / REFILL_SECONDS)
            if tokens < 1:
                _buckets[key] = tokens, now
                return False
            _buckets[key] = tokens - 1, now
        return True

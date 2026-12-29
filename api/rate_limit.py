"""In-memory sliding-window rate limiter (per process)."""
import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_buckets = defaultdict(deque)


def check_rate_limit(key: str, limit_per_minute: int) -> bool:
    """Return True if the request is allowed under the limit."""
    if not limit_per_minute or limit_per_minute <= 0:
        return True
    now = time.monotonic()
    with _lock:
        bucket = _buckets[key]
        cutoff = now - 60.0
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit_per_minute:
            return False
        bucket.append(now)
        return True

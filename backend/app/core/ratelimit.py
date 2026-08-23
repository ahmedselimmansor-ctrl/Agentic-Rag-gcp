"""Token-bucket rate limiting and concurrency caps.

**Scope, stated plainly:** this limiter is in-process. With N Cloud Run instances
the effective limit is N x the configured rate. It is a guard against a single
runaway client, not a billing control.

The hard spend ceiling is the per-user daily token quota in
`app.services.quota`, which is enforced in Postgres and therefore shared across
instances. Swap `InMemoryRateLimiter` for a Redis-backed implementation of the
same interface when you need exact distributed limits.
"""

import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class _Bucket:
    tokens: float
    updated_at: float


@dataclass
class InMemoryRateLimiter:
    """Classic token bucket: `capacity` requests, refilled over `window_seconds`."""

    capacity: int
    window_seconds: float
    _buckets: dict[str, _Bucket] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Buckets are evicted lazily; without this a key-per-user map grows forever.
    _last_sweep: float = 0.0

    def _refill_rate(self) -> float:
        return self.capacity / self.window_seconds

    def allow(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            self._maybe_sweep(now)
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=float(self.capacity), updated_at=now)
                self._buckets[key] = bucket

            elapsed = now - bucket.updated_at
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self._refill_rate())
            bucket.updated_at = now

            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return True, 0.0
            deficit = cost - bucket.tokens
            return False, deficit / self._refill_rate()

    def _maybe_sweep(self, now: float) -> None:
        if now - self._last_sweep < self.window_seconds:
            return
        self._last_sweep = now
        stale = now - (self.window_seconds * 2)
        for key in [k for k, b in self._buckets.items() if b.updated_at < stale]:
            del self._buckets[key]

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class ConcurrencyLimiter:
    """Caps simultaneous in-flight operations per key (used for chat streams)."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._active: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    def acquire(self, key: str) -> bool:
        with self._lock:
            if self._active[key] >= self.limit:
                return False
            self._active[key] += 1
            return True

    def release(self, key: str) -> None:
        with self._lock:
            if self._active[key] <= 1:
                self._active.pop(key, None)
            else:
                self._active[key] -= 1

    def active(self, key: str) -> int:
        with self._lock:
            return self._active[key]

    def reset(self) -> None:
        with self._lock:
            self._active.clear()

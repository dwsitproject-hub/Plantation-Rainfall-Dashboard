"""Per-address throttle on failed sign-ins, shared by every backend node through Redis.

On top of the per-account lockout (kept in PostgreSQL), an address gets at most
FAILED_LOGINS_PER_IP failed sign-ins per FAILED_LOGIN_WINDOW_SECONDS.

With REDIS_URL set, the count lives in Redis, so two (or more) backend nodes behind
the load balancer count the same attempts. Redis is treated as a cache only: when it
is unreachable, empty or restarted, sign-in keeps working and the node falls back to
counting in its own memory (the behaviour without Redis), and Redis is tried again
after REDIS_RETRY_SECONDS.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import defaultdict, deque

from backend import config

FAILED_LOGIN_WINDOW_SECONDS = 600
FAILED_LOGINS_PER_IP = 20
# After a Redis failure, use memory for this long before trying Redis again.
REDIS_RETRY_SECONDS = 30
REDIS_TIMEOUT_SECONDS = 0.5


class MemoryCounter:
    """Sliding window per address, in this process only."""

    def __init__(self) -> None:
        self._attempts: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, address: str, now: float) -> deque:
        attempts = self._attempts[address]
        while attempts and now - attempts[0] > FAILED_LOGIN_WINDOW_SECONDS:
            attempts.popleft()
        return attempts

    def count(self, address: str) -> int:
        with self._lock:
            return len(self._trim(address, time.monotonic()))

    def add(self, address: str) -> None:
        with self._lock:
            self._trim(address, time.monotonic()).append(time.monotonic())

    def clear(self, address: str) -> None:
        with self._lock:
            self._attempts.pop(address, None)


class RedisCounter:
    """Window that starts at an address's first failure, in Redis (one key per address)."""

    def __init__(self, client, prefix: str) -> None:
        self.client = client
        self.prefix = prefix

    def _key(self, address: str) -> str:
        return f"{self.prefix}login-failures:{address}"

    def count(self, address: str) -> int:
        return int(self.client.get(self._key(address)) or 0)

    def add(self, address: str) -> None:
        key = self._key(address)
        pipeline = self.client.pipeline()
        # Create the key with its expiry on the first failure (INCR keeps the expiry);
        # SET NX EX works on every Redis version ApsaraDB offers (EXPIRE NX needs 7.0).
        pipeline.set(key, 0, nx=True, ex=FAILED_LOGIN_WINDOW_SECONDS)
        pipeline.incr(key)
        pipeline.execute()

    def clear(self, address: str) -> None:
        self.client.delete(self._key(address))


def redis_client(url: str):
    """A Redis client with short timeouts (it is asked during sign-in requests)."""
    import redis  # only needed when REDIS_URL is set

    return redis.Redis.from_url(url, socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
                                socket_timeout=REDIS_TIMEOUT_SECONDS, health_check_interval=30,
                                decode_responses=True)


class LoginThrottle:
    def __init__(self, shared: RedisCounter | None = None) -> None:
        self.memory = MemoryCounter()
        self.shared = shared
        self._shared_down_until = 0.0
        self._lock = threading.Lock()

    def _call(self, operation: str, address: str):
        """Run an operation on Redis when it is usable, else on memory."""
        if self.shared is not None and time.monotonic() >= self._shared_down_until:
            try:
                return getattr(self.shared, operation)(address)
            except Exception as exc:  # any Redis problem: fall back, never fail the sign-in
                with self._lock:
                    if time.monotonic() >= self._shared_down_until:
                        print(f"Redis unavailable for the sign-in throttle ({type(exc).__name__}: {exc}); "
                              f"counting on this node for {REDIS_RETRY_SECONDS} s", file=sys.stderr, flush=True)
                    self._shared_down_until = time.monotonic() + REDIS_RETRY_SECONDS
        return getattr(self.memory, operation)(address)

    def blocked(self, address: str) -> bool:
        return self._call("count", address) >= FAILED_LOGINS_PER_IP

    def failed(self, address: str) -> None:
        self._call("add", address)

    def succeeded(self, address: str) -> None:
        self.memory.clear(address)
        self._call("clear", address)

    def redis_status(self) -> str:
        """'off', 'ok' or 'down' (for the readiness report; Redis never makes a node unready)."""
        if self.shared is None:
            return "off"
        try:
            self.shared.client.ping()
            return "ok"
        except Exception:
            return "down"


def from_config() -> LoginThrottle:
    if not config.REDIS_URL:
        return LoginThrottle()
    return LoginThrottle(RedisCounter(redis_client(config.REDIS_URL), config.REDIS_KEY_PREFIX))

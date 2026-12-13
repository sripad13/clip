"""Single-owner authentication. There is no registration endpoint.

The owner's password comes from the environment. A successful login sets an
HttpOnly, SameSite=Strict cookie holding an expiry signed with HMAC-SHA256.
Failed logins are rate limited per client address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from collections import defaultdict, deque

COOKIE_NAME = "cs_auth"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def password_ok(given: str, expected: str) -> bool:
    a = hashlib.sha256(given.encode("utf-8", "replace")).digest()
    b = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


def issue_token(secret: str, ttl_seconds: int, now: float | None = None) -> str:
    payload = _b64(json.dumps({"exp": int((now or time.time()) + ttl_seconds), "v": 1}).encode())
    sig = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify_token(secret: str, token: str | None, now: float | None = None) -> bool:
    if not token or token.count(".") != 1:
        return False
    payload, sig = token.split(".")
    expected = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        data = json.loads(_unb64(payload))
        return float(data["exp"]) > (now or time.time())
    except (ValueError, KeyError, TypeError):
        return False


class LoginLimiter:
    """At most ``limit`` failed attempts per ``window`` seconds per client."""

    def __init__(self, limit: int = 5, window: float = 300.0):
        self.limit = limit
        self.window = window
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float) -> deque[float]:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def blocked(self, key: str, now: float | None = None) -> bool:
        with self._lock:
            return len(self._trim(key, now or time.time())) >= self.limit

    def fail(self, key: str, now: float | None = None) -> None:
        with self._lock:
            now = now or time.time()
            self._trim(key, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)

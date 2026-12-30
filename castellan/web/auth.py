"""Dashboard authentication: one owner password, hashed with scrypt, and server-side sessions."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

COOKIE = "castellan_session"


def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("use at least 10 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return f"scrypt:{salt.hex()}:{digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split(":")
        given = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(given.hex(), digest)
    except ValueError:
        return False


class Sessions:
    def __init__(self, db, hours: float):
        self.db, self.hours = db, hours
        self._failures: dict[str, list[float]] = {}

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def locked(self, ip: str) -> bool:
        recent = [t for t in self._failures.get(ip, []) if t > time.time() - 900]
        self._failures[ip] = recent
        everywhere = sum(len(v) for v in self._failures.values())
        return len(recent) >= 5 or everywhere >= 50

    def failed(self, ip: str) -> None:
        self._failures.setdefault(ip, []).append(time.time())

    def create(self, ip: str) -> str:
        self._failures.pop(ip, None)
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.insert("web_sessions", token_hash=self._hash(token), created=now, expires=now + self.hours * 3600, ip=ip)
        return token

    def valid(self, token: str) -> bool:
        return bool(token) and self.db.one("SELECT 1 FROM web_sessions WHERE token_hash=? AND expires>?", (self._hash(token), time.time())) is not None

    def revoke(self, token: str) -> None:
        self.db.execute("DELETE FROM web_sessions WHERE token_hash=?", (self._hash(token),))

    def revoke_all(self) -> None:
        self.db.execute("DELETE FROM web_sessions")

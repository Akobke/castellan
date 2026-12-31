"""Pairing a Telegram account with this agent: a one-time code from the terminal, sent to the bot by the owner.

Only a hash of the code is stored. It ends after ten minutes, after five wrong tries by anyone, or once it was used.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

KEY = "telegram.pairing"
MINUTES, TRIES = 10, 5
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SHAPE = re.compile(r"(?:/start(?:@\w+)?\s+)?([A-Za-z2-9]{4})-?([A-Za-z2-9]{4})")


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def open_code(db) -> str:
    code = "".join(secrets.choice(LETTERS) for _ in range(8))
    db.set_setting(KEY, {"hash": _hash(code), "expires": time.time() + MINUTES * 60, "tries": 0})
    return f"{code[:4]}-{code[4:]}"


def state(db) -> dict:
    """What became of the last code: {open, tries, done}. `done` is {id, name} after a successful pairing."""
    found = db.setting(KEY) or {}
    alive = bool(found.get("hash")) and time.time() < found["expires"] and found["tries"] < TRIES
    return {"open": alive, "tries": found.get("tries", 0), "done": found.get("done")}


def close(db) -> None:
    db.set_setting(KEY, None)


def attempt(db, text: str) -> bool | None:
    """True for the right code, False for a wrong one, None when this is no attempt or no code is open."""
    match = SHAPE.fullmatch(text.strip())
    if not match or not state(db)["open"]:
        return None
    found = db.setting(KEY)
    if hmac.compare_digest(_hash((match[1] + match[2]).upper()), found["hash"]):
        return True
    db.set_setting(KEY, {**found, "tries": found["tries"] + 1})
    return False


def finish(db, ident: int, name: str) -> None:
    db.set_setting(KEY, {"done": {"id": ident, "name": name}})

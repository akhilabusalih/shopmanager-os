import getpass
import hashlib
import hmac
import json
import secrets
import time

from .config import atomic_json

COOKIE = "shopmonitor_session"


def password_digest(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def provision(root):
    password = getpass.getpass("Monitoring administrator password: ")
    if len(password) < 12 or len(password.encode("utf-8")) > 256:
        raise ValueError("Use a password of at least 12 characters and at most 256 bytes.")
    if password != getpass.getpass("Confirm monitoring password: "):
        raise ValueError("Passwords did not match.")
    salt = secrets.token_hex(24)
    generation = secrets.token_hex(16)
    atomic_json(root / "state" / "administrator.json",
                {"salt": salt, "hash": password_digest(password, salt), "generation": generation})
    atomic_json(root / "state" / "credential-change.json", {"generation": generation, "at": time.time()})


class Access:
    def __init__(self, root):
        self.path = root / "state" / "administrator.json"
        self.sessions = {}
        self.attempts = []

    def credential(self):
        try:
            with self.path.open(encoding="utf-8") as handle:
                value = json.loads(handle.read(1024))
            if all(isinstance(value.get(key), str) for key in ("salt", "hash", "generation")):
                return value
        except (OSError, ValueError, AttributeError):
            pass
        return None

    def reserve_attempt(self):
        now = time.monotonic()
        self.attempts = [stamp for stamp in self.attempts if now - stamp < 60]
        if len(self.attempts) >= 6:
            return False
        self.attempts.append(now)
        return True

    def verify(self, password):
        value = self.credential()
        if not value or not isinstance(password, str) or len(password.encode("utf-8")) > 256:
            return None
        try:
            if not hmac.compare_digest(value["hash"], password_digest(password, value["salt"])):
                return None
        except ValueError:
            return None
        return value

    def login(self, password):
        value = self.verify(password)
        if not value:
            return None
        now = time.monotonic()
        self.sessions = {key: entry for key, entry in self.sessions.items() if entry["expiry"] > now}
        if len(self.sessions) >= 16:
            del self.sessions[next(iter(self.sessions))]
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {"expiry": now + 1800, "csrf": secrets.token_urlsafe(24),
                                "generation": value["generation"]}
        return token

    def session(self, token):
        entry = self.sessions.get(token)
        if entry:
            value = self.credential()
            if value and entry["expiry"] > time.monotonic() and entry["generation"] == value["generation"]:
                return entry
            self.sessions.pop(token, None)
        return None

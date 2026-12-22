import getpass
import hashlib
import hmac
import http.client
import json
import secrets
import time

import jwt

from .config import atomic_json, backend_port

COOKIE = "shopmonitor_session"
SESSION_SECONDS = 1800
SESSION_CHECK_SECONDS = 15


class ShopSignInUnavailable(Exception):
    pass


class ShopSignInLocked(Exception):
    pass


def _shop_request(method, path, *, body=None, bearer=None, timeout=3):
    connection = http.client.HTTPConnection("127.0.0.1", backend_port(), timeout=timeout)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        connection.request(method, f"/api/auth/{path}", body=body, headers=headers)
        with connection.getresponse() as response:
            if response.status != 200:
                return response.status, {}
            raw = response.read(8193)
            data = json.loads(raw) if len(raw) <= 8192 else None
            if isinstance(data, dict):
                return response.status, data
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    raise ShopSignInUnavailable


def password_digest(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def provision(root):
    password = getpass.getpass("Offline monitoring password: ")
    if len(password) < 12 or len(password.encode("utf-8")) > 256:
        raise ValueError("Use a password of at least 12 characters and at most 256 bytes.")
    if password != getpass.getpass("Confirm offline monitoring password: "):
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

    def verify(self, password, username=None):
        if username is not None:
            if (not isinstance(username, str) or not 1 <= len(username.strip()) <= 50
                    or not isinstance(password, str) or not 1 <= len(password) <= 100):
                return None
            status, result = _shop_request("POST", "login", body=json.dumps({
                "username": username.strip(), "password": password,
            }))
            if status == 429:
                raise ShopSignInLocked
            if status in (400, 401, 403, 422):
                return None
            user = result.get("user")
            token = result.get("access_token")
            if (status != 200 or not isinstance(user, dict) or not isinstance(user.get("id"), str)
                    or not isinstance(user.get("username"), str) or not isinstance(token, str)
                    or not token or len(token) > 4096 or not token.isascii() or not token.isprintable()):
                raise ShopSignInUnavailable
            # Use the local POS response for authentication. The JWT claim only caps the monitor's lifetime.
            try:
                expires = jwt.decode(token, options={"verify_signature": False}).get("exp")
            except jwt.InvalidTokenError:
                raise ShopSignInUnavailable from None
            if type(expires) is not int or expires <= time.time():
                raise ShopSignInUnavailable
            return {"generation": user["id"], "username": user["username"], "shop_session": token,
                    "shop_expires": expires}

        value = self.credential()
        if not value or not isinstance(password, str) or len(password.encode("utf-8")) > 256:
            return None
        try:
            if not hmac.compare_digest(value["hash"], password_digest(password, value["salt"])):
                return None
        except ValueError:
            return None
        return {"generation": value["generation"]}

    def login(self, password, username=None):
        value = self.verify(password, username)
        if not value:
            return None
        now = time.monotonic()
        self.sessions = {key: entry for key, entry in self.sessions.items() if entry["expiry"] > now}
        if len(self.sessions) >= 16:
            del self.sessions[next(iter(self.sessions))]
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {**value, "expiry": now + SESSION_SECONDS, "csrf": secrets.token_urlsafe(24),
                                "check_after": now + SESSION_CHECK_SECONDS}
        return token

    def session(self, token):
        entry = self.sessions.get(token)
        if not entry:
            return None
        now = time.monotonic()
        if (entry["expiry"] <= now or ("shop_expires" in entry and entry["shop_expires"] <= time.time())
                or not self._session_valid(entry, now)):
            self.sessions.pop(token, None)
            return None
        return entry

    def _session_valid(self, entry, now):
        bearer = entry.get("shop_session")
        if not bearer:
            local = self.credential()
            return bool(local and entry["generation"] == local["generation"])
        if entry["check_after"] > now:
            return True
        entry["check_after"] = now + SESSION_CHECK_SECONDS
        try:
            status, result = _shop_request("GET", "validate-session", bearer=bearer, timeout=0.7)
        except ShopSignInUnavailable:
            # A signed-in operator can still read diagnostics during a POS outage.
            return True
        if status == 200:
            return result.get("valid") is True and result.get("locked") is False
        return status >= 500

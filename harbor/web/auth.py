from __future__ import annotations

import json
import os
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path

from itsdangerous import BadSignature, URLSafeTimedSerializer

from harbor.core.errors import HarborError, Unavailable

SESSION_COOKIE = "harbor_sid"
PILOT_SESSION_PATH = "/api/v1/auth/session"


@dataclass(frozen=True)
class LoginResult:
    authenticated: bool
    two_factor_required: bool = False


class PilotLogin:
    """Checks credentials against a Pilot bench Admin through its public session API.

    Harbor keeps none of Pilot's tokens: the session Pilot issues is revoked straight away.
    """

    def __init__(self, *admin_urls: str, timeout: float = 10.0):
        self.admin_urls = [url.rstrip("/") for url in admin_urls]
        self.timeout = timeout

    def verify(self, password: str, otp: str, client_ip: str) -> LoginResult:
        body = json.dumps({"password": password, "otp": otp}).encode()
        status, headers, payload = self._send("POST", body, {"X-Real-IP": client_ip})
        if status >= 400:
            error = payload.get("error") or {}
            raise HarborError(
                error.get("code", "login_failed"), error.get("message", "Sign-in failed."), status
            )
        if payload.get("authenticated"):
            self._revoke(headers.get_all("Set-Cookie") or [], client_ip)
            return LoginResult(authenticated=True)
        return LoginResult(authenticated=False, two_factor_required=bool(payload.get("two_factor_required")))

    def _revoke(self, set_cookies: list[str], client_ip: str) -> None:
        cookie = SimpleCookie()
        for header in set_cookies:
            cookie.load(header)
        if "sid" in cookie:
            self._send("DELETE", None, {"Cookie": f"sid={cookie['sid'].value}", "X-Real-IP": client_ip})

    def _send(self, method: str, body: bytes | None, headers: dict) -> tuple[int, object, dict]:
        """Ask the first address where something listens."""
        for admin_url in self.admin_urls:
            try:
                return self._send_to(admin_url, method, body, headers)
            except ConnectionRefusedError:
                continue
        raise _pilot_unavailable()

    def _send_to(
        self, admin_url: str, method: str, body: bytes | None, headers: dict
    ) -> tuple[int, object, dict]:
        request = urllib.request.Request(
            admin_url + PILOT_SESSION_PATH,
            data=body,
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, response.headers, _json(response.read())
        except urllib.error.HTTPError as error:
            return error.code, error.headers, _json(error.read())
        except (urllib.error.URLError, TimeoutError) as error:
            if isinstance(getattr(error, "reason", None), ConnectionRefusedError):
                raise error.reason from None
            raise _pilot_unavailable() from None


class SessionSigner:
    """Stateless signed session cookie. The key lives in a file only the web user can read."""

    def __init__(self, secret: str, max_age_seconds: int):
        self.serializer = URLSafeTimedSerializer(secret, salt="harbor-session")
        self.max_age_seconds = max_age_seconds

    @classmethod
    def from_file(cls, path: str, max_age_seconds: int) -> SessionSigner:
        return cls(_load_or_create_secret(Path(path)), max_age_seconds)

    def issue(self) -> str:
        return self.serializer.dumps({"user": "admin", "nonce": secrets.token_hex(8)})

    def is_valid(self, token: str | None) -> bool:
        if not token:
            return False
        try:
            self.serializer.loads(token, max_age=self.max_age_seconds)
        except BadSignature:
            return False
        return True


def _load_or_create_secret(path: Path) -> str:
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(48)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(secret)
    return secret


def _pilot_unavailable() -> Unavailable:
    return Unavailable("pilot_unavailable", "Couldn't reach Pilot to check your password. Is Pilot running?")


def _json(raw: bytes) -> dict:
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}

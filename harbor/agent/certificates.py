from __future__ import annotations

import socket
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path

from harbor.agent.docker import Runner
from harbor.agent.proxy import render
from harbor.core.errors import Invalid, Unavailable
from harbor.core.settings import RoutingSettings

CERTBOT_TIMEOUT = 300
HOOK_NAME = "harbor-reload-nginx"


class Certificates:
    """Let's Encrypt certificates for Harbor's public names, through certbot's webroot (HTTP-01) flow.

    They live in the shared /etc/letsencrypt, always named harbor-<name>, so the system's
    `certbot renew` keeps them fresh and a deploy hook reloads nginx afterwards.
    """

    def __init__(self, settings: RoutingSettings, runner: Runner = subprocess.run, resolve=socket.getaddrinfo):
        self.settings = settings
        self.live_dir = Path(settings.letsencrypt_dir) / "live"
        self.runner = runner
        self.resolve = resolve
        # issuing / error per certificate, in memory only: what's on disk says whether one is valid.
        self._states: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()

    @property
    def is_available(self) -> bool:
        return Path(self.settings.certbot).exists()

    @staticmethod
    def cert_name(name: str) -> str:
        return f"harbor-{name}"

    def get_paths(self, name: str) -> tuple[str, str] | None:
        folder = self.live_dir / self.cert_name(name)
        chain, key = folder / "fullchain.pem", folder / "privkey.pem"
        return (str(chain), str(key)) if chain.exists() and key.exists() else None

    def get_paths_for(self, name: str, hostnames: list[str]) -> tuple[str, str] | None:
        """The certificate's files, only if it covers every name; after a domain change it no longer does."""
        paths = self.get_paths(name)
        return paths if paths and set(hostnames) <= self.get_names(name) else None

    def get_names(self, name: str) -> set[str]:
        paths = self.get_paths(name)
        if paths is None:
            return set()
        result = self._run(self.settings.openssl, "x509", "-noout", "-ext", "subjectAltName", "-in", paths[0])
        return {item.strip()[4:] for item in result.stdout.replace("\n", ",").split(",") if item.strip().startswith("DNS:")}

    def get_status(self, name: str) -> dict:
        with self._lock:
            state, error = self._states.get(name, ("", ""))
        if not state:
            state = "valid" if self.get_paths(name) else "none"
        return {"state": state, "error": error, "expires_at": self.get_expiry(name) if state == "valid" else None}

    def set_state(self, name: str, state: str, error: str = "") -> None:
        with self._lock:
            if state in {"issuing", "error"}:
                self._states[name] = (state, error)
            else:
                self._states.pop(name, None)

    def get_expiry(self, name: str) -> str | None:
        paths = self.get_paths(name)
        if paths is None:
            return None
        result = self._run(self.settings.openssl, "x509", "-enddate", "-noout", "-in", paths[0])
        if result.returncode != 0 or "=" not in result.stdout:
            return None
        expiry = datetime.strptime(result.stdout.strip().split("=", 1)[1], "%b %d %H:%M:%S %Y %Z")
        return expiry.replace(tzinfo=UTC).isoformat()

    def check_dns(self, hostnames: list[str]) -> None:
        for hostname in hostnames:
            try:
                self.resolve(hostname, 80)
            except OSError:
                raise Invalid(
                    "dns_not_ready",
                    f"{hostname} doesn't resolve yet. Add a DNS record for it (or *.{hostname.partition('.')[2]}) "
                    "that points at this server, then try again.",
                ) from None

    def issue(self, name: str, hostnames: list[str], email: str) -> None:
        """Run certbot for the public names. The vhost must already serve the ACME webroot over HTTP."""
        if not self.is_available:
            raise Unavailable("certbot_missing", "certbot is not installed. Install it with: apt-get install certbot")
        Path(self.settings.www_dir, "acme").mkdir(parents=True, exist_ok=True)
        Path(self.settings.www_dir, "acme").chmod(0o755)
        argv = [
            self.settings.certbot,
            "certonly",
            "--webroot",
            "--webroot-path",
            str(Path(self.settings.www_dir) / "acme"),
            "--cert-name",
            self.cert_name(name),
            "--email",
            email,
            "--agree-tos",
            "--non-interactive",
            "--keep-until-expiring",
            "--expand",
            *(argument for hostname in hostnames for argument in ("-d", hostname)),
        ]
        result = self._run(*argv)
        if result.returncode != 0:
            tail = "\n".join((result.stderr or result.stdout or "").strip().splitlines()[-6:])
            raise Unavailable("certificate_failed", f"certbot could not get a certificate:\n{tail}")

    def delete(self, name: str) -> None:
        self.set_state(name, "none")
        if self.is_available and (self.live_dir / self.cert_name(name)).exists():
            self._run(self.settings.certbot, "delete", "--cert-name", self.cert_name(name), "--non-interactive")

    def install_renew_hook(self) -> None:
        """Reload nginx after certbot renews a Harbor certificate, under Pilot's lock, only if `nginx -t` passes."""
        hooks = Path(self.settings.letsencrypt_dir) / "renewal-hooks" / "deploy"
        if not self.is_available or not hooks.is_dir():
            return
        hook = hooks / HOOK_NAME
        hook.write_text(render("renew-hook.sh", lock_path=self.settings.nginx_lock_path, nginx=self.settings.nginx))
        hook.chmod(0o755)

    def _run(self, *argv: str) -> subprocess.CompletedProcess:
        try:
            return self.runner(
                list(argv), shell=False, check=False, capture_output=True, text=True, timeout=CERTBOT_TIMEOUT
            )
        except subprocess.TimeoutExpired:
            raise Unavailable("certificate_timeout", "certbot did not finish in time.") from None

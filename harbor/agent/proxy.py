from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from harbor.agent.docker import Runner
from harbor.core.errors import Invalid, Unavailable
from harbor.core.settings import RoutingSettings

log = logging.getLogger("harbor.agent")
TEMPLATES = Path(__file__).parent / "templates"
FILE_PREFIX = "harbor-"
UI_FILE = "harbor-ui"
# nginx answers unknown names with the first server it loads, so this sorts before Harbor's other files.
# It must not claim default_server: Pilot's catch-all does, and nginx refuses two.
UNKNOWN_HOST_FILE = "harbor-00-unknown"
CONFIG_HEADER = re.compile(r"^# configuration file (?P<path>\S+):$")
SERVER_NAME = re.compile(r"^\s*server_name\s+(?P<names>[^;]+);")
COMMAND_TIMEOUT = 60


@dataclass(frozen=True)
class Hostnames:
    """The names one vhost answers to. `certificate` is (fullchain, key) once the public names have one.
    `desktop` names work only in a browser on this server itself."""

    lan: list[str]
    public: list[str]
    certificate: tuple[str, str] | None = None
    desktop: tuple[str, ...] = ()

    @property
    def local(self) -> list[str]:
        """Names that never get a certificate."""
        return [*self.lan, *self.desktop]

    @property
    def all(self) -> list[str]:
        return [*self.local, *self.public]


class ProxyConfig:
    """Harbor's nginx vhosts in conf.d/harbor-*.conf, written under Pilot's nginx lock."""

    def __init__(self, settings: RoutingSettings, runner: Runner = subprocess.run):
        self.settings = settings
        self.conf_dir = Path(settings.nginx_conf_dir)
        self.runner = runner

    @property
    def is_available(self) -> bool:
        return Path(self.settings.nginx).exists() and self.conf_dir.is_dir()

    def render_app(self, name: str, names: Hostnames, upstream_port: int, max_body_mb: int) -> str:
        body = render(
            "app_proxy.conf",
            upstream_port=str(upstream_port),
            max_body_mb=str(max_body_mb),
            www_dir=self.settings.www_dir,
        )
        return f"# Managed by Harbor for {name}. Harbor rewrites this file; change the app in Harbor.\n" + self._servers(
            names, body
        )

    def render_ui(self, names: Hostnames) -> str:
        body = render("ui_proxy.conf", upstream_port=str(self.settings.web_port))
        return "# Managed by Harbor: the dashboard's own hostname.\n" + self._servers(names, body)

    def render_unknown_host(self) -> str:
        return "# Managed by Harbor: the answer for names no app uses.\n" + self._http(
            ["harbor-unknown.invalid"], render("unknown_host.conf")
        )

    def _servers(self, names: Hostnames, body: str) -> str:
        """Without a certificate every name is served over HTTP. With one, public names move to HTTPS
        and their HTTP server only answers ACME challenges and redirects; local names stay on HTTP."""
        if names.certificate is None or not names.public:
            return self._http(names.all, body)
        servers = [self._http(names.public, render("redirect.conf"))]
        if names.local:
            servers.insert(0, self._http(names.local, body))
        certificate, key = names.certificate
        servers.append(
            render(
                "https.conf",
                server_names=" ".join(names.public),
                certificate=certificate,
                certificate_key=key,
                body=body,
            )
        )
        return "\n".join(servers)

    def _http(self, server_names: list[str], body: str) -> str:
        return render("http.conf", server_names=" ".join(server_names), acme_dir=self.acme_dir, body=body)

    @property
    def acme_dir(self) -> str:
        return str(Path(self.settings.www_dir) / "acme")

    def apply(self, stem: str, content: str) -> None:
        """Write one vhost, test the whole nginx config, reload; put the old file back if the test fails."""
        self.require_available()
        path = self.conf_dir / f"{stem}.conf"
        with self.lock():
            previous = path.read_text() if path.exists() else None
            if previous == content:
                return
            _write_atomic(path, content)
            result = self._run(self.settings.nginx, "-t")
            if result.returncode != 0:
                _restore(path, previous)
                raise Invalid("proxy_invalid", f"nginx refused the config: {_tail(result.stderr)}")
            self._reload()

    def remove(self, stem: str) -> None:
        path = self.conf_dir / f"{stem}.conf"
        if not path.exists():
            return
        with self.lock():
            path.unlink()
            self._reload()

    def get_foreign_hostnames(self) -> set[str]:
        """Every server_name nginx serves from files Harbor does not own, such as Pilot's sites."""
        if not self.is_available:
            return set()
        result = self._run(self.settings.nginx, "-T")
        if result.returncode != 0:
            raise Unavailable("proxy_unavailable", f"nginx -T failed: {_tail(result.stderr)}")
        return parse_foreign_hostnames(result.stdout)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Pilot's nginx lock. Opened read-only and never created: a root-owned file would lock Pilot out."""
        try:
            descriptor = os.open(self.settings.nginx_lock_path, os.O_RDONLY)
        except FileNotFoundError:
            log.warning("no nginx lock at %s; Pilot is not managing nginx", self.settings.nginx_lock_path)
            yield
            return
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def _reload(self) -> None:
        """Also starts a stopped nginx: Pilot's installer leaves it off until a bench goes to production."""
        result = self.runner(
            ["systemctl", "reload-or-restart", "nginx"], shell=False, check=False, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise Unavailable("proxy_reload_failed", f"nginx did not reload: {_tail(result.stderr)}")

    def require_available(self) -> None:
        if not self.is_available:
            raise Unavailable(
                "proxy_unavailable", "nginx is not installed, so apps can't get their own hostname."
            )

    def _run(self, *argv: str) -> subprocess.CompletedProcess:
        return self.runner(
            list(argv), shell=False, check=False, capture_output=True, text=True, timeout=COMMAND_TIMEOUT
        )


def parse_foreign_hostnames(dump: str) -> set[str]:
    names: set[str] = set()
    is_foreign = False
    for line in dump.splitlines():
        header = CONFIG_HEADER.match(line)
        if header:
            is_foreign = not Path(header["path"]).name.startswith(FILE_PREFIX)
            continue
        match = SERVER_NAME.match(line)
        if is_foreign and match:
            names.update(name.lower() for name in match["names"].split() if name not in {"_", '""'})
    return names


def render(template: str, **values: str) -> str:
    text = (TEMPLATES / template).read_text()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    if "{{" in text:
        raise RuntimeError(f"{template} has a placeholder with no value")
    return text


def _write_atomic(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.new")
    temporary.write_text(content)
    temporary.chmod(0o644)
    temporary.replace(path)


def _restore(path: Path, previous: str | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
    else:
        _write_atomic(path, previous)


def _tail(text: str | None, count: int = 5) -> str:
    return "\n".join((text or "").strip().splitlines()[-count:])

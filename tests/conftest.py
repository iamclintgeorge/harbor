from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from harbor.agent.certificates import Certificates
from harbor.agent.docker import Docker
from harbor.agent.harbor import Harbor
from harbor.agent.mdns import Avahi
from harbor.agent.preferences import PreferenceStore
from harbor.agent.proxy import ProxyConfig
from harbor.agent.routing import Router
from harbor.agent.slices import Slices
from harbor.agent.stats import CgroupStats
from harbor.core.errors import HarborError
from harbor.core.settings import AgentSettings, RoutingSettings, Settings

PILOT_NGINX_DUMP = """nginx: the configuration file /etc/nginx/nginx.conf syntax is ok
# configuration file /etc/nginx/nginx.conf:
http {
    include /etc/nginx/conf.d/*.conf;
}
# configuration file /etc/nginx/conf.d/00-pilot.conf:
include /home/frappe/pilot/benches/*/config/nginx/include.conf;
# configuration file /home/frappe/pilot/benches/main/config/nginx/include.conf:
server {
    listen 80;
    server_name erp.box.local shop.example.com;
}
server {
    listen 80 default_server;
    server_name _;
}
# configuration file /etc/nginx/conf.d/harbor-whoami.conf:
server {
    server_name whoami.box.local;
}
"""


@dataclass
class FakeRunner:
    """Stands in for subprocess.run: records argv and answers like the docker CLI."""

    resolved: dict = field(default_factory=dict)
    containers: list[dict] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)
    calls: list[list[str]] = field(default_factory=list)
    options: list[dict] = field(default_factory=list)
    nginx_dump: str = PILOT_NGINX_DUMP
    letsencrypt_dir: str = ""
    oom_killed: bool = False
    issued: dict[str, list[str]] = field(default_factory=dict)
    volumes: dict[str, str] = field(default_factory=dict)

    def __call__(self, argv, **options):
        self.calls.append(list(argv))
        self.options.append(options)
        command = _compose_command(argv)
        returncode = 1 if command in self.failing else 0
        stdout = self._stdout(argv, command)
        if options.get("stdout") is not None:
            options["stdout"].write(f"{command} output\n")
            stdout = None
        return subprocess.CompletedProcess(
            argv, returncode, stdout=stdout, stderr="boom" if returncode else ""
        )

    def _issue(self, argv: list[str]) -> None:
        name = argv[argv.index("--cert-name") + 1]
        live = Path(self.letsencrypt_dir) / "live" / name
        live.mkdir(parents=True, exist_ok=True)
        for file in ("fullchain.pem", "privkey.pem"):
            (live / file).write_text(name)
        self.issued[name] = [argv[index + 1] for index, item in enumerate(argv) if item == "-d"]

    def _openssl(self, argv: list[str]) -> str:
        name = Path(argv[-1]).parent.name
        if "-enddate" in argv:
            return "notAfter=Mar  4 12:00:00 2027 GMT\n"
        names = ", ".join(f"DNS:{host}" for host in self.issued.get(name, []))
        return f"X509v3 Subject Alternative Name: \n    {names}\n"

    def commands(self) -> list[str]:
        return [_compose_command(argv) for argv in self.calls]

    def _stdout(self, argv: list[str], command: str) -> str:
        if command == "certbot-certonly" and command not in self.failing:
            self._issue(argv)
        if argv[0] == "openssl":
            return self._openssl(argv)
        answers = {
            "volume": lambda: "\n".join(self.volumes) if argv[2] == "ls" else self.volumes.get(argv[-1], ""),
            "images": lambda: json.dumps([{"ContainerName": "whoami-1", "Repository": "traefik/whoami", "Tag": "v1"}]),
            "nginx-T": lambda: self.nginx_dump,
            "config": lambda: json.dumps(self.resolved),
            "logs": lambda: "2026-12-04T10:00:00Z whoami-1 | GET /\n2026-12-04T10:00:01Z whoami-1 | GET /favicon.ico\n",
            "inspect": lambda: str(self.oom_killed).lower(),
            "ps": lambda: "\n".join(json.dumps(row) for row in self.containers),
        }
        if command in answers:
            return answers[command]()
        return "27.3.1" if "version" in argv or "info" in argv else ""


class FakeProcess:
    """Stands in for a long-running Popen such as avahi-publish."""

    def __init__(self, argv, **options):
        self.argv = argv
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


@dataclass
class FakeHost:
    total_memory_mb: int = 16384
    available_memory_mb: int = 9000
    cpu_count: int = 4
    cgroup_version: int = 2
    listening_ports: set[int] = field(default_factory=set)
    lan_ip: str | None = "192.168.1.20"
    cpu_model: str = "Intel(R) N150"
    architecture: str = "x86_64"
    render_nodes: list[str] = field(default_factory=list)
    swaps: list[dict] = field(default_factory=list)
    has_zram: bool = False


def _compose_command(argv: list[str]) -> str:
    if argv[0].endswith("nginx"):
        return f"nginx{argv[1]}"
    if argv[0].endswith("certbot"):
        return f"certbot-{argv[1]}"
    if argv[0] == "systemctl":
        return f"systemctl-{argv[1]}"
    if "-f" not in argv:
        return argv[1] if len(argv) > 1 else argv[0]
    rest = argv[argv.index("-f") + 2 :]
    if rest[:1] == ["--env-file"]:
        rest = rest[2:]
    return rest[0] if rest else ""


def whoami_compose(data_dir: str = "", **service) -> dict:
    definition = {
        "image": "traefik/whoami",
        "ports": [{"target": 80, "published": "8081", "protocol": "tcp"}],
    }
    definition.update(service)
    return {"name": "harbor-whoami", "services": {"whoami": definition}}


@pytest.fixture
def runner(tmp_path) -> FakeRunner:
    return FakeRunner(resolved=whoami_compose(), letsencrypt_dir=str(tmp_path / "letsencrypt"))


@pytest.fixture
def host() -> FakeHost:
    return FakeHost()


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Routing paths under tmp_path; nginx and avahi-publish are empty files so they count as installed."""
    agent = AgentSettings(
        apps_dir=str(tmp_path / "apps"),
        backups_dir=str(tmp_path / "backups"),
        docker="docker",
        use_slices=False,
        systemd_dir=str(tmp_path / "no-systemd"),
    )
    (tmp_path / "bin").mkdir()
    (tmp_path / "conf.d").mkdir()
    for binary in ("nginx", "avahi-publish", "certbot"):
        (tmp_path / "bin" / binary).touch()
    (tmp_path / ".nginx.lock").touch()
    routing = RoutingSettings(
        nginx=str(tmp_path / "bin/nginx"),
        nginx_conf_dir=str(tmp_path / "conf.d"),
        nginx_lock_path=str(tmp_path / ".nginx.lock"),
        avahi_publish=str(tmp_path / "bin/avahi-publish"),
        www_dir=str(tmp_path / "www"),
        preferences_path=str(tmp_path / "preferences.toml"),
        certbot=str(tmp_path / "bin/certbot"),
        openssl="openssl",
        letsencrypt_dir=str(tmp_path / "letsencrypt"),
    )
    return replace(Settings(), agent=agent, routing=routing)


@pytest.fixture
def router(settings, runner, host) -> Router:
    routing = settings.routing
    preferences = PreferenceStore(routing.preferences_path)
    preferences.update({"lan_name": "box", "hostname_style": "nested"})
    return Router(
        preferences,
        ProxyConfig(routing, runner),
        Avahi(routing.avahi_publish, FakeProcess),
        host,
        routing.www_dir,
        routing.web_port,
        Certificates(routing, runner, resolve=lambda host, port: [("ok",)]),
    )


@pytest.fixture
def cgroup_root(tmp_path) -> Path:
    return tmp_path / "cgroup"


@pytest.fixture
def harbor(settings, runner, host, router, cgroup_root) -> Harbor:
    instance = Harbor(
        settings,
        docker=Docker("docker", runner),
        host=host,
        slices=Slices("/unused", False),
        router=router,
        stats=CgroupStats(str(cgroup_root)),
    )
    instance.prepare()
    return instance


def wait_until_settled(harbor: Harbor, name: str, timeout: float = 5.0) -> dict:
    """Wait for the deploy worker to write its outcome and release the app's lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = harbor.deployment(name).get_status()
        if status["status"] != "deploying" and _is_unlocked(harbor, name):
            return status
        time.sleep(0.01)
    raise AssertionError(f"{name} is still deploying")


def _is_unlocked(harbor: Harbor, name: str) -> bool:
    try:
        harbor.acquire(name).release()
    except HarborError:
        return False
    return True

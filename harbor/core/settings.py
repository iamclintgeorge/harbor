from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from harbor.core.errors import HarborError

DEFAULT_PATH = Path("/etc/harbor/harbor.toml")


@dataclass(frozen=True)
class AgentSettings:
    socket_path: str = "/run/harbor/harbor.sock"
    apps_dir: str = "/var/lib/harbor/apps"
    backups_dir: str = "/var/lib/harbor/backups"
    web_user: str = "harbor"
    docker: str = "/usr/bin/docker"
    use_slices: bool = True
    systemd_dir: str = "/etc/systemd/system"


@dataclass(frozen=True)
class WebSettings:
    # The bench's admin.port in bench.toml.
    pilot_admin_port: int = 7000
    # Set only when Pilot's Admin is somewhere else; replaces the port.
    pilot_admin_url: str = ""
    secret_path: str = "/var/lib/harbor-web/secret"
    session_hours: int = 12
    secure_cookie: bool = False

    @property
    def pilot_admin_urls(self) -> tuple[str, ...]:
        """Where to look for Pilot's Admin. Pilot moves it to the next port in production."""
        if self.pilot_admin_url:
            return (self.pilot_admin_url,)
        return tuple(f"http://127.0.0.1:{port}" for port in (self.pilot_admin_port + 1, self.pilot_admin_port))


@dataclass(frozen=True)
class BudgetSettings:
    reserve_mb: int | None = None
    reserve_cpus: float = 1.0
    harbor_mb: int | None = None
    # Unset means by tier: 512 MB on small hosts, 1 GB on medium, 2 GB on large.
    default_app_mb: int | None = None
    default_app_cpus: float = 1.0
    # Read and write speed all apps share, so they can't slow Frappe's saves. 0 means no limit.
    disk_mb_per_second: int = 0


@dataclass(frozen=True)
class PortSettings:
    reserved: tuple[int, ...] = (22, 80, 443, 3306, 5432, 6379)
    reserved_ranges: tuple[tuple[int, int], ...] = ((7000, 7100),)

    def is_reserved(self, port: int) -> bool:
        return port in self.reserved or any(low <= port <= high for low, high in self.reserved_ranges)


@dataclass(frozen=True)
class RoutingSettings:
    nginx: str = "/usr/sbin/nginx"
    nginx_conf_dir: str = "/etc/nginx/conf.d"
    # Pilot's flock file. Harbor opens it read-only and never creates it.
    nginx_lock_path: str = "/home/frappe/pilot/benches/.nginx.lock"
    avahi_publish: str = "/usr/bin/avahi-publish"
    www_dir: str = "/var/lib/harbor/www"
    preferences_path: str = "/var/lib/harbor/preferences.toml"
    web_port: int = 7100
    # Names for a browser on this server's own screen, such as Box GUI: <app>.<desktop_domain>.
    # Empty on servers without one.
    desktop_domain: str = ""
    upstream_ports: tuple[int, int] = (20000, 29999)
    certbot: str = "/usr/bin/certbot"
    openssl: str = "/usr/bin/openssl"
    letsencrypt_dir: str = "/etc/letsencrypt"


@dataclass(frozen=True)
class HardwareSettings:
    zram_config: str = "/etc/systemd/zram-generator.conf"
    zram_generator: str = "/usr/lib/systemd/system-generators/zram-generator"


@dataclass(frozen=True)
class DesktopSettings:
    # Where the compositor of this server's own screen keeps its sockets. Empty means no desktop.
    runtime_dir: str = ""
    apps: tuple[str, ...] = ("firefox",)
    user: str = "harbor-desktop"
    compositor_group: str = "kiosk"
    home_dir: str = "/var/lib/harbor/desktop"
    # All desktop apps together, out of Harbor's own total.
    memory_mb: int = 1536
    wlrctl: str = "/usr/bin/wlrctl"


@dataclass(frozen=True)
class CatalogSettings:
    repos: tuple[str, ...] = ("https://github.com/runtipi/runtipi-appstore",)
    cache_dir: str = "/var/lib/harbor-web/catalog"
    git: str = "/usr/bin/git"


@dataclass(frozen=True)
class Settings:
    agent: AgentSettings = field(default_factory=AgentSettings)
    web: WebSettings = field(default_factory=WebSettings)
    budget: BudgetSettings = field(default_factory=BudgetSettings)
    ports: PortSettings = field(default_factory=PortSettings)
    routing: RoutingSettings = field(default_factory=RoutingSettings)
    catalog: CatalogSettings = field(default_factory=CatalogSettings)
    hardware: HardwareSettings = field(default_factory=HardwareSettings)
    desktop: DesktopSettings = field(default_factory=DesktopSettings)

    @classmethod
    def load(cls, path: str | Path | None = None) -> Settings:
        """Read harbor.toml. HARBOR_CONFIG overrides the default path; a missing file means defaults."""
        path = Path(path or os.environ.get("HARBOR_CONFIG") or DEFAULT_PATH)
        if not path.exists():
            return cls()
        with path.open("rb") as file:
            return cls.from_dict(tomllib.load(file))

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        sections = {
            "agent": AgentSettings,
            "web": WebSettings,
            "budget": BudgetSettings,
            "ports": PortSettings,
            "routing": RoutingSettings,
            "catalog": CatalogSettings,
            "hardware": HardwareSettings,
            "desktop": DesktopSettings,
        }
        _reject_unknown(data, set(sections), "harbor.toml")
        return cls(
            **{name: _section(section, data.get(name, {}), name) for name, section in sections.items()}
        )


def _section(section_class: type, values: dict, name: str):
    allowed = {item.name for item in fields(section_class)}
    _reject_unknown(values, allowed, f"[{name}]")
    values = {key: _freeze(value) for key, value in values.items()}
    return section_class(**values)


def _freeze(value):
    """TOML arrays become tuples so frozen settings stay hashable and immutable."""
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _reject_unknown(values: dict, allowed: set[str], where: str) -> None:
    unknown = set(values) - allowed
    if unknown:
        raise HarborError("invalid_settings", f"Unknown keys in {where}: {', '.join(sorted(unknown))}", 500)

from __future__ import annotations

import os
import re
import socket
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from harbor.core import toml_writer
from harbor.core.errors import Invalid
from harbor.core.validation import validate_label

HOSTNAME_STYLES = ("nested", "flat")


@dataclass(frozen=True)
class Preferences:
    """Settings the owner changes from the dashboard. harbor.toml keeps the operator's settings."""

    lan_name: str
    lan_enabled: bool = True
    # flat: whoami-box.local resolves everywhere. nested: whoami.box.local needs multi-label mDNS,
    # which Linux (nss-mdns) and Windows don't resolve by default.
    hostname_style: str = "flat"
    # Host folders the owner approved for app binds, such as a media library.
    storage_roots: tuple[str, ...] = ()
    # Public names: <subdomain>.<base_domain>, with a Let's Encrypt certificate.
    base_domain: str = ""
    letsencrypt_email: str = ""
    dashboard_public: bool = False
    # Snapshots kept per app, and whether harbor-backup.timer snapshots every app nightly.
    backup_keep: int = 7
    backup_nightly: bool = False

    def get_lan_hostname(self, label: str) -> str | None:
        if not self.lan_enabled:
            return None
        if self.hostname_style == "flat":
            return f"{label}-{self.lan_name}.local"
        return f"{label}.{self.lan_name}.local"

    def get_public_hostname(self, label: str) -> str | None:
        return f"{label}.{self.base_domain}" if self.base_domain else None

    def to_dict(self) -> dict:
        return asdict(self)


def _validate_bool(key: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise Invalid("invalid_settings", f"{key} must be true or false.")
    return value


def _validate_style(key: str, value: object) -> str:
    if value not in HOSTNAME_STYLES:
        raise Invalid("invalid_settings", f"{key} must be one of {', '.join(HOSTNAME_STYLES)}.")
    return value


# System folders, plus every folder that contains one, can never be a storage root.
PROTECTED_PATHS = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/root", "/run", "/sbin", "/sys", "/usr",
    "/var/lib/docker", "/var/lib/harbor", "/var/lib/containerd", "/var/run",
)


def _validate_storage_roots(key: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > 20:
        raise Invalid("invalid_settings", f"{key} must be a list of at most 20 folders.")
    return tuple(_validate_storage_root(item) for item in value)


def _validate_storage_root(path: object) -> str:
    if not isinstance(path, str) or not path.startswith("/") or os.path.realpath(path) != path.rstrip("/"):
        raise Invalid("invalid_settings", f"{path!r} must be an absolute folder path without links.")
    if not os.path.isdir(path):
        raise Invalid("invalid_settings", f"{path} does not exist or is not a folder.")
    root = Path(path)
    for protected in map(Path, PROTECTED_PATHS):
        if root == protected or protected in root.parents or root in protected.parents or root == Path("/"):
            raise Invalid("invalid_settings", f"{path} holds system files and can't be shared with apps.")
    return str(root)


EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_domain(value: object) -> str:
    """Empty, or two or more DNS labels such as apps.example.com."""
    if value == "":
        return ""
    labels = value.lower().split(".") if isinstance(value, str) else []
    if len(labels) < 2 or len(value) > 200:
        raise Invalid("invalid_settings", "The base domain needs at least two parts, like apps.example.com.")
    return ".".join(validate_label(label, "base domain") for label in labels)


def _validate_count(key: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Invalid("invalid_settings", f"{key} must be a whole number from {low} to {high}.")
    return value


def _validate_email(value: object) -> str:
    if value != "" and (not isinstance(value, str) or not EMAIL.match(value)):
        raise Invalid("invalid_settings", "Enter a valid email address for Let's Encrypt.")
    return value


VALIDATORS: dict[str, Callable[[str, object], object]] = {
    "lan_name": lambda key, value: validate_label(value, "LAN name"),
    "lan_enabled": _validate_bool,
    "hostname_style": _validate_style,
    "storage_roots": _validate_storage_roots,
    "base_domain": lambda key, value: _validate_domain(value),
    "letsencrypt_email": lambda key, value: _validate_email(value),
    "dashboard_public": _validate_bool,
    "backup_keep": lambda key, value: _validate_count(key, value, 1, 100),
    "backup_nightly": _validate_bool,
}


class PreferenceStore:
    """The agent is the only writer of preferences.toml."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def get(self) -> Preferences:
        defaults = Preferences(lan_name=default_lan_name())
        if not self.path.exists():
            return defaults
        with self.path.open("rb") as file:
            stored = tomllib.load(file)
        known = {item.name for item in fields(Preferences)}
        values = {key: tuple(value) if isinstance(value, list) else value for key, value in stored.items()}
        return replace(defaults, **{key: value for key, value in values.items() if key in known})

    def update(self, changes: dict) -> Preferences:
        unknown = set(changes) - set(VALIDATORS)
        if unknown:
            raise Invalid("invalid_settings", f"Unknown settings: {', '.join(sorted(unknown))}.")
        clean = {key: VALIDATORS[key](key, value) for key, value in changes.items()}
        preferences = replace(self.get(), **clean)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp")
        temporary.write_text(toml_writer.dumps(preferences.to_dict()))
        temporary.replace(self.path)
        return preferences


def default_lan_name() -> str:
    """The machine's hostname as a DNS label, which avahi already publishes as <name>.local."""
    label = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")
    return label[:63].rstrip("-") or "harbor-box"

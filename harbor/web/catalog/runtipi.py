from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from harbor.web.catalog.forms import get_fields, validate_values

CONFIG_FILE = "config.json"
COMPOSE_FILE = "docker-compose.json"
MAX_SEED_BYTES = 512 * 1024
DEFAULT_ID = 1000
# Read-only time settings; Harbor sets TZ instead of binding host files.
DROPPED_HOST_PATHS = {"/etc/localtime", "/etc/timezone"}
NEEDS_HOST_ACCESS = ("privileged", "capAdd", "devices", "sysctls", "pid")
HOST_PATH_PREFIXES = ("${APP_DATA_DIR}", "${ROOT_FOLDER_HOST}")
# Dynamic-compose keys copied as they are, with their compose names.
PLAIN_KEYS = {
    "command": "command",
    "entrypoint": "entrypoint",
    "user": "user",
    "hostname": "hostname",
    "tty": "tty",
    "stdinOpen": "stdin_open",
    "workingDir": "working_dir",
    "stopGracePeriod": "stop_grace_period",
    "stopSignal": "stop_signal",
    "shmSize": "shm_size",
    "ulimits": "ulimits",
    "capDrop": "cap_drop",
    "securityOpt": "security_opt",
    "networkMode": "network_mode",
    # Kept so ComposeGuard refuses them by name, instead of Harbor dropping them silently.
    "privileged": "privileged",
    "capAdd": "cap_add",
    "devices": "devices",
    "sysctls": "sysctls",
    "pid": "pid",
}


@dataclass(frozen=True)
class RenderContext:
    """Host facts that fill Runtipi's variables."""

    hostname: str
    host_port: int
    lan_ip: str
    timezone: str
    architecture: str
    storage_root: str | None = None


@dataclass
class Rendered:
    compose: str
    env: dict[str, str]
    files: list[dict]
    proxy: dict


@dataclass
class RuntipiApp:
    """One app folder of a Runtipi appstore: config.json, docker-compose.json, metadata/, data/."""

    id: str
    path: Path
    config: dict
    compose: dict | None = None
    problems: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path, architecture: str) -> RuntipiApp | None:
        """None when the folder is not a listable app: not available, deprecated, no web UI, or wrong CPU."""
        config = _read_json(path / CONFIG_FILE)
        if not isinstance(config, dict) or not _is_listed(config, architecture):
            return None
        compose = _read_json(path / COMPOSE_FILE)
        app = cls(path.name, path, config, compose if isinstance(compose, dict) else None)
        app.problems = app._find_problems()
        return app

    @property
    def main_service(self) -> dict:
        services = (self.compose or {}).get("services") or []
        main = next((service for service in services if service.get("isMain")), None)
        return main or next(service for service in services if service.get("internalPort"))

    @property
    def data_owner(self) -> dict:
        """Who owns new folders under data/. Runtipi's default is 1000:1000."""
        uid, gid = self.config.get("uid", DEFAULT_ID), self.config.get("gid", DEFAULT_ID)
        valid = all(isinstance(value, int) and not isinstance(value, bool) for value in (uid, gid))
        return {"uid": uid, "gid": gid} if valid else {"uid": DEFAULT_ID, "gid": DEFAULT_ID}

    @property
    def logo_path(self) -> Path | None:
        for candidate in sorted((self.path / "metadata").glob("logo.*")):
            if _is_inside(candidate, self.path):
                return candidate
        return None

    def get_summary(self) -> dict:
        return {
            "id": self.id,
            "name": str(self.config.get("name") or self.id),
            "short_desc": str(self.config.get("short_desc") or ""),
            "categories": [str(item) for item in self.config.get("categories") or []],
            "version": str(self.config.get("version") or ""),
            "port": self.config.get("port"),
            "problems": self.problems,
        }

    def get_detail(self) -> dict:
        return {
            **self.get_summary(),
            "description": str(self.config.get("description") or ""),
            "website": str(self.config.get("website") or ""),
            "source": str(self.config.get("source") or ""),
            "fields": get_fields(self.config.get("form_fields") or []),
            "uses_storage": "${ROOT_FOLDER_HOST}" in json.dumps(self.compose or {}),
        }

    def render(self, values: dict, context: RenderContext) -> Rendered:
        """A Harbor compose file (JSON, which is YAML) and its env. ComposeGuard still checks the result."""
        env = {**validate_values(self.config.get("form_fields") or [], values), **_runtipi_env(self, context)}
        services = {}
        main_name = self.main_service["name"]
        main_port = _internal_port(self.main_service, context.host_port)
        for service in _apply_overrides(self.compose, context.architecture):
            published = (context.host_port, main_port) if service["name"] == main_name else None
            services[service["name"]] = _convert_service(service, published)
        text = json.dumps({"services": services}, indent=2).replace("{{RUNTIPI_APP_ID}}", self.id)
        proxy = {"service": main_name, "port": main_port}
        return Rendered(text, env, self.get_seed_files(), proxy)

    def get_seed_files(self) -> list[dict]:
        """Files under the app's data/ folder. Runtipi copies them to ${APP_DATA_DIR}/data, Harbor's data/data."""
        root = self.path / "data"
        if not root.is_dir():
            return []
        files = []
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts) or path.is_symlink():
                continue
            if not _is_inside(path, self.path):
                continue
            content = path.read_bytes()
            files.append(
                {
                    "path": f"data/{relative.as_posix()}",
                    "content": base64.b64encode(content).decode(),
                    "executable": os.access(path, os.X_OK),
                }
            )
        return files

    def _find_problems(self) -> list[str]:
        if self.compose is None or not (self.compose.get("services")):
            return ["Only Runtipi's older compose format is available for this app."]
        services = self.compose["services"]
        problems = [message for check, message in SERVICE_CHECKS if any(check(service) for service in services)]
        if not any(service.get("internalPort") for service in services):
            problems.append("The app has no web port.")
        if _folder_size(self.path / "data") > MAX_SEED_BYTES:
            problems.append("Ships more than 512 KB of starter data.")
        return problems


def _runtipi_env(app: RuntipiApp, context: RenderContext) -> dict[str, str]:
    storage = context.storage_root or "./data/storage"
    return {
        "APP_ID": app.id,
        # Runtipi's APP_DATA_DIR is the app's whole data folder, which is Harbor's data/.
        "APP_DATA_DIR": "./data",
        "APP_PORT": str(context.host_port),
        "APP_DOMAIN": context.hostname,
        "APP_HOST": context.hostname,
        "APP_PROTOCOL": "http",
        "LOCAL_DOMAIN": context.hostname.partition(".")[2] or context.hostname,
        "TZ": context.timezone,
        "ROOT_FOLDER_HOST": storage,
        "STORAGE_PATH": storage,
        "INTERNAL_IP": context.lan_ip,
        "NETWORK_INTERFACE": context.lan_ip,
        "TIPI_UID": "1000",
        "TIPI_GID": "1000",
    }


def _convert_service(service: dict, published: tuple[int, int] | None) -> dict:
    """`published` is (host port, container port) for the main service."""
    converted = {"image": service["image"]}
    converted.update({name: service[key] for key, name in PLAIN_KEYS.items() if key in service})
    ports = [entry for port in service.get("addPorts") or [] for entry in _convert_ports(port)]
    if published:
        ports.insert(0, f"{published[0]}:{published[1]}")
    optional = {
        "environment": {item["key"]: str(item["value"]) for item in service.get("environment") or []},
        "volumes": [volume for volume in map(_convert_volume, service.get("volumes") or []) if volume],
        "ports": ports,
        "depends_on": service.get("dependsOn"),
        "healthcheck": _convert_healthcheck(service["healthCheck"]) if service.get("healthCheck") else None,
    }
    converted.update({key: value for key, value in optional.items() if value})
    return converted


def _internal_port(service: dict, host_port: int) -> int:
    """`${APP_PORT}` means the container listens on the same port as the host."""
    value = str(service["internalPort"])
    return host_port if value == "${APP_PORT}" else int(value)


def _convert_volume(volume: dict) -> str | None:
    if volume["hostPath"] in DROPPED_HOST_PATHS:
        return None
    suffix = ":ro" if volume.get("readOnly") else ""
    return f"{volume['hostPath']}:{volume['containerPath']}{suffix}"


def _convert_ports(port: dict) -> list[str]:
    """One `[ip:]host:container/protocol` entry per protocol; TCP when neither is set."""
    protocols = [name for name in ("tcp", "udp") if port.get(name)] or ["tcp"]
    prefix = f"{port['interface']}:" if port.get("interface") else ""
    return [f"{prefix}{port['hostPort']}:{port['containerPort']}/{protocol}" for protocol in protocols]


def _convert_healthcheck(check: dict) -> dict:
    names = {"test": "test", "interval": "interval", "timeout": "timeout", "retries": "retries"}
    converted = {name: check[key] for key, name in names.items() if key in check}
    if "startPeriod" in check:
        converted["start_period"] = check["startPeriod"]
    return converted


def _apply_overrides(compose: dict, architecture: str) -> list[dict]:
    services = [dict(service) for service in compose["services"]]
    for override in compose.get("overrides") or []:
        if override.get("architecture") != architecture:
            continue
        for change in override.get("services") or []:
            for service in services:
                if service["name"] == change.get("name"):
                    service.update(change)
    return services


def _is_listed(config: dict, architecture: str) -> bool:
    architectures = config.get("supported_architectures") or [architecture]
    return (
        config.get("available") is not False
        and not config.get("deprecated")
        and not config.get("no_gui")
        and architecture in architectures
    )


def _needs_host_access(service: dict) -> bool:
    return any(service.get(key) for key in NEEDS_HOST_ACCESS)


def _mounts_host_folders(service: dict) -> bool:
    return any(_is_host_path(volume) for volume in service.get("volumes") or [])


def _publishes_port_range(service: dict) -> bool:
    return any(not str(port.get("hostPort", "")).isdigit() for port in service.get("addPorts") or [])


def _has_variable_web_port(service: dict) -> bool:
    port = str(service.get("internalPort", ""))
    return bool(port) and not port.isdigit() and port != "${APP_PORT}"


def _is_unconfined(service: dict) -> bool:
    return any("unconfined" in str(item) or "disable" in str(item) for item in service.get("securityOpt") or [])


def _is_host_path(volume: dict) -> bool:
    path = str(volume.get("hostPath", ""))
    return path not in DROPPED_HOST_PATHS and not path.startswith(HOST_PATH_PREFIXES)


def _folder_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file() and not item.is_symlink())


def _is_inside(path: Path, root: Path) -> bool:
    """Catalog repos are untrusted: never follow a link out of the checkout."""
    real = Path(os.path.realpath(path))
    return real.is_file() and Path(os.path.realpath(root)) in real.parents


def _read_json(path: Path) -> object:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return json.loads(path.read_text())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


# What a Runtipi app may ask for that ComposeGuard would refuse, shown in the store before installing.
SERVICE_CHECKS = (
    (_needs_host_access, "Needs privileged access to the host, which Harbor doesn't allow."),
    (lambda service: service.get("networkMode") == "host", "Needs the host's network, which Harbor doesn't allow."),
    (_is_unconfined, "Turns off container security profiles, which Harbor doesn't allow."),
    (_mounts_host_folders, "Mounts host folders outside its data folder."),
    (_publishes_port_range, "Publishes a range of ports, which Harbor doesn't support yet."),
    (_has_variable_web_port, "Its web port depends on a setting Harbor can't read yet."),
)

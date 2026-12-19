from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path

from harbor.agent.budget import get_swap_mb
from harbor.core.errors import Invalid

FORBIDDEN_SERVICE_KEYS = {
    "privileged": "Privileged containers can take over the host.",
    "cap_add": "Extra Linux capabilities are not allowed.",
    "devices": "Device passthrough is not allowed yet.",
    "sysctls": "Kernel parameters (sysctls) are not allowed.",
    "cgroup_parent": "Harbor sets the cgroup itself.",
    "build": "Building images is not supported. Use a published image.",
    "env_file": "env_file is not supported. Add variables in Harbor instead.",
    "external_links": "Links to containers outside the app are not allowed.",
    "oom_kill_disable": "Disabling the OOM killer is not allowed.",
}
HOST_NAMESPACE_KEYS = ("pid", "ipc", "userns_mode", "uts")
UNSUPPORTED_TOP_LEVEL = ("secrets", "configs")
LOG_OPTIONS = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
PIDS_LIMIT = 512


@dataclass(frozen=True)
class Limits:
    memory_mb: int
    cpus: float
    slice_name: str | None = None


class ComposeGuard:
    """Checks a normalised compose file (from `docker compose config --format json`) and adds guardrails."""

    def __init__(self, data_dir: Path, storage_roots: tuple[str, ...] = ()):
        self.data_dir = Path(os.path.realpath(data_dir))
        self.allowed_roots = [self.data_dir, *(Path(os.path.realpath(root)) for root in storage_roots)]

    def check(self, compose: dict) -> list[int]:
        """Raise on anything unsafe; return the host ports the app publishes."""
        services = compose.get("services") or {}
        if not services:
            raise Invalid("compose_invalid", "The compose file has no services.")
        self._check_top_level(compose)
        bindings: list[tuple[int, str]] = []
        for name, service in services.items():
            self._check_service(name, service)
            bindings.extend(self._published_bindings(name, service))
        if len(bindings) != len(set(bindings)):
            raise Invalid("port_duplicate", "Two services publish the same host port.")
        # One port number may be published for both TCP and UDP.
        return list(dict.fromkeys(port for port, _protocol in bindings))

    def apply_limits(self, compose: dict, project: str, limits: Limits) -> dict:
        guarded = copy.deepcopy(compose)
        guarded["name"] = project
        for service in guarded["services"].values():
            service.get("deploy", {}).pop("resources", None)
            service["mem_limit"] = f"{limits.memory_mb}m"
            # Docker counts memory and swap together here.
            service["memswap_limit"] = f"{limits.memory_mb + get_swap_mb(limits.memory_mb)}m"
            service["cpus"] = limits.cpus
            service["pids_limit"] = PIDS_LIMIT
            service["logging"] = copy.deepcopy(LOG_OPTIONS)
            service.setdefault("restart", "unless-stopped")
            if limits.slice_name:
                service["cgroup_parent"] = limits.slice_name
        return guarded

    @staticmethod
    def get_services(compose: dict) -> dict[str, list[int]]:
        """Container ports per service, for picking which one nginx forwards to."""
        services = {}
        for name, service in (compose.get("services") or {}).items():
            targets = {int(port["target"]) for port in service.get("ports") or [] if port.get("target")}
            targets |= {int(str(port).split("/")[0]) for port in service.get("expose") or []}
            services[name] = sorted(targets)
        return services

    def bind_upstream(self, compose: dict, proxy: dict, upstream_port: int) -> dict:
        """Publish the proxied container port on loopback only, so the app is reached through nginx."""
        service = (compose.get("services") or {}).get(proxy["service"])
        if service is None:
            raise Invalid("invalid_proxy", f"The compose file has no service named {proxy['service']}.")
        if service.get("network_mode"):
            raise Invalid("invalid_proxy", f"Service {proxy['service']} uses network_mode, so it can't be proxied.")
        bound = copy.deepcopy(compose)
        ports = [port for port in service.get("ports") or [] if int(port.get("target", 0)) != proxy["port"]]
        loopback = {"target": proxy["port"], "published": str(upstream_port), "host_ip": "127.0.0.1"}
        bound["services"][proxy["service"]]["ports"] = [*ports, {**loopback, "protocol": "tcp"}]
        return bound

    def get_published_ports(self, compose: dict) -> list[int]:
        bindings = (
            binding
            for name, service in (compose.get("services") or {}).items()
            for binding in self._published_bindings(name, service)
        )
        return list(dict.fromkeys(port for port, _protocol in bindings))

    def _check_top_level(self, compose: dict) -> None:
        for key in UNSUPPORTED_TOP_LEVEL:
            if compose.get(key):
                raise Invalid("compose_forbidden", f"Top-level {key} are not supported yet.")
        for name, volume in (compose.get("volumes") or {}).items():
            _check_named_resource("volume", name, volume or {}, allowed_drivers={"local"})
        for name, network in (compose.get("networks") or {}).items():
            _check_named_resource("network", name, network or {}, allowed_drivers={"bridge"})

    def _check_service(self, name: str, service: dict) -> None:
        for key, reason in FORBIDDEN_SERVICE_KEYS.items():
            if service.get(key):
                raise Invalid("compose_forbidden", f"Service {name}: {reason}")
        for key in HOST_NAMESPACE_KEYS:
            if service.get(key) == "host":
                raise Invalid("compose_forbidden", f"Service {name}: {key}: host is not allowed.")
        _check_network_mode(name, service.get("network_mode"))
        _check_security_options(name, service.get("security_opt") or [])
        if int(service.get("oom_score_adj") or 0) < 0:
            raise Invalid("compose_forbidden", f"Service {name}: a negative oom_score_adj is not allowed.")
        self._check_mounts(name, service)

    def _check_mounts(self, name: str, service: dict) -> None:
        for source in service.get("volumes_from") or []:
            if str(source).startswith("container:"):
                raise Invalid(
                    "compose_forbidden", f"Service {name}: volumes_from a container is not allowed."
                )
        for volume in service.get("volumes") or []:
            self._check_mount(name, volume)

    def _check_mount(self, service: str, volume: dict) -> None:
        kind = volume.get("type")
        if kind in {"volume", "tmpfs"}:
            return
        if kind != "bind":
            raise Invalid("compose_forbidden", f"Service {service}: {kind} mounts are not allowed.")
        source = Path(os.path.realpath(volume.get("source", "")))
        if not any(source == root or root in source.parents for root in self.allowed_roots):
            raise Invalid(
                "bind_outside_app",
                f"Service {service}: {volume.get('source')} is outside the app's data folder. "
                "Use a path under ./data/, or a storage folder approved in Settings.",
            )

    def _published_bindings(self, service: str, definition: dict) -> list[tuple[int, str]]:
        bindings = []
        for port in definition.get("ports") or []:
            published = str(port.get("published") or "")
            if not published.isdigit():
                raise Invalid(
                    "port_unpublished",
                    f"Service {service}: give container port {port.get('target')} a single host port, like 8080:80.",
                )
            bindings.append((int(published), port.get("protocol") or "tcp"))
        return bindings


def _check_named_resource(kind: str, name: str, resource: dict, allowed_drivers: set[str]) -> None:
    if resource.get("external"):
        raise Invalid("compose_forbidden", f"External {kind} {name} is not allowed.")
    if resource.get("driver") and resource["driver"] not in allowed_drivers:
        raise Invalid(
            "compose_forbidden", f"The {resource['driver']} driver for {kind} {name} is not allowed."
        )
    if resource.get("driver_opts"):
        raise Invalid("compose_forbidden", f"driver_opts on {kind} {name} are not allowed.")


def _check_network_mode(service: str, mode: str | None) -> None:
    if mode is None or mode in {"none", "bridge"} or mode.startswith("service:"):
        return
    raise Invalid("compose_forbidden", f"Service {service}: network_mode {mode} is not allowed.")


def _check_security_options(service: str, options: list[str]) -> None:
    for option in options:
        lowered = str(option).lower()
        if "unconfined" in lowered or "disable" in lowered:
            raise Invalid("compose_forbidden", f"Service {service}: security_opt {option} is not allowed.")

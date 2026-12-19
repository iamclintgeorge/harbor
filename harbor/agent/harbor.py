from __future__ import annotations

import os
import pwd
import threading
from dataclasses import dataclass, field
from pathlib import Path

from harbor import __version__
from harbor.agent.backups import Backups
from harbor.agent.budget import ResourceBudget
from harbor.agent.certificates import Certificates
from harbor.agent.compose_guard import ComposeGuard, Limits
from harbor.agent.deployment import Deployment, now
from harbor.agent.desktop_apps import DesktopApps
from harbor.agent.docker import Docker
from harbor.agent.hardware import Hardware, remove_gpu
from harbor.agent.host import Host
from harbor.agent.mdns import Avahi
from harbor.agent.preferences import PreferenceStore
from harbor.agent.proxy import ProxyConfig
from harbor.agent.public import PublicAccess
from harbor.agent.routing import Router
from harbor.agent.slices import DiskLimit, Memory, Slices
from harbor.agent.stats import CgroupStats
from harbor.agent.stream import Stream, StreamLimiter
from harbor.core.errors import Conflict, Invalid, NotFound, Unavailable
from harbor.core.settings import Settings
from harbor.core.validation import (
    NAME_PATTERN,
    SeedFile,
    validate_compose_text,
    validate_env,
    validate_files,
    validate_name,
    validate_owner,
    validate_proxy,
    validate_source,
)


@dataclass(frozen=True)
class DeployRequest:
    name: str
    compose: str
    env: dict[str, str]
    memory_mb: int
    cpus: float
    subdomain: str | None = None
    proxy: dict | None = None
    files: list | None = None
    source: dict | None = None
    data_owner: dict | None = None
    gpu: bool = False


@dataclass
class Plan:
    """A checked deploy: everything needed to write the app, nothing written yet."""

    env: dict[str, str]
    compose_text: str
    compose: dict
    ports: list[int]
    route: dict = field(default_factory=dict)
    seeds: list[SeedFile] = field(default_factory=list)
    owner: tuple[int, int] | None = None
    source: dict = field(default_factory=lambda: {"source": "custom"})


class Harbor:
    """Host-level entry point: `Harbor(settings).deployment("whoami")`."""

    def __init__(
        self,
        settings: Settings,
        docker: Docker | None = None,
        host: Host | None = None,
        slices: Slices | None = None,
        router: Router | None = None,
        stats: CgroupStats | None = None,
    ):
        self.settings = settings
        self.apps_dir = Path(settings.agent.apps_dir)
        self.docker = docker or Docker(settings.agent.docker)
        self.host = host or Host()
        self.slices = slices or Slices(settings.agent.systemd_dir, settings.agent.use_slices)
        self.budget = ResourceBudget(self.host, settings.budget)
        self.router = router or Router(
            PreferenceStore(settings.routing.preferences_path),
            ProxyConfig(settings.routing),
            Avahi(settings.routing.avahi_publish),
            self.host,
            settings.routing.www_dir,
            settings.routing.web_port,
            Certificates(settings.routing),
            settings.routing.desktop_domain,
        )
        self.public = PublicAccess(self)
        self.hardware = Hardware(self.host, self.budget, settings.hardware)
        self.backups = Backups(self, settings.agent.backups_dir, _get_group_id(settings.agent.web_user))
        self.desktop_apps = DesktopApps(settings.desktop, self.slices)
        self.stats = stats or CgroupStats()
        self.streams = StreamLimiter()
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # Budget, port and subdomain checks must not interleave between two deploys.
        self._admission = threading.Lock()

    def deployment(self, name: str) -> Deployment:
        return Deployment(self.apps_dir, validate_name(name), self.docker)

    def get_existing_deployment(self, name: str) -> Deployment:
        deployment = self.deployment(name)
        if not deployment.exists:
            raise NotFound(f"No app named {name}.")
        return deployment

    def get_deployments(self) -> list[Deployment]:
        if not self.apps_dir.exists():
            return []
        candidates = (
            Deployment(self.apps_dir, path.name, self.docker)
            for path in sorted(self.apps_dir.iterdir())
            if NAME_PATTERN.match(path.name)
        )
        return [deployment for deployment in candidates if deployment.exists]

    def get_status(self, deployment: Deployment, detail: bool = False) -> dict:
        status = deployment.get_status(detail)
        status["url"] = self.router.get_url(deployment.config)
        status["desktop_url"] = self.router.get_desktop_url(deployment.config)
        return status

    def get_info(self) -> dict:
        return {
            "agent_version": __version__,
            "cgroup_version": self.host.cgroup_version,
            "slices": self.slices.enabled,
            "nginx": self.router.proxy.is_available,
            "mdns": self.router.avahi.is_available,
            **self.docker.get_info(),
        }

    def get_settings(self) -> dict:
        return {
            **self.router.preferences.get().to_dict(),
            "lan_ip": self.host.lan_ip,
            "nginx": self.router.proxy.is_available,
            "mdns": self.router.avahi.is_available,
            "dashboard_url": self.router.get_dashboard_url(),
            # How an app label becomes its LAN hostname, for callers that render config before deploying.
            "hostname_pattern": self.router.preferences.get().get_lan_hostname("{label}"),
            "certbot": self.router.certificates.is_available,
            "dashboard_certificate": self.public.get_dashboard_status(),
        }

    def update_settings(self, changes: dict) -> dict:
        """Save the owner's settings, then rebuild every route so hostnames follow them."""
        if "base_domain" in changes:
            self.public.check_base_domain(str(changes["base_domain"]).lower())
        if "backup_nightly" in changes and changes["backup_nightly"] != self.router.preferences.get().backup_nightly:
            self.backups.set_nightly(changes["backup_nightly"] is True)
        self.router.preferences.update(changes)
        errors = self.router.sync(self.get_deployments())
        if {"base_domain", "letsencrypt_email", "dashboard_public"} & set(changes):
            self.public.refresh()
        return {**self.get_settings(), "errors": errors}

    def get_budget(self) -> dict:
        return self.budget.to_dict(self.get_allocated_mb(), self.stats.harbor_used_mb)

    def get_stats(self, name: str | None = None) -> list[dict]:
        deployments = [self.get_existing_deployment(name)] if name else self.get_deployments()
        return [self.stats.get_app(deployment.name) for deployment in deployments]

    def get_container_stats(self, name: str) -> list[dict]:
        deployment = self.get_existing_deployment(name)
        containers = [row["container"] for row in deployment.get_status()["containers"] if row["container"]]
        return [
            {
                "container": row.get("Name", ""),
                "cpu_percent": row.get("CPUPerc", ""),
                "memory": row.get("MemUsage", ""),
                "network": row.get("NetIO", ""),
                "block": row.get("BlockIO", ""),
            }
            for row in self.docker.get_container_stats(containers)
        ]

    def get_logs(self, name: str, service: str | None, tail: int, follow: bool) -> dict | Stream:
        deployment = self.get_existing_deployment(name)
        if service and service not in deployment.services:
            raise Invalid("invalid_service", f"{name} has no service named {service}.")
        if not follow:
            return {"lines": self.docker.get_logs(deployment.project, deployment.path, service, tail)}
        self.streams.acquire()
        return Stream(
            lambda: self.docker.open_logs(deployment.project, deployment.path, service, tail), self.streams
        )

    def update(self, name: str) -> dict:
        """Pull newer images and recreate changed containers, on the same worker and lock as deploy."""
        deployment = self.get_existing_deployment(name)
        lock = self.acquire(deployment.name)
        deployment.set_status("deploying")
        status = self.get_status(deployment)
        threading.Thread(
            target=self._finish_deploy, args=(deployment, lock, "always"), daemon=True
        ).start()
        return status

    def set_gpu(self, name: str, enabled: bool) -> dict:
        """Give the app's main service the iGPU, or take it away, then recreate the app on the deploy worker."""
        deployment = self.get_existing_deployment(name)
        lock = self.acquire(deployment.name)
        try:
            config = deployment.config
            compose = remove_gpu(deployment.read_compose())
            if enabled:
                compose = self.hardware.add_gpu(compose, self._get_gpu_services(compose, config.get("proxy_service")))
            deployment.write_compose(compose)
            config.update(gpu=enabled, status="deploying", error="")
            deployment.save_config(config)
            status = self.get_status(deployment)
        except BaseException:
            lock.release()
            raise
        threading.Thread(target=self._finish_deploy, args=(deployment, lock), daemon=True).start()
        return status

    def get_allocated_mb(self) -> int:
        return sum(item.config["memory_mb"] for item in self.get_deployments())

    def prepare(self) -> None:
        """Run once at agent start: cap all apps together, fail unfinished deploys, rebuild routes."""
        self.apps_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.apply_limits()
        self.backups.restore_nightly()
        for deployment in self.get_deployments():
            # An OS update on a Frappe Box replaces /etc, and the app limits with it.
            self.slices.write_app(deployment.name, deployment.config["memory_mb"], deployment.config["cpus"])
            if deployment.config["status"] == "deploying":
                deployment.set_status("error", "The agent restarted before the deploy finished.")
        if self.router.proxy.is_available:
            self.router.write_pages()
            self.router.certificates.install_renew_hook()
        self.router.sync(self.get_deployments())

    def apply_limits(self) -> None:
        """Cap all apps together. Also after zram is switched on or off, which changes what they may swap."""
        disk = DiskLimit(str(self.apps_dir), self.settings.budget.disk_mb_per_second)
        memory = Memory(self.budget.harbor_mb, self.budget.harbor_swap_mb)
        self.slices.ensure_root(memory, self.budget.harbor_cpus, disk)

    def validate(self, request: DeployRequest) -> dict:
        """Dry run: every check a deploy makes, without writing anything."""
        plan = self._plan(self.deployment(request.name), request)
        return {"services": ComposeGuard.get_services(plan.compose), "ports": plan.ports}

    def deploy(self, request: DeployRequest) -> dict:
        deployment = self.deployment(request.name)
        self._check_new(deployment)
        lock = self.acquire(deployment.name)
        try:
            with self._admission:
                self._commit(deployment, request, self._plan(deployment, request))
        except BaseException:
            lock.release()
            raise
        status = self.get_status(deployment)
        threading.Thread(target=self._finish_deploy, args=(deployment, lock), daemon=True).start()
        return status

    def remove(self, name: str, delete_data: bool) -> dict:
        deployment = self.get_existing_deployment(name)
        self.run_locked(deployment.name, lambda: deployment.remove(delete_data))
        self.router.remove(deployment.name)
        self.router.certificates.delete(deployment.name)
        self.router.publish_mdns(self.get_deployments())
        self.slices.remove_app(deployment.name)
        return {"name": deployment.name, "removed": True}

    def run_locked(self, name: str, action) -> object:
        lock = self.acquire(name)
        try:
            return action()
        finally:
            lock.release()

    def acquire(self, name: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.setdefault(name, threading.Lock())
        if not lock.acquire(blocking=False):
            raise Conflict("deployment_busy", f"{name} is busy with another action. Try again shortly.")
        return lock

    def _check_new(self, deployment: Deployment) -> None:
        if deployment.exists:
            raise Conflict("name_taken", f"An app named {deployment.name} already exists.")

    def _plan(self, deployment: Deployment, request: DeployRequest) -> Plan:
        self._check_new(deployment)
        env = validate_env(request.env)
        compose_text = validate_compose_text(request.compose)
        self.budget.check(request.memory_mb, request.cpus, self.stats.harbor_used_mb)
        resolved = self.docker.resolve(
            deployment.project, deployment.path, compose_text, env, self._parse_user
        )
        guard = ComposeGuard(deployment.data_dir, self.router.preferences.get().storage_roots)
        plan = Plan(env, compose_text, resolved, guard.check(resolved))
        plan.seeds = validate_files(request.files) if request.files else []
        if request.source:
            plan.source = validate_source(request.source)
        if request.data_owner:
            plan.owner = validate_owner(request.data_owner)
        if request.subdomain or request.proxy:
            self._plan_route(plan, guard, deployment.name, request)
        self._check_ports(plan.ports, deployment.name)
        return plan

    def _plan_route(self, plan: Plan, guard: ComposeGuard, name: str, request: DeployRequest) -> None:
        if not (request.subdomain and request.proxy):
            raise Invalid("invalid_proxy", "Give both a subdomain and the service port it opens, or neither.")
        subdomain = validate_name(request.subdomain)
        proxy = validate_proxy(request.proxy)
        self.router.check_available(subdomain, name, self.get_deployments())
        upstream_port = self._allocate_upstream_port(set(plan.ports))
        plan.compose = guard.bind_upstream(plan.compose, proxy, upstream_port)
        plan.ports = [port for port in guard.get_published_ports(plan.compose) if port != upstream_port]
        plan.route = {
            "subdomain": subdomain,
            "proxy_service": proxy["service"],
            "proxy_port": proxy["port"],
            "max_body_mb": proxy["max_body_mb"],
            "upstream_port": upstream_port,
        }

    def _commit(self, deployment: Deployment, request: DeployRequest, plan: Plan) -> None:
        slice_name = self.slices.write_app(deployment.name, request.memory_mb, request.cpus)
        guarded = ComposeGuard(deployment.data_dir).apply_limits(
            plan.compose, deployment.project, Limits(request.memory_mb, request.cpus, slice_name)
        )
        gpu_services = self._get_gpu_services(guarded, plan.route.get("proxy_service")) if request.gpu else []
        if gpu_services:
            guarded = self.hardware.add_gpu(guarded, gpu_services)
        config = {
            "name": deployment.name,
            **plan.source,
            "status": "deploying",
            "error": "",
            "memory_mb": request.memory_mb,
            "cpus": request.cpus,
            "ports": plan.ports,
            "gpu": bool(gpu_services),
            **plan.route,
            "created_at": now(),
        }
        try:
            if plan.route:
                self.router.apply(config)
            deployment.write(plan.compose_text, plan.env, guarded, config)
            deployment.prepare_data(plan.seeds, guarded, plan.owner)
        except BaseException:
            deployment.discard()
            if plan.route:
                self.router.remove(deployment.name)
            self.slices.remove_app(deployment.name)
            raise
        if plan.route:
            self.router.publish_mdns(self.get_deployments())

    def _finish_deploy(self, deployment: Deployment, lock: threading.Lock, pull: str = "missing") -> None:
        try:
            deployment.up(pull)
        except Exception as error:
            deployment.set_status("error", f"Deploy failed: {error}")
        finally:
            lock.release()

    @staticmethod
    def _get_gpu_services(compose: dict, proxy_service: str | None) -> list[str]:
        """The service nginx forwards to, or the only service; otherwise it's ambiguous."""
        services = list(compose.get("services", {}))
        if proxy_service:
            return [proxy_service]
        if len(services) == 1:
            return services
        raise Invalid("gpu_ambiguous", "Give the app a hostname first, so Harbor knows which service gets the GPU.")

    def _get_taken_ports(self, name: str | None = None) -> dict[int, str]:
        """Host ports held by other apps, including their loopback upstream ports."""
        taken = {}
        for item in self.get_deployments():
            if item.name == name:
                continue
            config = item.config
            for port in [*config.get("ports", []), config.get("upstream_port", 0)]:
                if port:
                    taken[port] = item.name
        return taken

    def _check_ports(self, ports: list[int], name: str) -> None:
        taken_by_apps = self._get_taken_ports(name)
        listening = self.host.listening_ports
        for port in ports:
            if not 1 <= port <= 65535 or self.settings.ports.is_reserved(port):
                raise Invalid("port_reserved", f"Port {port} is reserved for the system, Pilot or Frappe.")
            if port in taken_by_apps:
                raise Conflict("port_taken", f"Port {port} is already used by {taken_by_apps[port]}.")
            if port in listening:
                raise Conflict("port_taken", f"Port {port} is already in use on this server.")

    def _allocate_upstream_port(self, exclude: set[int]) -> int:
        """The lowest free loopback port in the upstream range."""
        taken = exclude | set(self._get_taken_ports()) | self.host.listening_ports
        low, high = self.settings.routing.upstream_ports
        for port in range(low, high + 1):
            if port not in taken and not self.settings.ports.is_reserved(port):
                return port
        raise Unavailable("no_free_port", f"Every port from {low} to {high} is in use.")

    @property
    def _parse_user(self) -> str | None:
        """Compose files are parsed as the web user, never as root."""
        return self.settings.agent.web_user if os.geteuid() == 0 else None


def _get_group_id(user: str) -> int | None:
    try:
        return pwd.getpwnam(user).pw_gid
    except KeyError:
        return None

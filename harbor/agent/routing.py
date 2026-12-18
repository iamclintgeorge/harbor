from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from harbor.agent.certificates import Certificates
from harbor.agent.deployment import Deployment
from harbor.agent.mdns import Avahi
from harbor.agent.preferences import PreferenceStore
from harbor.agent.proxy import TEMPLATES, UI_FILE, UNKNOWN_HOST_FILE, Hostnames, ProxyConfig
from harbor.core.errors import Conflict, HarborError, Invalid

log = logging.getLogger("harbor.agent")
UI_LABEL = "harbor"
UI_NAME = "ui"
STOPPED_PAGE = "__harbor/stopped.html"


class Router:
    """Hostnames for apps and the dashboard: one nginx vhost each, a .local name, and public names.

    Every route is derived from the deployments' harbor.toml, the preferences and the certificates
    on disk, so a sync can always rebuild all of them.
    """

    def __init__(
        self,
        preferences: PreferenceStore,
        proxy: ProxyConfig,
        avahi: Avahi,
        host,
        www_dir: str,
        web_port: int,
        certificates: Certificates,
        desktop_domain: str = "",
    ):
        self.preferences = preferences
        self.proxy = proxy
        self.avahi = avahi
        self.host = host
        self.www_dir = Path(www_dir)
        self.web_port = web_port
        self.certificates = certificates
        self.desktop_domain = desktop_domain

    def get_hostnames(self, label: str) -> list[str]:
        """The LAN name for a label, if LAN names are on."""
        lan = self.preferences.get().get_lan_hostname(label)
        return [lan] if lan else []

    def get_names(self, label: str, public: bool, cert_name: str) -> Hostnames:
        public_name = self.preferences.get().get_public_hostname(label) if public else None
        public_names = [public_name] if public_name else []
        certificate = self.certificates.get_paths_for(cert_name, public_names) if public_names else None
        return Hostnames(self.get_hostnames(label), public_names, certificate)

    def get_app_names(self, config: dict) -> Hostnames:
        if not config.get("subdomain"):
            return Hostnames([], [])
        names = self.get_names(config["subdomain"], config.get("public", False), config["name"])
        return replace(names, desktop=self.get_desktop_hostnames(config["name"]))

    def get_desktop_hostnames(self, name: str) -> tuple[str, ...]:
        """By app name, not subdomain: apps that only publish a port have no subdomain."""
        return (f"{name}.{self.desktop_domain}",) if self.desktop_domain else ()

    def get_ui_names(self) -> Hostnames:
        return self.get_names(UI_LABEL, self.preferences.get().dashboard_public, UI_NAME)

    def get_url(self, config: dict) -> str | None:
        return _best_url(self.get_app_names(config))

    def get_desktop_url(self, config: dict) -> str | None:
        """Where a browser on this server's own screen opens the app. Without nginx it goes straight to
        the port, which that browser can reach even when it is bound to loopback."""
        hostnames = self.get_desktop_hostnames(config["name"])
        if not hostnames:
            return None
        if config.get("subdomain"):
            port = None if self.proxy.is_available else config["upstream_port"]
        elif config.get("ports"):
            port = config["ports"][0]
        else:
            return None
        return f"http://{hostnames[0]}/" if port is None else f"http://{hostnames[0]}:{port}/"

    def get_dashboard_url(self) -> str | None:
        """Through nginx when it is installed, otherwise the .local name on harbor-web's own port."""
        names = self.get_ui_names()
        if self.proxy.is_available:
            return _best_url(names)
        return f"http://{names.lan[0]}:{self.web_port}" if names.lan else None

    def check_available(self, subdomain: str, name: str, deployments: list[Deployment], public: bool = False) -> None:
        for deployment in deployments:
            if deployment.name != name and deployment.config.get("subdomain") == subdomain:
                raise Conflict("subdomain_taken", f"{deployment.name} already uses the subdomain {subdomain}.")
        hostnames = self.get_names(subdomain, public, name).all
        if not hostnames:
            raise Invalid("no_hostname", "Turn on LAN names in Settings before giving an app a subdomain.")
        self.check_foreign([*hostnames, *self.get_desktop_hostnames(name)])

    def check_foreign(self, hostnames: list[str]) -> None:
        self.proxy.require_available()
        taken = set(hostnames) & self.proxy.get_foreign_hostnames()
        if taken:
            raise Conflict("hostname_taken", f"{', '.join(sorted(taken))} is already served by another site.")

    def apply(self, config: dict) -> None:
        stem = f"harbor-{config['name']}"
        names = self.get_app_names(config)
        if not names.all:
            self.proxy.remove(stem)
            return
        content = self.proxy.render_app(config["name"], names, config["upstream_port"], config.get("max_body_mb", 1024))
        self.proxy.apply(stem, content)

    def remove(self, name: str) -> None:
        self.proxy.remove(f"harbor-{name}")

    def sync(self, deployments: list[Deployment]) -> list[str]:
        """Rebuild every route. Returns the errors instead of stopping at the first one."""
        errors = []
        if self.proxy.is_available:
            actions = (self.apply_unknown_host, self.apply_ui)
            for action in (*actions, *(lambda item=item: self.apply(item.config) for item in deployments)):
                try:
                    action()
                except HarborError as error:
                    log.error("route sync: %s", error.message)
                    errors.append(error.message)
        self.publish_mdns(deployments)
        return errors

    def publish_mdns(self, deployments: list[Deployment]) -> None:
        labels = [UI_LABEL] + [item.config["subdomain"] for item in deployments if item.config.get("subdomain")]
        hostnames = [hostname for label in labels for hostname in self.get_hostnames(label)]
        self.avahi.publish(self.host.lan_ip, hostnames)

    def write_pages(self) -> None:
        """nginx (www-data) reads these, and the agent's UMask=0077 would hide them, so modes are explicit."""
        page = self.www_dir / STOPPED_PAGE
        acme = self.www_dir / "acme"
        for directory in (self.www_dir, page.parent, acme):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o755)
        page.write_text((TEMPLATES / "stopped.html").read_text())
        page.chmod(0o644)

    def apply_unknown_host(self) -> None:
        self.proxy.apply(UNKNOWN_HOST_FILE, self.proxy.render_unknown_host())

    def apply_ui(self) -> None:
        names = self.get_ui_names()
        if names.all:
            self.proxy.apply(UI_FILE, self.proxy.render_ui(names))
        else:
            self.proxy.remove(UI_FILE)


def _best_url(names: Hostnames) -> str | None:
    """HTTPS on the public name once it has a certificate, else the LAN name, else the public name."""
    if names.certificate:
        return f"https://{names.public[0]}"
    if names.lan:
        return f"http://{names.lan[0]}"
    return f"http://{names.public[0]}" if names.public else None

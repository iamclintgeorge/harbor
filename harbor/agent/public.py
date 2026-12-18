from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from harbor.agent.routing import UI_LABEL, UI_NAME
from harbor.core.errors import HarborError, Invalid

if TYPE_CHECKING:
    from harbor.agent.harbor import Harbor

log = logging.getLogger("harbor.agent")


class PublicAccess:
    """Puts an app, or the dashboard, on the owner's public domain and gets it a certificate.

    Turning it on serves the public name over HTTP at once (so Let's Encrypt can reach the
    challenge), then certbot runs on a worker; once the certificate exists the vhost moves to HTTPS.
    """

    def __init__(self, harbor: Harbor):
        self.harbor = harbor
        self.router = harbor.router
        self.certificates = harbor.router.certificates

    def set_app(self, name: str, public: bool) -> dict:
        deployment = self.harbor.get_existing_deployment(name)
        config = deployment.config
        if public:
            if not config.get("subdomain"):
                raise Invalid("needs_hostname", "Give the app a subdomain before putting it on your domain.")
            self._check_ready(config["subdomain"], deployment.name)
        lock = self.harbor.acquire(deployment.name)
        try:
            config["public"] = public
            deployment.save_config(config)
            self.router.apply(config)
        except BaseException:
            lock.release()
            raise
        if not public:
            self.certificates.delete(deployment.name)
            lock.release()
            return self.get_app_status(name)
        self.certificates.set_state(deployment.name, "issuing")
        status = self.get_app_status(name)
        self._spawn(deployment.name, lambda: self.router.apply(deployment.config), lock)
        return status

    def get_app_status(self, name: str) -> dict:
        deployment = self.harbor.get_existing_deployment(name)
        names = self.router.get_app_names(deployment.config)
        return {
            "name": deployment.name,
            "public": deployment.config.get("public", False),
            "hostnames": names.public,
            "url": self.router.get_url(deployment.config),
            **self.certificates.get_status(deployment.name),
        }

    def get_dashboard_status(self) -> dict:
        names = self.router.get_ui_names()
        return {"hostnames": names.public, **self.certificates.get_status(UI_NAME)}

    def refresh(self) -> None:
        """After the domain or email changes: issue certificates for every public name that lacks one."""
        preferences = self.router.preferences.get()
        if not preferences.base_domain or not preferences.letsencrypt_email:
            return
        for deployment in self.harbor.get_deployments():
            names = self.router.get_app_names(deployment.config)
            if names.public and names.certificate is None:
                self._issue_in_background(deployment.name, lambda item=deployment: self.router.apply(item.config))
        names = self.router.get_ui_names()
        if names.public and names.certificate is None:
            self._issue_in_background(UI_NAME, self.router.apply_ui)

    def check_base_domain(self, base_domain: str) -> None:
        if base_domain and self.router.proxy.is_available:
            foreign = self.router.proxy.get_foreign_hostnames()
            if base_domain in foreign:
                raise Invalid("hostname_taken", f"{base_domain} is already served by another site, such as Pilot.")

    def _check_ready(self, label: str, name: str) -> None:
        preferences = self.router.preferences.get()
        if not preferences.base_domain or not preferences.letsencrypt_email:
            raise Invalid("no_base_domain", "Set your domain and a Let's Encrypt email in Settings first.")
        names = self.router.get_names(label, True, name)
        self.router.check_foreign(names.public)
        self.certificates.check_dns(names.public)

    def _issue_in_background(self, cert_name: str, reapply) -> None:
        self.certificates.set_state(cert_name, "issuing")
        self._spawn(cert_name, reapply, None)

    def _spawn(self, cert_name: str, reapply, lock: threading.Lock | None) -> None:
        threading.Thread(target=self._issue, args=(cert_name, reapply, lock), daemon=True).start()

    def _issue(self, cert_name: str, reapply, lock: threading.Lock | None) -> None:
        try:
            label = self._label(cert_name)
            hostnames = self.router.get_names(label, True, cert_name).public
            self.certificates.issue(cert_name, hostnames, self.router.preferences.get().letsencrypt_email)
            # The vhost moves to HTTPS before the status says so.
            reapply()
            self.certificates.set_state(cert_name, "valid")
        except HarborError as error:
            log.error("certificate for %s: %s", cert_name, error.message)
            self.certificates.set_state(cert_name, "error", error.message)
        except Exception as error:
            log.exception("certificate for %s failed", cert_name)
            self.certificates.set_state(cert_name, "error", str(error))
        finally:
            if lock is not None:
                lock.release()

    def _label(self, cert_name: str) -> str:
        if cert_name == UI_NAME:
            return UI_LABEL
        return self.harbor.get_existing_deployment(cert_name).config["subdomain"]

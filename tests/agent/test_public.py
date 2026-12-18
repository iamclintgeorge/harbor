from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from harbor.agent.certificates import Certificates
from harbor.agent.proxy import Hostnames
from harbor.core.errors import HarborError
from tests.agent.test_routing import conf, deploy
from tests.conftest import wait_until_settled

DOMAIN = {"base_domain": "apps.example.com", "letsencrypt_email": "owner@example.com"}


def wait_for_certificate(harbor, name="whoami", timeout=5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = harbor.public.get_app_status(name)
        if status["state"] != "issuing" and _is_unlocked(harbor, name):
            return status
        time.sleep(0.01)
    raise AssertionError("still issuing")


def _is_unlocked(harbor, name):
    try:
        harbor.acquire(name).release()
    except HarborError:
        return False
    return True


@pytest.fixture
def routed(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    return harbor


def test_tls_vhost_keeps_lan_on_http_and_redirects_public_names(router):
    names = Hostnames(["whoami-box.local"], ["whoami.apps.example.com"], ("/le/full.pem", "/le/key.pem"))
    text = router.proxy.render_app("whoami", names, 20000, 100)
    lan, redirect, https = text.split("server {")[1:]
    assert "server_name whoami-box.local;" in lan and "proxy_pass http://127.0.0.1:20000;" in lan
    assert "server_name whoami.apps.example.com;" in redirect
    assert "return 301 https://$host$request_uri;" in redirect and "acme-challenge" in redirect
    assert "listen 443 ssl;" in https and "ssl_certificate /le/full.pem;" in https
    assert "ssl_certificate_key /le/key.pem;" in https and "proxy_pass http://127.0.0.1:20000;" in https


def test_without_a_certificate_every_name_is_plain_http(router):
    text = router.proxy.render_app("whoami", Hostnames(["a.local"], ["a.example.com"]), 20000, 100)
    assert text.count("server {") == 1 and "server_name a.local a.example.com;" in text
    assert "location ^~ /.well-known/acme-challenge/" in text and "443" not in text


def test_going_public_issues_a_certificate_then_serves_https(routed, settings, runner):
    routed.update_settings(DOMAIN)
    status = routed.public.set_app("whoami", True)
    assert status["state"] == "issuing" and status["hostnames"] == ["whoami.apps.example.com"]
    status = wait_for_certificate(routed)
    assert status["state"] == "valid" and status["expires_at"] == "2027-03-04T12:00:00+00:00"
    assert status["url"] == "https://whoami.apps.example.com"
    certonly = next(argv for argv in runner.calls if "certonly" in argv)
    assert certonly[certonly.index("--webroot-path") + 1] == str(Path(settings.routing.www_dir) / "acme")
    assert certonly[certonly.index("--cert-name") + 1] == "harbor-whoami"
    assert "--non-interactive" in certonly and certonly[-2:] == ["-d", "whoami.apps.example.com"]
    vhost = conf(settings, "harbor-whoami").read_text()
    assert "listen 443 ssl;" in vhost and "server_name whoami.box.local;" in vhost
    assert routed.deployment("whoami").config["public"] is True


def test_certbot_failure_is_reported_and_the_vhost_stays_http(routed, settings, runner):
    routed.update_settings(DOMAIN)
    runner.failing = {"certbot-certonly"}
    routed.public.set_app("whoami", True)
    status = wait_for_certificate(routed)
    assert status["state"] == "error" and "certbot could not get a certificate" in status["error"]
    vhost = conf(settings, "harbor-whoami").read_text()
    assert "443" not in vhost and "whoami.apps.example.com" in vhost


def test_dns_must_resolve_first(routed, settings, runner):
    routed.update_settings(DOMAIN)

    def no_dns(host, port):
        raise OSError("no such host")

    routed.router.certificates.resolve = no_dns
    with pytest.raises(HarborError, match="doesn't resolve yet") as error:
        routed.public.set_app("whoami", True)
    assert error.value.code == "dns_not_ready"
    assert routed.deployment("whoami").config.get("public", False) is False


def test_public_needs_a_domain_and_a_subdomain(routed, runner, harbor):
    with pytest.raises(HarborError, match="Set your domain"):
        routed.public.set_app("whoami", True)
    harbor.docker.runner.resolved["services"]["whoami"]["ports"] = []
    deploy(harbor, name="plain", subdomain=None, proxy=None)
    wait_until_settled(harbor, "plain")
    with pytest.raises(HarborError, match="subdomain"):
        harbor.public.set_app("plain", True)


def test_going_private_deletes_the_certificate(routed, settings, runner):
    routed.update_settings(DOMAIN)
    routed.public.set_app("whoami", True)
    wait_for_certificate(routed)
    status = routed.public.set_app("whoami", False)
    assert status["public"] is False and status["url"] == "http://whoami.box.local"
    assert "certbot-delete" in runner.commands()
    assert "443" not in conf(settings, "harbor-whoami").read_text()


def test_removing_an_app_deletes_its_certificate(routed, runner):
    routed.update_settings(DOMAIN)
    routed.public.set_app("whoami", True)
    wait_for_certificate(routed)
    routed.remove("whoami", delete_data=False)
    assert "certbot-delete" in runner.commands()


def test_a_domain_change_drops_the_old_certificate_and_issues_a_new_one(routed, settings, runner):
    routed.update_settings(DOMAIN)
    routed.public.set_app("whoami", True)
    wait_for_certificate(routed)
    routed.update_settings({"base_domain": "home.example.org"})
    wait_for_certificate(routed)
    assert runner.issued["harbor-whoami"] == ["whoami.home.example.org"]
    assert "server_name whoami.home.example.org;" in conf(settings, "harbor-whoami").read_text()


def test_names_pilot_already_serves_are_refused(routed):
    with pytest.raises(HarborError, match="already served"):
        routed.update_settings({"base_domain": "shop.example.com"})
    routed.update_settings({"base_domain": "example.com", "letsencrypt_email": "owner@example.com"})
    routed.docker.runner.resolved["services"]["whoami"]["ports"] = []
    deploy(routed, name="shop", subdomain="shop")
    wait_until_settled(routed, "shop")
    with pytest.raises(HarborError, match=r"shop\.example\.com is already served"):
        routed.public.set_app("shop", True)


def test_dashboard_can_go_public(routed, settings):
    routed.update_settings({**DOMAIN, "dashboard_public": True})
    deadline = time.monotonic() + 5
    while routed.public.get_dashboard_status()["state"] == "issuing" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert routed.get_settings()["dashboard_url"] == "https://harbor.apps.example.com"
    assert "listen 443 ssl;" in conf(settings, "harbor-ui").read_text()


def test_ui_is_a_reserved_app_name(harbor):
    with pytest.raises(HarborError, match="reserved"):
        harbor.deployment("ui")


def test_bad_domain_settings(harbor):
    with pytest.raises(HarborError, match="two parts"):
        harbor.update_settings({"base_domain": "localhost"})
    with pytest.raises(HarborError, match="valid email"):
        harbor.update_settings({"letsencrypt_email": "nope"})


def write_hook(tmp_path, lock_path: Path, nginx_exit: int) -> tuple[Path, Path]:
    calls = tmp_path / "calls"
    nginx = tmp_path / "fake-nginx"
    nginx.write_text(f'#!/bin/sh\necho "$@" >> {calls}\nexit {nginx_exit}\n')
    nginx.chmod(0o755)
    (tmp_path / "letsencrypt/renewal-hooks/deploy").mkdir(parents=True)
    settings_like = type("S", (), {})()
    for key, value in {
        "certbot": __file__,
        "letsencrypt_dir": str(tmp_path / "letsencrypt"),
        "nginx_lock_path": str(lock_path),
        "nginx": str(nginx),
        "www_dir": str(tmp_path / "www"),
        "openssl": "openssl",
    }.items():
        setattr(settings_like, key, value)
    Certificates(settings_like).install_renew_hook()
    return tmp_path / "letsencrypt/renewal-hooks/deploy/harbor-reload-nginx", calls


def test_renew_hook_ignores_other_certificates_and_never_creates_the_lock(tmp_path):
    lock = tmp_path / "missing.lock"
    hook, calls = write_hook(tmp_path, lock, nginx_exit=1)
    assert os.access(hook, os.X_OK)
    env = {**os.environ, "RENEWED_LINEAGE": "/etc/letsencrypt/live/erp.example.com"}
    assert subprocess.run([str(hook)], env=env, check=False).returncode == 0
    assert not calls.exists()
    env["RENEWED_LINEAGE"] = "/etc/letsencrypt/live/harbor-whoami"
    # nginx -t fails, so the hook stops before reloading.
    assert subprocess.run([str(hook)], env=env, check=False).returncode == 1
    assert calls.read_text() == "-t\n" and not lock.exists()

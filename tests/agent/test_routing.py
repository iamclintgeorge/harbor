from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from harbor.agent.harbor import DeployRequest
from harbor.agent.mdns import Avahi
from harbor.agent.preferences import PreferenceStore
from harbor.agent.proxy import Hostnames, parse_foreign_hostnames
from harbor.core.errors import HarborError
from tests.conftest import PILOT_NGINX_DUMP, FakeProcess, wait_until_settled

COMPOSE = "services:\n  whoami:\n    image: traefik/whoami\n    ports: ['8081:80']\n"
PROXY = {"service": "whoami", "port": 80}


def deploy(harbor, name="whoami", subdomain="whoami", proxy=PROXY, **overrides):
    request = DeployRequest(
        name=name, compose=COMPOSE, env={}, memory_mb=256, cpus=1.0, subdomain=subdomain, proxy=proxy
    )
    for key, value in overrides.items():
        object.__setattr__(request, key, value)
    return harbor.deploy(request)


def conf(settings, stem):
    return Path(settings.routing.nginx_conf_dir) / f"{stem}.conf"


def published(harbor):
    return harbor.router.avahi.published


def test_vhost_render(router):
    text = router.proxy.render_app("whoami", Hostnames(["whoami.box.local"], []), 20000, 50)
    assert "server_name whoami.box.local;" in text
    assert "proxy_pass http://127.0.0.1:20000;" in text
    assert "client_max_body_size 50m;" in text
    assert 'proxy_set_header Connection "upgrade";' in text
    assert "error_page 502 503 504 /__harbor/stopped.html;" in text
    assert "{{" not in text


def test_routed_deploy_binds_loopback_and_writes_vhost_and_mdns(harbor, settings, runner):
    status = deploy(harbor)
    assert status["url"] == "http://whoami.box.local"
    wait_until_settled(harbor, "whoami")
    path = harbor.apps_dir / "whoami"
    ports = json.loads((path / "docker-compose.json").read_text())["services"]["whoami"]["ports"]
    assert ports == [{"target": 80, "published": "20000", "host_ip": "127.0.0.1", "protocol": "tcp"}]
    config = tomllib.loads((path / "harbor.toml").read_text())
    assert config["upstream_port"] == 20000 and config["ports"] == [] and config["subdomain"] == "whoami"
    assert "proxy_pass http://127.0.0.1:20000;" in conf(settings, "harbor-whoami").read_text()
    assert published(harbor) == {"harbor.box.local": "192.168.1.20", "whoami.box.local": "192.168.1.20"}
    assert {"nginx-t", "systemctl-reload-or-restart"} <= set(runner.commands())


def test_second_app_gets_the_next_upstream_port(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.docker.runner.resolved["services"]["whoami"]["ports"] = []
    deploy(harbor, name="second", subdomain="second")
    assert harbor.deployment("second").config["upstream_port"] == 20001


def test_subdomain_conflicts(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    with pytest.raises(HarborError, match="already uses the subdomain"):
        deploy(harbor, name="other")
    with pytest.raises(HarborError, match="already served") as error:
        deploy(harbor, name="erp", subdomain="erp")
    assert error.value.code == "hostname_taken"
    assert not (harbor.apps_dir / "erp").exists()


def test_subdomain_needs_a_proxy_target(harbor):
    with pytest.raises(HarborError, match="or neither"):
        deploy(harbor, proxy=None)
    with pytest.raises(HarborError, match="no service named"):
        deploy(harbor, proxy={"service": "web", "port": 80})


def test_failed_nginx_test_rolls_back_and_writes_no_app(harbor, settings, runner):
    runner.failing = {"nginx-t"}
    reloads = runner.commands().count("systemctl-reload-or-restart")
    with pytest.raises(HarborError) as error:
        deploy(harbor)
    assert error.value.code == "proxy_invalid"
    assert not conf(settings, "harbor-whoami").exists()
    assert not (harbor.apps_dir / "whoami").exists()
    assert runner.commands().count("systemctl-reload-or-restart") == reloads


def test_failed_nginx_test_restores_the_previous_file(router, settings, runner):
    router.proxy.apply("harbor-x", "old\n")
    runner.failing = {"nginx-t"}
    with pytest.raises(HarborError):
        router.proxy.apply("harbor-x", "new\n")
    assert conf(settings, "harbor-x").read_text() == "old\n"


def test_unchanged_vhost_does_not_reload(router, runner):
    router.proxy.apply("harbor-x", "same\n")
    count = runner.commands().count("systemctl-reload-or-restart")
    router.proxy.apply("harbor-x", "same\n")
    assert runner.commands().count("systemctl-reload-or-restart") == count


def test_missing_pilot_lock_is_never_created(router, settings):
    Path(settings.routing.nginx_lock_path).unlink()
    router.proxy.apply("harbor-x", "x\n")
    assert not Path(settings.routing.nginx_lock_path).exists()


def test_validate_only_lists_services_and_writes_nothing(harbor, settings):
    result = harbor.validate(DeployRequest("whoami", COMPOSE, {}, 256, 1.0))
    assert result == {"services": {"whoami": [80]}, "ports": [8081]}
    assert not (harbor.apps_dir / "whoami").exists()
    assert not conf(settings, "harbor-whoami").exists()


def test_remove_deletes_vhost_and_mdns_name(harbor, settings):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.remove("whoami", delete_data=False)
    assert not conf(settings, "harbor-whoami").exists()
    assert "whoami.box.local" not in published(harbor)


def test_settings_change_rewrites_routes(harbor, settings):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    result = harbor.update_settings({"lan_name": "home", "hostname_style": "flat"})
    assert result["errors"] == [] and result["dashboard_url"] == "http://harbor-home.local"
    assert "server_name whoami-home.local;" in conf(settings, "harbor-whoami").read_text()
    assert set(published(harbor)) == {"harbor-home.local", "whoami-home.local"}


def test_turning_lan_names_off_removes_vhosts(harbor, settings):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.update_settings({"lan_enabled": False})
    assert not conf(settings, "harbor-whoami").exists()
    assert not conf(settings, "harbor-ui").exists()
    with pytest.raises(HarborError, match="Turn on LAN names"):
        deploy(harbor, name="other", subdomain="other")


def test_bad_settings_are_refused(harbor):
    with pytest.raises(HarborError, match="lowercase"):
        harbor.update_settings({"lan_name": "Not Valid"})
    with pytest.raises(HarborError, match="hostname_style"):
        harbor.update_settings({"hostname_style": "wild"})


def test_without_nginx_a_subdomain_is_refused(harbor, settings):
    Path(settings.routing.nginx).unlink()
    with pytest.raises(HarborError, match="nginx is not installed"):
        deploy(harbor)
    assert harbor.get_settings()["dashboard_url"] == "http://harbor.box.local:7100"


def test_foreign_hostnames_come_from_non_harbor_files():
    assert parse_foreign_hostnames(PILOT_NGINX_DUMP) == {"erp.box.local", "shop.example.com"}


def test_avahi_publishes_without_reverse_record_and_follows_the_ip():
    avahi = Avahi(__file__, FakeProcess)
    avahi.publish("192.168.1.20", ["whoami-box.local"])
    first = avahi._processes["whoami-box.local"][1]
    assert first.argv == [__file__, "-a", "-R", "whoami-box.local", "192.168.1.20"]
    avahi.publish("192.168.1.20", ["whoami-box.local"])
    assert avahi._processes["whoami-box.local"][1] is first
    avahi.publish("192.168.1.21", ["whoami-box.local"])
    assert first.poll() is not None
    assert avahi.published == {"whoami-box.local": "192.168.1.21"}
    avahi._processes["whoami-box.local"][1].returncode = 1
    avahi.publish("192.168.1.21", ["whoami-box.local"])
    assert avahi.published == {"whoami-box.local": "192.168.1.21"}
    avahi.publish(None, ["whoami-box.local"])
    assert avahi.published == {}


def test_default_hostname_style_is_flat(tmp_path):
    preferences = PreferenceStore(tmp_path / "preferences.toml").get()
    assert preferences.get_lan_hostname("whoami") == f"whoami-{preferences.lan_name}.local"


def test_prepare_writes_the_dashboard_vhost_and_stopped_page(harbor, settings):
    assert "proxy_pass http://127.0.0.1:7100;" in conf(settings, "harbor-ui").read_text()
    assert (Path(settings.routing.www_dir) / "__harbor/stopped.html").exists()


def test_unknown_hosts_get_their_own_answer_without_claiming_the_default(harbor, settings):
    files = sorted(path.name for path in Path(settings.routing.nginx_conf_dir).glob("harbor-*.conf"))
    assert files[0] == "harbor-00-unknown.conf"
    content = conf(settings, "harbor-00-unknown").read_text()
    assert "return 404" in content
    assert "default_server" not in content


@pytest.fixture
def desktop(harbor):
    harbor.router.desktop_domain = "box.localhost"
    return harbor


def test_desktop_name_is_served_by_nginx_but_not_published(desktop, settings):
    deploy(desktop, name="notes", subdomain="my-notes")
    wait_until_settled(desktop, "notes")
    assert "server_name my-notes.box.local notes.box.localhost;" in conf(settings, "harbor-notes").read_text()
    status = desktop.get_status(desktop.deployment("notes"))
    assert status["desktop_url"] == "http://notes.box.localhost/"
    assert status["url"] == "http://my-notes.box.local"
    assert not any("localhost" in name for name in published(desktop))


def test_desktop_url_goes_to_the_port_without_nginx(desktop, settings):
    published_app = {"name": "firefox", "ports": [5800]}
    routed_app = {"name": "notes", "subdomain": "n", "upstream_port": 20000, "ports": [9000]}
    assert desktop.router.get_desktop_url(published_app) == "http://firefox.box.localhost:5800/"
    Path(settings.routing.nginx).unlink()
    assert desktop.router.get_desktop_url(routed_app) == "http://notes.box.localhost:20000/"
    assert desktop.router.get_desktop_url({"name": "worker", "ports": []}) is None


def test_desktop_name_taken_by_another_site_is_refused(desktop):
    desktop.router.desktop_domain = "example.com"
    with pytest.raises(HarborError, match=r"shop\.example\.com is already served"):
        deploy(desktop, name="shop", subdomain="my-shop")


def test_servers_without_a_desktop_have_no_desktop_url(harbor):
    assert harbor.router.get_desktop_url({"name": "firefox", "ports": [5800]}) is None


def test_desktop_name_stays_on_http_beside_a_certificate(router):
    names = Hostnames([], ["a.example.com"], ("/le/full.pem", "/le/key.pem"), ("a.box.localhost",))
    plain = router.proxy.render_app("a", names, 20000, 100).split("server {")[1]
    assert "server_name a.box.localhost;" in plain
    assert "proxy_pass" in plain

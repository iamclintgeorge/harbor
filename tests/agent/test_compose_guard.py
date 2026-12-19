from __future__ import annotations

import pytest

from harbor.agent.compose_guard import ComposeGuard, Limits
from harbor.core.errors import HarborError


@pytest.fixture
def guard(tmp_path) -> ComposeGuard:
    (tmp_path / "data").mkdir()
    return ComposeGuard(tmp_path / "data")


def compose(**service) -> dict:
    return {"services": {"web": {"image": "nginx", **service}}}


@pytest.mark.parametrize(
    "service",
    [
        {"privileged": True},
        {"cap_add": ["SYS_ADMIN"]},
        {"devices": [{"source": "/dev/sda", "target": "/dev/sda"}]},
        {"sysctls": {"net.ipv4.ip_forward": "1"}},
        {"cgroup_parent": "system.slice"},
        {"build": {"context": "."}},
        {"env_file": [{"path": "/etc/shadow"}]},
        {"external_links": ["mariadb"]},
        {"oom_kill_disable": True},
        {"oom_score_adj": -500},
        {"pid": "host"},
        {"ipc": "host"},
        {"userns_mode": "host"},
        {"network_mode": "host"},
        {"network_mode": "container:pilot"},
        {"security_opt": ["seccomp:unconfined"]},
        {"security_opt": ["label=disable"]},
        {"volumes_from": ["container:other"]},
        {"ports": [{"target": 80}]},
        {"ports": [{"target": 80, "published": "8000-8010"}]},
    ],
)
def test_rejects_unsafe_services(guard, service):
    with pytest.raises(HarborError):
        guard.check(compose(**service))


@pytest.mark.parametrize("source", ["/var/run/docker.sock", "/", "/etc", "/home/frappe"])
def test_rejects_binds_outside_data(guard, source):
    with pytest.raises(HarborError, match="outside"):
        guard.check(compose(volumes=[{"type": "bind", "source": source, "target": "/x"}]))


def test_rejects_symlink_escaping_data(guard, tmp_path):
    (tmp_path / "data" / "escape").symlink_to("/etc")
    with pytest.raises(HarborError, match="outside"):
        guard.check(
            compose(volumes=[{"type": "bind", "source": str(tmp_path / "data/escape"), "target": "/x"}])
        )


@pytest.mark.parametrize(
    "top_level",
    [
        {"volumes": {"v": {"external": True}}},
        {"volumes": {"v": {"driver_opts": {"type": "none", "o": "bind", "device": "/"}}}},
        {"volumes": {"v": {"driver": "nfs"}}},
        {"networks": {"n": {"external": True}}},
        {"networks": {"n": {"driver": "macvlan"}}},
        {"secrets": {"s": {"file": "/etc/shadow"}}},
        {"configs": {"c": {"file": "/etc/shadow"}}},
    ],
)
def test_rejects_unsafe_top_level(guard, top_level):
    with pytest.raises(HarborError):
        guard.check({**compose(), **top_level})


def test_rejects_empty_and_duplicate_ports(guard):
    with pytest.raises(HarborError, match="no services"):
        guard.check({"services": {}})
    duplicate = {
        "services": {
            "a": {"image": "x", "ports": [{"target": 80, "published": "8081"}]},
            "b": {"image": "y", "ports": [{"target": 81, "published": "8081"}]},
        }
    }
    with pytest.raises(HarborError, match="same host port"):
        guard.check(duplicate)


def test_allows_common_safe_shapes(guard, tmp_path):
    safe = {
        "services": {
            "app": {
                "image": "n8nio/n8n",
                "ports": [{"target": 5678, "published": "5678"}],
                "volumes": [
                    {"type": "bind", "source": str(tmp_path / "data"), "target": "/data"},
                    {"type": "bind", "source": str(tmp_path / "data/files"), "target": "/files"},
                    {"type": "volume", "source": "db", "target": "/var/lib/db"},
                    {"type": "tmpfs", "target": "/tmp"},
                ],
                "network_mode": "bridge",
                "security_opt": ["no-new-privileges:true"],
            },
            "db": {"image": "postgres", "network_mode": "service:app"},
        },
        "volumes": {"db": {"driver": "local"}},
        "networks": {"default": {"driver": "bridge"}},
    }
    assert guard.check(safe) == [5678]


def test_apply_limits_adds_guardrails_without_mutating_input(guard):
    original = compose(deploy={"resources": {"limits": {"memory": "64g"}}}, restart="always")
    guarded = guard.apply_limits(original, "harbor-web", Limits(512, 1.5, "harbor-web.slice"))
    service = guarded["services"]["web"]
    assert guarded["name"] == "harbor-web"
    assert (service["mem_limit"], service["memswap_limit"]) == ("512m", "640m")
    assert service["cpus"] == 1.5
    assert service["pids_limit"] == 512
    assert service["logging"] == {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
    assert service["cgroup_parent"] == "harbor-web.slice"
    assert service["restart"] == "always"
    assert "resources" not in service["deploy"]
    assert "mem_limit" not in original["services"]["web"]


def test_apply_limits_without_slice(guard):
    service = guard.apply_limits(compose(), "harbor-web", Limits(256, 1.0))["services"]["web"]
    assert "cgroup_parent" not in service
    assert service["restart"] == "unless-stopped"


def test_one_port_may_be_published_for_tcp_and_udp(tmp_path):
    ports = [
        {"target": 22000, "published": "22000", "protocol": "tcp"},
        {"target": 22000, "published": "22000", "protocol": "udp"},
    ]
    assert ComposeGuard(tmp_path).check(compose(ports=ports)) == [22000]

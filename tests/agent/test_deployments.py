from __future__ import annotations

import stat
import tomllib

import pytest

from harbor.agent.deployment import derive_status
from harbor.agent.harbor import DeployRequest
from harbor.agent.slices import Slices
from harbor.core.errors import HarborError
from tests.conftest import wait_until_settled, whoami_compose

COMPOSE = "services:\n  whoami:\n    image: traefik/whoami\n    ports: ['8081:80']\n"


def deploy(harbor, name="whoami", memory_mb=512, **overrides):
    request = DeployRequest(name=name, compose=COMPOSE, env={"TZ": "UTC"}, memory_mb=memory_mb, cpus=1.0)
    for key, value in overrides.items():
        object.__setattr__(request, key, value)
    return harbor.deploy(request)


def test_deploy_writes_guarded_files_and_runs_up(harbor, runner):
    runner.containers = [{"Service": "whoami", "State": "running", "Status": "Up 2s", "ExitCode": 0}]
    assert deploy(harbor)["status"] == "deploying"
    assert wait_until_settled(harbor, "whoami")["status"] == "running"
    path = harbor.apps_dir / "whoami"
    assert (path / "compose.yml").read_text() == COMPOSE
    assert (path / "app.env").read_text() == 'TZ="UTC"\n'
    assert '"mem_limit": "512m"' in (path / "docker-compose.json").read_text()
    for name in ("app.env", "docker-compose.json", "harbor.toml"):
        assert stat.S_IMODE((path / name).stat().st_mode) == 0o600
    config = tomllib.loads((path / "harbor.toml").read_text())
    assert config["ports"] == [8081] and config["memory_mb"] == 512
    assert runner.commands()[-2:] == ["up", "ps"]


def test_every_docker_call_is_argv_without_shell(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    assert all(options["shell"] is False for options in runner.options)
    config_call = next(argv for argv in runner.calls if "config" in argv)
    assert config_call[:5] == ["docker", "compose", "-p", "harbor-whoami", "--project-directory"]
    assert config_call[-6:] == ["-", "--env-file", "/dev/null", "config", "--format", "json"]


def test_parse_runs_with_only_the_app_env(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    options = runner.options[runner.commands().index("config")]
    assert options["input"] == COMPOSE
    assert options["env"]["TZ"] == "UTC" and options["env"]["HOME"] == "/nonexistent"
    assert "user" not in options  # tests do not run as root


def test_failed_up_marks_error(harbor, runner):
    runner.failing = {"up"}
    deploy(harbor)
    status = wait_until_settled(harbor, "whoami")
    assert status["status"] == "error"
    assert "deploy log" in status["error"]


def test_guard_runs_before_anything_is_written(harbor, runner):
    runner.resolved = whoami_compose(privileged=True)
    with pytest.raises(HarborError, match="Privileged"):
        deploy(harbor)
    assert not (harbor.apps_dir / "whoami").exists()


@pytest.mark.parametrize(
    ("published", "listening", "message"),
    [("443", set(), "reserved"), ("7001", set(), "reserved"), ("8081", {8081}, "in use")],
)
def test_port_checks(harbor, runner, host, published, listening, message):
    runner.resolved["services"]["whoami"]["ports"][0]["published"] = published
    host.listening_ports = listening
    with pytest.raises(HarborError, match=message):
        deploy(harbor)


def test_port_taken_by_another_app(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    with pytest.raises(HarborError, match="used by whoami"):
        deploy(harbor, name="second")


def test_budget_and_name_conflicts(harbor, host):
    host.total_memory_mb = 8192
    with pytest.raises(HarborError, match="all apps together get"):
        deploy(harbor, memory_mb=4096)
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    with pytest.raises(HarborError, match="already exists"):
        deploy(harbor)


def test_busy_deployment_refuses_second_action(harbor):
    lock = harbor.acquire("whoami")
    try:
        with pytest.raises(HarborError, match="busy"):
            deploy(harbor)
    finally:
        lock.release()


def test_stop_start_and_remove_keeping_data(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    deployment = harbor.get_existing_deployment("whoami")
    (deployment.data_dir / "keep.txt").write_text("x")
    deployment.run("stop")
    assert deployment.config["status"] == "stopped"
    deployment.run("start")
    assert deployment.config["status"] == "running"
    deployment.remove(delete_data=False)
    assert not deployment.exists and (deployment.data_dir / "keep.txt").exists()
    assert "--volumes" not in runner.calls[-1]


def test_remove_with_data_deletes_everything(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.get_existing_deployment("whoami").remove(delete_data=True)
    assert not (harbor.apps_dir / "whoami").exists()
    assert "--volumes" in runner.calls[-1]


def test_prepare_fails_interrupted_deploys(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.deployment("whoami").set_status("deploying")
    harbor.prepare()
    assert harbor.deployment("whoami").config["status"] == "error"


def test_prepare_rebuilds_lost_app_limits(harbor, tmp_path):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.slices = Slices(str(tmp_path), True, runner=lambda *_, **__: None)
    harbor.prepare()
    memory_mb = harbor.deployment("whoami").config["memory_mb"]
    assert f"MemoryMax={memory_mb}M" in (tmp_path / "harbor-whoami.slice").read_text()


def test_missing_deployment(harbor):
    with pytest.raises(HarborError, match="No app"):
        harbor.get_existing_deployment("nothing")


def container(state="running", exit_code=0):
    return {"state": state, "exit_code": exit_code}


@pytest.mark.parametrize(
    ("stored", "containers", "expected"),
    [
        ("deploying", [], "deploying"),
        ("error", [container()], "error"),
        ("running", [], "stopped"),
        ("running", [container(), container()], "running"),
        ("running", [container(), container("exited", 0)], "partial"),
        ("stopped", [container("exited", 0)], "stopped"),
        ("stopped", [container("exited", 137)], "stopped"),
        ("running", [container("exited", 137)], "error"),
        ("running", [container("restarting")], "error"),
    ],
)
def test_derive_status(stored, containers, expected):
    assert derive_status(stored, containers) == expected

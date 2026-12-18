import subprocess
from types import SimpleNamespace

import pytest

from harbor import cli, dev, services
from harbor.core.errors import HarborError
from harbor.core.settings import Settings


class FakeClient:
    def call(self, verb, **args):
        return {"ping": {}, "settings_get": {"lan_ip": "192.168.1.5", "dashboard_url": "http://harbor-box.local"}}[verb]


@pytest.fixture
def systemd(monkeypatch):
    calls = []

    def run(argv, **options):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(services.os, "geteuid", lambda: 0)
    monkeypatch.setattr(services, "answers_http", lambda port: True)
    manager = services.SystemdServices(Settings(), run, ready_seconds=0)
    manager.client = FakeClient()
    return SimpleNamespace(manager=manager, calls=calls)


def test_start_waits_and_prints_the_addresses(systemd, capsys):
    assert systemd.manager.start() == 0
    assert systemd.calls == [["systemctl", "start", "harbor-agent.service", "harbor-web.service"]]
    output = capsys.readouterr().out
    assert "http://harbor-box.local" in output and "http://192.168.1.5:7100" in output


def test_start_fails_when_the_dashboard_never_answers(systemd, monkeypatch):
    monkeypatch.setattr(services, "answers_http", lambda port: False)
    with pytest.raises(HarborError, match="journalctl -u harbor-web"):
        systemd.manager.start()


def test_services_need_root(systemd, monkeypatch):
    monkeypatch.setattr(services.os, "geteuid", lambda: 1000)
    with pytest.raises(HarborError, match="sudo harbor stop"):
        systemd.manager.stop()
    assert systemd.calls == []


def test_cli_tells_harbor_from_an_app(monkeypatch):
    seen = []
    manager = SimpleNamespace(start=lambda: seen.append("harbor") or 0)
    monkeypatch.setattr(cli, "_get_services", lambda: manager)
    monkeypatch.setattr(cli, "AgentClient", lambda path: SimpleNamespace(call=lambda verb, **a: seen.append((verb, a))))
    assert cli.main(["start"]) == 0
    assert cli.main(["start", "n8n"]) == 0
    assert seen == ["harbor", ("start", {"name": "n8n"})]


def test_dev_server_writes_a_rootless_config_once(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_CONFIG", raising=False)
    server = dev.DevServer(tmp_path)
    assert server.settings.agent.use_slices is False
    assert server.settings.agent.apps_dir == str(tmp_path / "dev/apps")
    server.config_path.write_text("[routing]\nweb_port = 7200\n")
    assert dev.DevServer(tmp_path).web_port == 7200


def test_dev_server_stops_everything_when_one_process_exits(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HARBOR_CONFIG", raising=False)
    server = dev.DevServer(tmp_path)
    monkeypatch.setattr(server, "_check", lambda: None)
    monkeypatch.setattr(server, "_install_frontend", lambda: None)
    monkeypatch.setattr(server, "_announce", lambda: None)
    processes = [dev.Process("web", ["sleep", "60"], tmp_path), dev.Process("agent", ["false"], tmp_path)]
    monkeypatch.setattr(server, "get_processes", lambda: processes)
    assert server.start() == 1
    assert all(child.poll() is not None for child in server._children)
    assert "process exited" in capsys.readouterr().err

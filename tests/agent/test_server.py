from __future__ import annotations

import socket
import subprocess
import threading

import pytest

from harbor.agent.server import AgentServer
from harbor.agent.verbs import Dispatcher
from harbor.core import protocol
from harbor.core.client import AgentClient
from harbor.core.errors import HarborError


@pytest.fixture
def server(harbor, tmp_path):
    socket_path = str(tmp_path / "run/harbor.sock")
    instance = AgentServer(socket_path, Dispatcher(harbor), web_user="no-such-user-harbor")
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.server_close()


def client(server) -> AgentClient:
    return AgentClient(server.server_address, timeout=5)


def test_ping_over_the_socket(server):
    info = client(server).call("ping")
    assert info["docker_version"] == "27.3.1"
    assert info["cgroup_version"] == 2


def test_socket_is_group_only(server):
    import os
    import stat

    assert stat.S_IMODE(os.stat(server.server_address).st_mode) == 0o660


def test_unknown_verbs_and_bad_args_are_refused(server):
    with pytest.raises(HarborError, match="Unknown verb"):
        client(server).call("rm_rf")
    with pytest.raises(HarborError, match="does not take"):
        client(server).call("list", path="/etc")
    with pytest.raises(HarborError, match="needs name"):
        client(server).call("status")
    with pytest.raises(HarborError, match="wrong type"):
        client(server).call("deploy", name="web", compose="x", memory_mb=True)
    with pytest.raises(HarborError, match="Use 2-31"):
        client(server).call("status", name="../etc")


def test_list_and_budget(server):
    assert client(server).call("list") == []
    assert client(server).call("budget")["harbor_mb"] > 0


def test_other_uids_are_refused(server):
    server.allowed_uids = set()
    with pytest.raises(HarborError, match="may not use"):
        client(server).call("ping")


def test_garbage_gets_an_error_not_a_crash(server):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(server.server_address)
        connection.sendall(b"not json\n")
        reply = protocol.decode(connection.makefile("rb").readline())
    assert reply["ok"] is False and reply["error"]["code"] == "bad_message"
    assert client(server).call("list") == []


def test_client_reports_missing_agent(tmp_path):
    with pytest.raises(HarborError, match="not running"):
        AgentClient(str(tmp_path / "missing.sock")).call("ping")


def test_lifecycle_verbs_get_a_long_timeout():
    client = AgentClient("/unused", timeout=30)
    assert client.get_timeout("ping") == 30
    assert client.get_timeout("stop") == client.get_timeout("remove") == 300


def test_log_stream_over_the_socket(server, harbor, runner):
    from tests.agent.test_deployments import deploy
    from tests.conftest import wait_until_settled

    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    harbor.docker.popen = lambda argv, **options: subprocess.Popen(["printf", "a\\nb\\n"], **options)
    events = list(client(server).stream("logs", name="whoami", follow=True))
    assert events == [None, {"line": "a"}, {"line": "b"}]


def test_stream_errors_arrive_before_any_event(server):
    with pytest.raises(HarborError, match="No app"):
        next(client(server).stream("logs", name="missing", follow=True))

from __future__ import annotations

import socket
import subprocess
import threading
import time

import pytest

from harbor.agent.stats import CgroupStats
from harbor.agent.stream import Stream, StreamLimiter
from harbor.core import protocol
from harbor.core.errors import HarborError
from tests.agent.test_deployments import deploy
from tests.conftest import wait_until_settled


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def write_slice(root, name, memory, usage_usec, limit="max"):
    path = root / "harbor.slice" / f"harbor-{name}.slice"
    path.mkdir(parents=True, exist_ok=True)
    (path / "memory.current").write_text(f"{memory}\n")
    (path / "memory.max").write_text(f"{limit}\n")
    (path / "cpu.stat").write_text(f"usage_usec {usage_usec}\nuser_usec 1\nsystem_usec 1\n")


def test_missing_slice_reads_as_none(tmp_path):
    assert CgroupStats(str(tmp_path)).get_app("whoami") == {
        "name": "whoami",
        "memory_mb": None,
        "memory_limit_mb": None,
        "out_of_memory": 0,
        "cpu_percent": None,
    }


def test_cpu_percent_is_the_delta_between_reads(tmp_path):
    clock = Clock()
    stats = CgroupStats(str(tmp_path), clock=clock)
    write_slice(tmp_path, "whoami", 50 * 1024 * 1024, 1_000_000, limit=str(256 * 1024 * 1024))
    first = stats.get_app("whoami")
    assert first["cpu_percent"] is None and first["memory_mb"] == 50 and first["memory_limit_mb"] == 256
    clock.now += 2
    write_slice(tmp_path, "whoami", 50 * 1024 * 1024, 2_000_000)
    assert stats.get_app("whoami")["cpu_percent"] == 50.0


def test_app_slice_name_keeps_hyphens_flat(tmp_path):
    write_slice(tmp_path, "my_app", 1024 * 1024, 0)
    assert CgroupStats(str(tmp_path)).get_app("my-app")["memory_mb"] == 1


def test_budget_reports_harbor_usage(harbor, cgroup_root):
    (cgroup_root / "harbor.slice").mkdir(parents=True)
    (cgroup_root / "harbor.slice/memory.current").write_text(str(400 * 1024 * 1024))
    (cgroup_root / "harbor.slice/memory.stat").write_text(f"anon 1\ninactive_file {100 * 1024 * 1024}\n")
    budget = harbor.get_budget()
    assert budget["used_mb"] == 300 and budget["available_mb"] == 9000


def test_stats_for_every_app(harbor):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    assert [row["name"] for row in harbor.get_stats()] == ["whoami"]
    with pytest.raises(HarborError, match="No app"):
        harbor.get_stats("missing")


def test_logs_tail_and_service_check(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    result = harbor.get_logs("whoami", "whoami", 50, follow=False)
    assert result["lines"][0].endswith("GET /")
    argv = runner.calls[-1]
    assert argv[-6:] == ["logs", "--no-color", "--timestamps", "--tail", "50", "whoami"]
    with pytest.raises(HarborError, match="no service named db"):
        harbor.get_logs("whoami", "db", 50, follow=False)


def test_update_pulls_and_recreates(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    assert harbor.update("whoami")["status"] == "deploying"
    wait_until_settled(harbor, "whoami")
    up = [argv for argv in runner.calls if "up" in argv][-1]
    assert up[up.index("--pull") + 1] == "always"


def pump_into_pair(stream):
    agent_side, client_side = socket.socketpair()
    thread = threading.Thread(target=stream.pump, args=(agent_side, agent_side.sendall), daemon=True)
    thread.start()
    return thread, agent_side, client_side


def read_all(connection):
    with connection.makefile("rb") as file:
        return [protocol.decode(line) for line in file]


def test_stream_relays_lines_then_done():
    limiter = StreamLimiter(1)
    limiter.acquire()
    stream = Stream(lambda: _popen("printf 'one\\ntwo\\n'"), limiter, heartbeat=5)
    thread, agent_side, client_side = pump_into_pair(stream)
    thread.join(5)
    agent_side.close()
    messages = read_all(client_side)
    assert messages[0] == {"ok": True, "event": None}
    assert [message["event"]["line"] for message in messages[1:-1]] == ["one", "two"]
    assert messages[-1] == {"ok": True, "done": True}
    limiter.acquire()  # the slot came back


def test_stream_kills_the_process_when_the_peer_hangs_up():
    processes = []

    def start():
        processes.append(_popen("sleep 30"))
        return processes[-1]

    limiter = StreamLimiter(1)
    limiter.acquire()
    thread, _agent_side, client_side = pump_into_pair(Stream(start, limiter, heartbeat=0.2))
    time.sleep(0.3)
    client_side.close()
    thread.join(5)
    assert not thread.is_alive()
    assert processes[0].poll() is not None


def test_stream_limit():
    limiter = StreamLimiter(2)
    limiter.acquire()
    limiter.acquire()
    with pytest.raises(HarborError, match="Too many"):
        limiter.acquire()


def _popen(command: str) -> subprocess.Popen:
    return subprocess.Popen(["sh", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)


def test_an_app_the_kernel_stopped_for_its_memory_says_so(harbor, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    runner.containers = [{"Service": "whoami", "Name": "whoami-1", "State": "exited", "ExitCode": 137}]
    assert harbor.deployment("whoami").get_status()["status"] == "error"
    runner.oom_killed = True
    assert harbor.deployment("whoami").get_status()["status"] == "out_of_memory"

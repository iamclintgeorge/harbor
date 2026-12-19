from __future__ import annotations

import json
import os
import subprocess

import pytest

from harbor.agent.budget import ResourceBudget
from harbor.agent.hardware import GPU_DEVICE, Hardware
from harbor.agent.host import Host
from harbor.agent.verbs import Dispatcher
from harbor.core.errors import HarborError
from harbor.core.settings import BudgetSettings, HardwareSettings
from tests.agent.test_deployments import deploy
from tests.conftest import FakeHost, wait_until_settled, whoami_compose


def fake_host(tmp_path, memory_kb: int, cpu: str, render: bool, cgroup_v2: bool = True) -> Host:
    proc, sys, dev = tmp_path / "proc", tmp_path / "sys", tmp_path / "dev"
    proc.mkdir()
    (proc / "meminfo").write_text(f"MemTotal: {memory_kb} kB\nMemAvailable: {memory_kb // 2} kB\nSwapTotal: 0 kB\n")
    (proc / "cpuinfo").write_text(f"processor\t: 0\nmodel name\t: {cpu}\n")
    (proc / "swaps").write_text(
        "Filename\tType\tSize\tUsed\tPriority\n/swapfile file 2097148 0 -2\n/dev/zram0 partition 4000000 0 100\n"
    )
    (sys / "fs/cgroup").mkdir(parents=True)
    if cgroup_v2:
        (sys / "fs/cgroup/cgroup.controllers").write_text("cpu memory\n")
    (dev / "dri").mkdir(parents=True)
    if render:
        (dev / "dri/renderD128").write_text("")
    return Host(str(proc), str(sys), str(dev))


@pytest.mark.parametrize(
    ("memory_kb", "cpu", "render", "tier", "default_mb"),
    [
        (7_900_000, "Intel(R) N150", True, "Small", 512),
        (15_900_000, "AMD Ryzen 5 5600U", False, "Medium", 1024),
        (65_000_000, "AMD EPYC 7302P", False, "Large", 2048),
    ],
)
def test_hardware_facts_and_tiers(tmp_path, memory_kb, cpu, render, tier, default_mb):
    host = fake_host(tmp_path, memory_kb, cpu, render)
    budget = ResourceBudget(host, BudgetSettings())
    info = Hardware(host, budget, HardwareSettings(zram_generator=str(tmp_path / "missing"))).get_info()
    assert info["cpu_model"] == cpu and info["tier"] == tier and info["gpu"] is render
    assert info["swaps"][1] == {"device": "/dev/zram0", "size_mb": 3906, "priority": 100}
    assert info["zram"]["active"] is True and info["zram"]["suggested"] is False
    assert budget.default_app_mb == default_mb


def test_small_box_gets_the_reserve_and_a_zram_suggestion(tmp_path):
    host = fake_host(tmp_path, 7_900_000, "Intel(R) N150", True)
    (tmp_path / "proc/swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n")
    info = Hardware(host, ResourceBudget(host, BudgetSettings()), HardwareSettings()).get_info()
    assert info["reserve_mb"] == 5632 and info["harbor_mb"] == 7714 - 5632
    assert info["zram"]["suggested"] is True


def test_configured_default_app_memory_wins(tmp_path):
    host = fake_host(tmp_path, 65_000_000, "x", False)
    assert ResourceBudget(host, BudgetSettings(default_app_mb=300)).default_app_mb == 300


def test_cgroup_v1_host_only_answers_ping_and_hardware(harbor, host):
    host.cgroup_version = 1
    dispatcher = Dispatcher(harbor)
    refused = dispatcher.dispatch({"verb": "list"})
    assert refused["error"]["code"] == "cgroup_v2_required"
    assert dispatcher.dispatch({"verb": "ping"})["ok"] and dispatcher.dispatch({"verb": "hardware"})["ok"]


def test_apps_may_share_more_than_there_is_until_memory_is_really_full(harbor, host, monkeypatch):
    deploy(harbor, memory_mb=4096)
    wait_until_settled(harbor, "whoami")
    host.total_memory_mb = 8192
    budget = harbor.get_budget()
    assert budget["overcommitted"] is True and budget["free_mb"] == 0 and budget["full"] is False
    harbor.docker.runner.resolved["services"]["whoami"]["ports"] = []
    deploy(harbor, name="second", memory_mb=64)
    wait_until_settled(harbor, "second")
    monkeypatch.setattr(type(harbor.stats), "harbor_used_mb", 2400)
    with pytest.raises(HarborError) as error:
        deploy(harbor, name="third", memory_mb=64)
    assert error.value.code == "memory_full"
    assert harbor.deployment("whoami").config["status"] == "running"  # never stopped by Harbor


@pytest.fixture
def gpu_host(host, tmp_path):
    node = tmp_path / "renderD128"
    node.write_text("")
    host.render_nodes = [str(node)]
    return host


def test_gpu_deploy_adds_the_device_and_render_group(harbor, gpu_host):
    deploy(harbor, gpu=True)
    wait_until_settled(harbor, "whoami")
    service = harbor.deployment("whoami").read_compose()["services"]["whoami"]
    assert service["devices"] == [GPU_DEVICE] and service["group_add"] == [str(os.getgid())]
    assert harbor.deployment("whoami").config["gpu"] is True


def test_gpu_toggle_rewrites_the_compose_file_and_recreates(harbor, gpu_host, runner):
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    assert harbor.set_gpu("whoami", True)["status"] == "deploying"
    wait_until_settled(harbor, "whoami")
    assert "devices" in harbor.deployment("whoami").read_compose()["services"]["whoami"]
    harbor.set_gpu("whoami", False)
    wait_until_settled(harbor, "whoami")
    compose = harbor.deployment("whoami").read_compose()["services"]["whoami"]
    assert "devices" not in compose and "group_add" not in compose
    assert runner.commands().count("up") == 3


def test_gpu_needs_a_render_node_and_a_clear_service(harbor, host, gpu_host, runner):
    runner.resolved = {"services": {**whoami_compose()["services"], "db": {"image": "postgres"}}}
    with pytest.raises(HarborError, match="which service gets the GPU"):
        deploy(harbor, gpu=True)
    gpu_host.render_nodes = []
    runner.resolved = whoami_compose()
    with pytest.raises(HarborError, match="no GPU"):
        deploy(harbor, gpu=True)


def test_devices_in_a_pasted_file_are_still_refused(harbor, gpu_host, runner):
    runner.resolved = whoami_compose(devices=["/dev/dri:/dev/dri"])
    with pytest.raises(HarborError, match="Device passthrough"):
        deploy(harbor, gpu=True)


class Systemctl:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **options):
        self.calls.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def zram(tmp_path, generator=True):
    if generator:
        (tmp_path / "zram-generator").write_text("")
    settings = HardwareSettings(
        zram_config=str(tmp_path / "zram-generator.conf"), zram_generator=str(tmp_path / "zram-generator")
    )
    host = FakeHost(total_memory_mb=7700)
    systemctl = Systemctl()
    return Hardware(host, ResourceBudget(host, BudgetSettings()), settings, systemctl), systemctl


def test_zram_enable_and_disable_restore_the_previous_config(tmp_path):
    hardware, systemctl = zram(tmp_path)
    (tmp_path / "zram-generator.conf").write_text("[zram0]\nzram-size = 1024\n")
    hardware.enable_zram(50, "zstd")
    config = (tmp_path / "zram-generator.conf").read_text()
    assert "zram-size = ram * 0.5" in config and "compression-algorithm = zstd" in config
    assert "swap-priority = 100" in config
    assert systemctl.calls == [["daemon-reload"], ["restart", "systemd-zram-setup@zram0.service"]]
    hardware.disable_zram()
    assert (tmp_path / "zram-generator.conf").read_text() == "[zram0]\nzram-size = 1024\n"
    assert systemctl.calls[-2:] == [["stop", "systemd-zram-setup@zram0.service"], ["daemon-reload"]]


def test_zram_refusals(tmp_path):
    hardware, _ = zram(tmp_path, generator=False)
    with pytest.raises(HarborError, match="systemd-zram-generator"):
        hardware.enable_zram(50, "zstd")
    hardware, _ = zram(tmp_path)
    with pytest.raises(HarborError, match="10-100%"):
        hardware.enable_zram(200, "zstd")
    with pytest.raises(HarborError, match="did not turn zram on"):
        hardware.disable_zram()


def test_hardware_info_is_json(harbor):
    assert json.dumps(harbor.hardware.get_info())

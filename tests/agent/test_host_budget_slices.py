from __future__ import annotations

import pytest

from harbor.agent.budget import ResourceBudget
from harbor.agent.host import Host
from harbor.agent.slices import DiskLimit, Memory, Slices
from harbor.core.errors import HarborError
from harbor.core.settings import BudgetSettings
from tests.conftest import FakeHost

TCP_TABLE = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1
   1: 0100007F:0CEA 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2
   2: 0100007F:A1B2 0100007F:1F90 01 00000000:00000000 00:00000000 00000000     0        0 3
"""


def test_host_reads_proc_and_sys(tmp_path):
    (tmp_path / "proc/net").mkdir(parents=True)
    (tmp_path / "proc/meminfo").write_text("MemTotal:        8048576 kB\nMemFree: 1 kB\n")
    (tmp_path / "proc/net/tcp").write_text(TCP_TABLE)
    (tmp_path / "sys/fs/cgroup").mkdir(parents=True)
    (tmp_path / "sys/fs/cgroup/cgroup.controllers").write_text("cpu memory")
    host = Host(str(tmp_path / "proc"), str(tmp_path / "sys"))
    assert host.total_memory_mb == 7859
    assert host.listening_ports == {8080, 3306}
    assert host.cgroup_version == 2


@pytest.mark.parametrize(
    ("total_mb", "reserve_mb", "harbor_mb"),
    [(8192, 5632, 2560), (16384, 6553, 9831), (65536, 26214, 39322), (4096, 3072, 1024)],
)
def test_budget_keeps_a_reserve_for_frappe(total_mb, reserve_mb, harbor_mb):
    budget = ResourceBudget(FakeHost(total_memory_mb=total_mb), BudgetSettings())
    assert (budget.reserve_mb, budget.harbor_mb) == (reserve_mb, harbor_mb)


def test_budget_overrides_and_cpus():
    budget = ResourceBudget(
        FakeHost(cpu_count=4), BudgetSettings(reserve_mb=2048, harbor_mb=3000, reserve_cpus=1)
    )
    assert (budget.reserve_mb, budget.harbor_mb, budget.harbor_cpus) == (2048, 3000, 3.0)
    assert ResourceBudget(FakeHost(cpu_count=1), BudgetSettings()).harbor_cpus == 1.0


def test_budget_check():
    budget = ResourceBudget(FakeHost(total_memory_mb=8192, cpu_count=4), BudgetSettings())
    budget.check(2048, 1.0, used_mb=2000)
    with pytest.raises(HarborError, match="all apps together get 2560 MB"):
        budget.check(4096, 1.0, used_mb=0)
    with pytest.raises(HarborError, match="Stop one"):
        budget.check(64, 1.0, used_mb=2200)
    with pytest.raises(HarborError, match="at least"):
        budget.check(10, 1.0, used_mb=None)
    with pytest.raises(HarborError, match="CPU"):
        budget.check(512, 8.0, used_mb=None)
    assert budget.to_dict(2000)["free_mb"] == 560


def test_slices_write_units_and_reload_only_on_change(tmp_path):
    calls = []
    slices = Slices(str(tmp_path), True, runner=lambda argv, **_: calls.append(argv))
    slices.ensure_root(Memory(2560), 3.0)
    slices.ensure_root(Memory(2560), 3.0)
    root = (tmp_path / "harbor.slice").read_text()
    assert "MemoryMax=2560M" in root and "CPUQuota=300%" in root and "CPUWeight=idle" in root
    assert "BandwidthMax" not in root
    assert [call[1] for call in calls] == ["daemon-reload", "set-property"]
    assert calls[1][2:5] == ["--runtime", "harbor.slice", "MemoryMax=2560M"]
    assert slices.write_app("my-app", 512, 1.0) == "harbor-my_app.slice"
    assert "MemoryMax=512M" in (tmp_path / "harbor-my_app.slice").read_text()
    slices.remove_app("my-app")
    assert not (tmp_path / "harbor-my_app.slice").exists()


def test_disk_limit_caps_reads_and_writes_of_all_apps(tmp_path):
    slices = Slices(str(tmp_path), True, runner=lambda *_, **__: None)
    slices.ensure_root(Memory(2560), 3.0, DiskLimit("/var/lib/harbor/apps", 40))
    root = (tmp_path / "harbor.slice").read_text()
    assert "IOReadBandwidthMax=/var/lib/harbor/apps 40M" in root
    assert "IOWriteBandwidthMax=/var/lib/harbor/apps 40M" in root
    slices.ensure_root(Memory(2560), 3.0, DiskLimit("/var/lib/harbor/apps", 0))
    assert "IOWriteBandwidthMax=\n" in (tmp_path / "harbor.slice").read_text()


def test_disabled_slices_do_nothing(tmp_path):
    slices = Slices(str(tmp_path), False, runner=lambda *_, **__: pytest.fail("ran systemctl"))
    slices.ensure_root(Memory(1024), 1.0)
    assert slices.write_app("web", 512, 1.0) is None
    assert list(tmp_path.iterdir()) == []


def test_lan_ip_stays_the_same_while_the_machine_has_it(monkeypatch):
    answers = iter(["127.0.0.1", "127.0.0.2"])
    monkeypatch.setattr(Host, "_find_lan_ip", staticmethod(lambda: next(answers)))
    host = Host()
    assert host.lan_ip == host.lan_ip == "127.0.0.1"
    monkeypatch.setattr("harbor.agent.host._is_own_address", lambda address: False)
    assert host.lan_ip == "127.0.0.2"


def test_only_zram_lets_apps_swap_and_only_a_quarter():
    host = FakeHost(total_memory_mb=8192)
    budget = ResourceBudget(host, BudgetSettings())
    assert budget.harbor_swap_mb == 0
    host.has_zram = True
    assert budget.harbor_swap_mb == 640

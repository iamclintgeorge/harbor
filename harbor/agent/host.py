from __future__ import annotations

import contextlib
import os
import platform
import socket
from pathlib import Path

LISTEN_STATE = "0A"
# TEST-NET-1: connecting a UDP socket only picks the outgoing interface, no packet is sent.
ROUTE_PROBE = ("192.0.2.1", 9)


class Host:
    """Facts about the machine, read from /proc and /sys. Roots are injectable for tests."""

    def __init__(self, proc_root: str = "/proc", sys_root: str = "/sys", dev_root: str = "/dev"):
        self.proc_root = Path(proc_root)
        self.sys_root = Path(sys_root)
        self.dev_root = Path(dev_root)
        self._lan_ip: str | None = None

    @property
    def total_memory_mb(self) -> int:
        return self._read_meminfo("MemTotal")

    @property
    def available_memory_mb(self) -> int:
        return self._read_meminfo("MemAvailable")

    def _read_meminfo(self, key: str) -> int:
        for line in (self.proc_root / "meminfo").read_text().splitlines():
            if line.startswith(f"{key}:"):
                return int(line.split()[1]) // 1024
        raise RuntimeError(f"{key} is missing from /proc/meminfo")

    @property
    def cpu_count(self) -> int:
        return os.cpu_count() or 1

    @property
    def cpu_model(self) -> str:
        path = self.proc_root / "cpuinfo"
        for line in path.read_text().splitlines() if path.exists() else []:
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
        return platform.processor() or platform.machine()

    @property
    def architecture(self) -> str:
        return platform.machine()

    @property
    def render_nodes(self) -> list[str]:
        """GPU render nodes, such as an Intel iGPU's /dev/dri/renderD128."""
        return sorted(str(path) for path in (self.dev_root / "dri").glob("renderD*"))

    @property
    def swaps(self) -> list[dict]:
        path = self.proc_root / "swaps"
        rows = path.read_text().splitlines()[1:] if path.exists() else []
        return [
            {"device": columns[0], "size_mb": int(columns[2]) // 1024, "priority": int(columns[4])}
            for columns in (row.split() for row in rows)
            if len(columns) >= 5
        ]

    @property
    def has_zram(self) -> bool:
        return any("/zram" in swap["device"] for swap in self.swaps)

    @property
    def cgroup_version(self) -> int:
        return 2 if (self.sys_root / "fs/cgroup/cgroup.controllers").exists() else 1

    @property
    def listening_ports(self) -> set[int]:
        ports: set[int] = set()
        for name in ("net/tcp", "net/tcp6"):
            path = self.proc_root / name
            if path.exists():
                ports |= _listening_ports(path.read_text())
        return ports

    @property
    def lan_ip(self) -> str | None:
        # With cable and Wi-Fi both up the kernel may alternate between them, so keep the first answer.
        if self._lan_ip is None or not _is_own_address(self._lan_ip):
            self._lan_ip = self._find_lan_ip()
        return self._lan_ip

    @staticmethod
    def _find_lan_ip() -> str | None:
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(ROUTE_PROBE)
            return probe.getsockname()[0]
        return None


def _is_own_address(address: str) -> bool:
    """Binding only works on an address this machine still has."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind((address, 0))
        return True
    return False


def _listening_ports(table: str) -> set[int]:
    ports = set()
    for line in table.splitlines()[1:]:
        columns = line.split()
        if len(columns) > 3 and columns[3] == LISTEN_STATE:
            ports.add(int(columns[1].rsplit(":", 1)[1], 16))
    return ports

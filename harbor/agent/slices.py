from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from harbor.agent.budget import get_swap_mb
from harbor.agent.docker import Runner

ROOT_SLICE = "harbor.slice"


@dataclass(frozen=True)
class Memory:
    mb: int
    swap_mb: int = 0


@dataclass(frozen=True)
class DiskLimit:
    """A speed cap on the disk that holds `path`.

    The kernel can't charge ZFS writes to an app, so on ZFS `path` must be a volume of its own (a zvol).
    """

    path: str
    mb_per_second: int

    def to_lines(self) -> list[str]:
        # An empty value lifts a limit set before.
        value = f"{self.path} {self.mb_per_second}M" if self.mb_per_second else ""
        return [f"IOReadBandwidthMax={value}", f"IOWriteBandwidthMax={value}"]


class Slices:
    """systemd slices that cap every Harbor app together (harbor.slice) and one by one.

    Docker's systemd cgroup driver places each container under its `cgroup_parent` slice,
    so the kernel enforces the totals even when per-container limits add up to more.
    """

    def __init__(self, systemd_dir: str, enabled: bool, runner: Runner = subprocess.run):
        self.systemd_dir = Path(systemd_dir)
        self.enabled = enabled
        self.runner = runner

    @staticmethod
    def app_slice(name: str) -> str:
        # A dash in a slice name means nesting, so "my-app" would sit under "harbor-my.slice".
        return f"harbor-{name.replace('-', '_')}.slice"

    def ensure_root(self, memory: Memory, cpus: float, disk: DiskLimit | None = None) -> None:
        # Frappe, MariaDB and Redis always go first: apps only get the CPU time they leave over.
        priority = ["CPUWeight=idle", "IOWeight=10"]
        self._write(ROOT_SLICE, memory, cpus, priority + (disk.to_lines() if disk else []))

    def write_app(self, name: str, memory_mb: int, cpus: float) -> str | None:
        if not self.enabled:
            return None
        slice_name = self.app_slice(name)
        # harbor.slice decides whether there is any swap at all.
        self._write(slice_name, Memory(memory_mb, get_swap_mb(memory_mb)), cpus)
        return slice_name

    def write(self, slice_name: str, memory_mb: int) -> None:
        """A slice with only a memory limit; the CPU limit is harbor.slice's."""
        self._write(slice_name, Memory(memory_mb, get_swap_mb(memory_mb)))

    def remove_app(self, name: str) -> None:
        if not self.enabled:
            return
        slice_name = self.app_slice(name)
        self.runner(["systemctl", "revert", slice_name], check=False, shell=False, capture_output=True)
        (self.systemd_dir / slice_name).unlink(missing_ok=True)
        self._reload()

    def _write(self, slice_name: str, memory: Memory, cpus: float | None = None, extra: Sequence[str] = ()) -> None:
        if not self.enabled:
            return
        limits = [f"MemoryMax={memory.mb}M", f"MemorySwapMax={memory.swap_mb}M", *extra]
        if cpus is not None:
            limits.insert(2, f"CPUQuota={int(cpus * 100)}%")
        content = "\n".join(["[Slice]", *limits]) + "\n"
        path = self.systemd_dir / slice_name
        if path.exists() and path.read_text() == content:
            return
        path.write_text(content)
        self._reload()
        # A reload alone leaves the limits of a slice that already has running apps unchanged.
        command = ["systemctl", "set-property", "--runtime", slice_name, *limits]
        self.runner(command, check=True, shell=False, capture_output=True)

    def _reload(self) -> None:
        self.runner(["systemctl", "daemon-reload"], check=True, shell=False, capture_output=True)

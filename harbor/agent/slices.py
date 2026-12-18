from __future__ import annotations

import subprocess
from pathlib import Path

from harbor.agent.docker import Runner

ROOT_SLICE = "harbor.slice"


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

    def ensure_root(self, memory_mb: int, cpus: float) -> None:
        self._write(ROOT_SLICE, memory_mb, cpus, weights=True)

    def write_app(self, name: str, memory_mb: int, cpus: float) -> str | None:
        if not self.enabled:
            return None
        slice_name = self.app_slice(name)
        self._write(slice_name, memory_mb, cpus)
        return slice_name

    def remove_app(self, name: str) -> None:
        if not self.enabled:
            return
        (self.systemd_dir / self.app_slice(name)).unlink(missing_ok=True)
        self._reload()

    def _write(self, slice_name: str, memory_mb: int, cpus: float, weights: bool = False) -> None:
        if not self.enabled:
            return
        lines = ["[Slice]", f"MemoryMax={memory_mb}M", "MemorySwapMax=0", f"CPUQuota={int(cpus * 100)}%"]
        if weights:
            # Lose to Frappe, MariaDB and Redis (weight 100) under contention, not only at the cap.
            lines += ["CPUWeight=50", "IOWeight=50"]
        content = "\n".join(lines) + "\n"
        path = self.systemd_dir / slice_name
        if path.exists() and path.read_text() == content:
            return
        path.write_text(content)
        self._reload()

    def _reload(self) -> None:
        self.runner(["systemctl", "daemon-reload"], check=True, shell=False, capture_output=True)

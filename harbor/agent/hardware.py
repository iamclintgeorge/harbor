from __future__ import annotations

import copy
import os
import subprocess
from pathlib import Path

from harbor.agent.budget import ResourceBudget
from harbor.agent.docker import Runner
from harbor.agent.host import Host
from harbor.core.errors import Invalid, Unavailable
from harbor.core.settings import HardwareSettings

# The device allow-list is code, not settings.
GPU_DEVICE = "/dev/dri:/dev/dri"
ZRAM_SUGGESTED_UP_TO_MB = 16 * 1024
ZRAM_ALGORITHMS = ("zstd", "lz4", "lzo-rle")
ZRAM_SERVICE = "systemd-zram-setup@zram0.service"
MANAGED_HEADER = "# Managed by Harbor. Turn zram off in Harbor to restore the previous file."
BACKUP_SUFFIX = ".harbor-backup"


class Hardware:
    """What the box is, and the two hardware features Harbor offers: GPU passthrough and zram swap."""

    def __init__(self, host: Host, budget: ResourceBudget, settings: HardwareSettings, runner: Runner = subprocess.run):
        self.host = host
        self.budget = budget
        self.zram_config = Path(settings.zram_config)
        self.zram_generator = Path(settings.zram_generator)
        self.runner = runner

    @property
    def render_gid(self) -> int | None:
        nodes = self.host.render_nodes
        return os.stat(nodes[0]).st_gid if nodes else None

    def get_info(self) -> dict:
        memory_mb = self.host.total_memory_mb
        return {
            "architecture": self.host.architecture,
            "cpu_model": self.host.cpu_model,
            "cpus": self.host.cpu_count,
            "memory_mb": memory_mb,
            "cgroup_version": self.host.cgroup_version,
            "render_nodes": self.host.render_nodes,
            "gpu": bool(self.host.render_nodes),
            "swaps": self.host.swaps,
            "zram": {
                "active": self.host.has_zram,
                "available": self.zram_generator.exists(),
                "managed": self.is_zram_managed,
                "suggested": memory_mb <= ZRAM_SUGGESTED_UP_TO_MB and not self.host.has_zram,
            },
            "tier": self.budget.tier[0],
            "reserve_mb": self.budget.reserve_mb,
            "harbor_mb": self.budget.harbor_mb,
        }

    def add_gpu(self, compose: dict, services: list[str]) -> dict:
        """Give the named services the iGPU: the /dev/dri device and the render group."""
        gid = self.render_gid
        if gid is None:
            raise Invalid("no_gpu", "This server has no GPU render device (/dev/dri/renderD*).")
        updated = remove_gpu(compose)
        for name in services:
            service = updated["services"][name]
            service["devices"] = [GPU_DEVICE]
            service["group_add"] = [str(gid)]
        return updated

    @property
    def is_zram_managed(self) -> bool:
        return self.zram_config.exists() and self.zram_config.read_text().startswith(MANAGED_HEADER)

    def enable_zram(self, size_percent: int, algorithm: str) -> dict:
        if not self.zram_generator.exists():
            raise Unavailable(
                "zram_unavailable", "Install systemd-zram-generator first: apt-get install systemd-zram-generator"
            )
        if not 10 <= size_percent <= 100 or algorithm not in ZRAM_ALGORITHMS:
            raise Invalid("invalid_zram", f"Use 10-100% of RAM and one of {', '.join(ZRAM_ALGORITHMS)}.")
        if self.zram_config.exists() and not self.is_zram_managed:
            self.zram_config.replace(self._backup)
        self.zram_config.write_text(
            f"{MANAGED_HEADER}\n[zram0]\nzram-size = ram * {size_percent / 100:g}\n"
            f"compression-algorithm = {algorithm}\nswap-priority = 100\n"
        )
        self.zram_config.chmod(0o644)
        self._systemctl("daemon-reload")
        self._systemctl("restart", ZRAM_SERVICE)
        return self.get_info()

    def disable_zram(self) -> dict:
        if not self.is_zram_managed:
            raise Invalid("zram_not_managed", "Harbor did not turn zram on, so it won't turn it off.")
        self._systemctl("stop", ZRAM_SERVICE)
        self.zram_config.unlink()
        if self._backup.exists():
            self._backup.replace(self.zram_config)
        self._systemctl("daemon-reload")
        return self.get_info()

    @property
    def _backup(self) -> Path:
        return self.zram_config.with_name(self.zram_config.name + BACKUP_SUFFIX)

    def _systemctl(self, *args: str) -> None:
        result = self.runner(["systemctl", *args], shell=False, check=False, capture_output=True, text=True)
        if result.returncode != 0:
            raise Unavailable("systemctl_failed", f"systemctl {args[0]} failed: {(result.stderr or '').strip()}")


def remove_gpu(compose: dict) -> dict:
    """Drop the GPU entries Harbor added. ComposeGuard refuses devices in a pasted file, so all are Harbor's."""
    updated = copy.deepcopy(compose)
    for service in updated.get("services", {}).values():
        if service.get("devices") == [GPU_DEVICE]:
            service.pop("devices")
            service.pop("group_add", None)
    return updated

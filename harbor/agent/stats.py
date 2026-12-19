from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from harbor.agent.slices import ROOT_SLICE, Slices

UNLIMITED = "max"


class CgroupStats:
    """Memory and CPU per app, read from its systemd slice under harbor.slice. No Docker calls.

    CPU% compares against the previous read of the same slice, kept in memory only:
    the first read of a slice returns None.
    """

    def __init__(self, cgroup_root: str = "/sys/fs/cgroup", clock: Callable[[], float] = time.monotonic):
        self.root = Path(cgroup_root) / ROOT_SLICE
        self.clock = clock
        self._samples: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    @property
    def harbor_used_mb(self) -> int | None:
        used = _read_used_bytes(self.root)
        return None if used is None else used // (1024 * 1024)

    def get_app(self, name: str) -> dict:
        path = self.root / Slices.app_slice(name)
        memory = _read_used_bytes(path)
        limit = _read_int(path / "memory.max")
        return {
            "name": name,
            "memory_mb": None if memory is None else round(memory / (1024 * 1024), 1),
            "memory_limit_mb": None if limit is None else limit // (1024 * 1024),
            # Since the app started. Docker starts it again by itself, so this is the only trace.
            "out_of_memory": _read_key(path / "memory.events", "oom_kill") or 0,
            "cpu_percent": self._get_cpu_percent(name, path),
        }

    def _get_cpu_percent(self, name: str, path: Path) -> float | None:
        usage = _read_key(path / "cpu.stat", "usage_usec")
        if usage is None:
            return None
        now = self.clock()
        with self._lock:
            previous = self._samples.get(name)
            self._samples[name] = (now, usage)
        if previous is None or now <= previous[0]:
            return None
        elapsed_usec = (now - previous[0]) * 1_000_000
        return round(max(usage - previous[1], 0) / elapsed_usec * 100, 1)


def _read_int(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return None if text == UNLIMITED else int(text)


def _read_used_bytes(path: Path) -> int | None:
    """Memory in use without the file cache, which the kernel gives back when something needs it."""
    current = _read_int(path / "memory.current")
    if current is None:
        return None
    cache = sum(_read_key(path / "memory.stat", key) or 0 for key in ("active_file", "inactive_file"))
    return max(0, current - cache)


def _read_key(path: Path, wanted: str) -> int | None:
    try:
        lines = path.read_text().splitlines()
    except (FileNotFoundError, NotADirectoryError):
        return None
    for line in lines:
        key, _, value = line.partition(" ")
        if key == wanted:
            return int(value)
    return None

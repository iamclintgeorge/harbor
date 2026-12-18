from __future__ import annotations

import logging
import subprocess
import threading
from pathlib import Path

log = logging.getLogger("harbor.agent")
STOP_TIMEOUT = 5


class Avahi:
    """Publishes one .local name per app, each through its own `avahi-publish -a -R` process.

    avahi has no wildcards. Its static hosts file can't be used either: every entry also claims
    the reverse record of the address, which the server's own hostname already holds, so avahi
    drops the entry with "Local name collision". `-R` publishes the name without the reverse record.
    """

    def __init__(self, binary: str, popen=subprocess.Popen):
        self.binary = binary
        self.popen = popen
        self._processes: dict[str, tuple[str, subprocess.Popen]] = {}
        self._lock = threading.Lock()

    @property
    def is_available(self) -> bool:
        return Path(self.binary).exists()

    @property
    def published(self) -> dict[str, str]:
        with self._lock:
            return {name: address for name, (address, process) in self._processes.items() if process.poll() is None}

    def publish(self, address: str | None, hostnames: list[str]) -> None:
        """Make the published names exactly `hostnames` at `address`; restart any that exited."""
        if not self.is_available:
            return
        wanted = dict.fromkeys(hostnames, address) if address else {}
        with self._lock:
            for name, (current, process) in list(self._processes.items()):
                if wanted.get(name) != current or process.poll() is not None:
                    _stop(process)
                    del self._processes[name]
            for name, target in wanted.items():
                if name not in self._processes:
                    self._processes[name] = (target, self._start(name, target))

    def stop_all(self) -> None:
        with self._lock:
            for _address, process in self._processes.values():
                _stop(process)
            self._processes.clear()

    def _start(self, hostname: str, address: str) -> subprocess.Popen:
        log.info("publishing %s at %s", hostname, address)
        return self.popen(
            [self.binary, "-a", "-R", hostname, address],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )


def _stop(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()

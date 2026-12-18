from __future__ import annotations

import contextlib
import http.client
import os
import subprocess
import time
from collections.abc import Callable

from harbor.core.client import AgentClient
from harbor.core.errors import HarborError, Unavailable
from harbor.core.settings import Settings

READY_SECONDS = 30.0


class SystemdServices:
    """`harbor start` and `harbor stop` on an installed server. Apps belong to Docker and keep running."""

    units = ("harbor-agent.service", "harbor-web.service")

    def __init__(self, settings: Settings, runner=subprocess.run, ready_seconds: float = READY_SECONDS):
        self.settings = settings
        self.runner = runner
        self.ready_seconds = ready_seconds
        self.client = AgentClient(settings.agent.socket_path, timeout=5)

    def start(self) -> int:
        self._systemctl("start", *self.units)
        self._wait("harbor-agent", self._agent_answers)
        self._wait("harbor-web", lambda: answers_http(self.settings.routing.web_port))
        print("Harbor is running. Sign in with your Pilot admin password:")
        for address in self._get_addresses():
            print(f"  {address}")
        return 0

    def stop(self) -> int:
        self._systemctl("stop", *reversed(self.units))
        print("Harbor is stopped. Installed apps keep running.")
        return 0

    def _systemctl(self, action: str, *units: str) -> None:
        if os.geteuid() != 0:
            raise HarborError("needs_root", f"Run it as root: sudo harbor {action}")
        result = self.runner(
            ["systemctl", action, *units], shell=False, check=False, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise Unavailable("service_failed", result.stderr.strip() or f"systemctl {action} failed.")

    def _wait(self, unit: str, is_ready: Callable[[], bool]) -> None:
        if not wait_until(is_ready, self.ready_seconds):
            raise Unavailable("service_failed", f"{unit} did not answer. See: journalctl -u {unit} -n 50")

    def _agent_answers(self) -> bool:
        with contextlib.suppress(HarborError):
            self.client.call("ping")
            return True
        return False

    def _get_addresses(self) -> list[str]:
        settings = self.client.call("settings_get")
        by_ip = f"http://{settings['lan_ip'] or '127.0.0.1'}:{self.settings.routing.web_port}"
        return [address for address in (settings["dashboard_url"], by_ip) if address]


def wait_until(is_ready: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not is_ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)
    return True


def answers_http(port: int, host: str = "127.0.0.1") -> bool:
    connection = http.client.HTTPConnection(host, port, timeout=2)
    try:
        connection.request("GET", "/")
        connection.getresponse()
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()

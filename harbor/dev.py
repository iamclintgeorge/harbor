from __future__ import annotations

import contextlib
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harbor.core import toml_writer
from harbor.core.errors import HarborError
from harbor.core.settings import Settings
from harbor.services import answers_http, wait_until

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
FRONTEND_PORT = 5174
STOP_SECONDS = 10


@dataclass(frozen=True)
class Process:
    name: str
    argv: list[str]
    cwd: Path = ROOT
    as_root: bool = False


class DevServer:
    """`harbor start` in a source checkout: agent, API and live-reloading dashboard until Ctrl+C.

    Under sudo only the agent stays root, as on an installed server.
    """

    def __init__(self, root: Path = ROOT):
        self.developer = _get_developer()
        self.config_path = Path(os.environ.get("HARBOR_CONFIG") or root / "dev/harbor.toml").resolve()
        if not self.config_path.exists():
            self._write_config()
        self.settings = Settings.load(self.config_path)
        self.web_port = self.settings.routing.web_port
        self._children: list[subprocess.Popen] = []

    def start(self) -> int:
        self._check()
        self._install_frontend()
        signal.signal(signal.SIGTERM, _interrupt)
        try:
            for process in self.get_processes():
                self._spawn(process)
            threading.Thread(target=self._announce, daemon=True).start()
            return self._wait_for_exit()
        except KeyboardInterrupt:
            return 0
        finally:
            self._stop_children()

    def stop(self) -> int:
        raise HarborError("not_a_service", "Press Ctrl+C in the terminal that runs `harbor start`.")

    def get_processes(self) -> list[Process]:
        flask = ["-m", "flask", "--app", "harbor.web.wsgi", "run", "--reload", "--port", str(self.web_port)]
        return [
            Process("agent", [sys.executable, "-m", "harbor.agent"], as_root=True),
            Process("web", [sys.executable, *flask]),
            Process(
                "frontend", ["npm", "run", "dev", "--", "--port", str(FRONTEND_PORT), "--strictPort"], FRONTEND
            ),
        ]

    def _write_config(self) -> None:
        """Keep everything in the checkout, so a first start needs no setup and no root."""
        folder = self.config_path.parent
        folder.mkdir(parents=True, exist_ok=True)
        paths = {"apps_dir": "apps", "backups_dir": "backups", "socket_path": "harbor.sock"}
        routing = {"preferences_path": "preferences.toml", "www_dir": "www"}
        config = {
            "agent": {
                **{key: str(folder / name) for key, name in paths.items()},
                "web_user": self.developer.pw_name,
                "use_slices": False,
            },
            "web": {"secret_path": str(folder / "secret")},
            "routing": {
                **{key: str(folder / name) for key, name in routing.items()},
                # So Box GUI can run beside it in development.
                "desktop_domain": "box.localhost",
            },
            "catalog": {"cache_dir": str(folder / "catalog")},
        }
        self.config_path.write_text(toml_writer.dumps(config))
        for path in (folder, self.config_path):
            os.chown(path, self.developer.pw_uid, self.developer.pw_gid)
        print(f"Wrote {self.config_path}")

    def _check(self) -> None:
        if self.settings.agent.use_slices and os.geteuid() != 0:
            raise HarborError(
                "needs_root",
                f"{self.config_path} turns on systemd slices, which need root. "
                f"Run: sudo {sys.argv[0]} start, or set use_slices = false.",
            )
        if not shutil.which("npm"):
            raise HarborError("npm_missing", "Install Node.js and npm to run the dashboard.")
        for port in (self.web_port, FRONTEND_PORT):
            if _is_listening(port):
                raise HarborError("port_in_use", f"Port {port} is in use. Is Harbor already running?")

    def _install_frontend(self) -> None:
        if (FRONTEND / "node_modules").is_dir():
            return
        print("Installing the dashboard's packages...")
        result = subprocess.run(["npm", "ci"], cwd=FRONTEND, check=False, **self._get_identity(as_root=False))
        if result.returncode != 0:
            raise HarborError("npm_failed", "npm ci failed. Its output is above.")

    def _spawn(self, process: Process) -> None:
        child = subprocess.Popen(
            process.argv,
            cwd=process.cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            # Its own group, so stopping it also stops npm's and Flask's children.
            start_new_session=True,
            **self._get_identity(process.as_root),
        )
        self._children.append(child)
        threading.Thread(target=_relay, args=(process.name, child.stdout), daemon=True).start()

    def _get_identity(self, as_root: bool) -> dict:
        env = {
            **os.environ,
            "HARBOR_CONFIG": str(self.config_path),
            "HARBOR_WEB_URL": f"http://127.0.0.1:{self.web_port}",
            "PYTHONUNBUFFERED": "1",
        }
        if os.geteuid() != 0:
            return {"env": env}
        if as_root:
            # Root-owned bytecode in the checkout would get in the developer's way.
            return {"env": {**env, "PYTHONDONTWRITEBYTECODE": "1"}}
        user = self.developer
        return {
            "env": {**env, "HOME": user.pw_dir, "USER": user.pw_name},
            "user": user.pw_uid,
            "group": user.pw_gid,
            "extra_groups": os.getgrouplist(user.pw_name, user.pw_gid),
        }

    def _announce(self) -> None:
        # Vite may listen on ::1 only, so ask by name.
        if wait_until(lambda: answers_http(self.web_port) and answers_http(FRONTEND_PORT, "localhost"), 60):
            print(f"\nHarbor is running at http://localhost:{FRONTEND_PORT}. Press Ctrl+C to stop.\n", flush=True)

    def _wait_for_exit(self) -> int:
        while all(child.poll() is None for child in self._children):
            time.sleep(0.5)
        print("A Harbor process exited, so the rest are stopping. Its output is above.", file=sys.stderr)
        return 1

    def _stop_children(self) -> None:
        for child in self._children:
            _signal_group(child, signal.SIGTERM)
        deadline = time.monotonic() + STOP_SECONDS
        for child in self._children:
            try:
                child.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _signal_group(child, signal.SIGKILL)
                child.wait()


def is_checkout() -> bool:
    return (FRONTEND / "package.json").is_file()


def _get_developer() -> pwd.struct_passwd:
    """The person at the keyboard, also under sudo."""
    uid = os.geteuid() or int(os.environ.get("SUDO_UID", 0))
    return pwd.getpwuid(uid)


def _is_listening(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


def _relay(name: str, output) -> None:
    for line in output:
        print(f"{name:>8} | {line}", end="", flush=True)


def _signal_group(child: subprocess.Popen, signum: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signum)


def _interrupt(*_) -> None:
    raise KeyboardInterrupt

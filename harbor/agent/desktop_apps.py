from __future__ import annotations

import os
import pwd
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from harbor.agent.docker import Runner
from harbor.agent.slices import Slices
from harbor.core.errors import HarborError, Invalid, NotFound, Unavailable
from harbor.core.settings import DesktopSettings

# The capital keeps it apart from the slice of any deployed app, whose name is lowercase.
DESKTOP_SLICE = "harbor-Desktop.slice"
TIMEOUT = 10


@dataclass(frozen=True)
class DesktopApp:
    name: str
    title: str
    command: tuple[str, ...]
    # What the compositor calls its windows.
    window: str
    logo: str

    @property
    def unit(self) -> str:
        return f"harbor-desktop-{self.name}.service"


CATALOG = {
    app.name: app
    for app in (
        DesktopApp(
            "firefox",
            "Firefox",
            ("/usr/bin/firefox-esr",),
            "firefox-esr",
            "/usr/share/icons/hicolor/128x128/apps/firefox-esr.png",
        ),
        DesktopApp(
            "chromium",
            "Chromium",
            ("/usr/bin/chromium", "--ozone-platform=wayland", "--password-store=basic", "--no-first-run"),
            "chromium",
            "/usr/share/icons/hicolor/128x128/apps/chromium.png",
        ),
    )
}


class DesktopApps:
    """Programs that draw straight on the server's own screen, as windows of its Wayland compositor.

    Each runs as a systemd service under Harbor's slice, so it shares Harbor's memory total and gives
    way to Frappe like any other app. It ends when its last window closes.
    """

    def __init__(self, settings: DesktopSettings, slices: Slices, runner: Runner = subprocess.run):
        self.settings = settings
        self.slices = slices
        self.runner = runner
        self._lock = threading.Lock()

    def get_status(self) -> dict:
        """The apps, and whether somebody is using the screen, for a desktop that locks when idle: it
        can't see the mouse and keyboard in these windows."""
        apps = [
            {"name": app.name, "title": app.title, "running": self._is_running(app)} for app in self._installed
        ]
        return {"apps": apps, "in_use": self._display is not None and not self._idle_mark.exists()}

    def open(self, name: str) -> dict:
        """Start the app, or bring its window to the front."""
        app = self._get(name)
        display = self._display
        if display is None:
            raise Unavailable("no_screen", f"Connect a screen to this server to open {app.title}.")
        with self._lock:
            if self._is_running(app):
                self._move_window("focus", app)
            else:
                self._start(app, display)
        return {"name": app.name, "running": True}

    def hide_all(self) -> dict:
        """Minimise every window, so what is behind them shows."""
        for app in self._running:
            self._move_window("minimize", app)
        return self.get_status()

    def close_all(self) -> dict:
        with self._lock:
            for app in self._running:
                self._run(["systemctl", "stop", app.unit])
        return self.get_status()

    def _start(self, app: DesktopApp, display: Path) -> None:
        self.slices.write(DESKTOP_SLICE, self.settings.memory_mb)
        home = self._make_home(app)
        result = self._run(
            ["systemd-run", "--collect", f"--unit={app.unit}", f"--slice={DESKTOP_SLICE}"]
            + [f"--property={item}" for item in self._get_properties(app, home)]
            + [f"--setenv={item}" for item in self._get_environment(app, home, display)]
            + ["--", *app.command]
        )
        if result.returncode != 0:
            raise HarborError("desktop_app_failed", f"{app.title} did not start: {(result.stderr or '').strip()}", 500)

    def _get_properties(self, app: DesktopApp, home: Path) -> list[str]:
        return [
            f"Description={app.title} on this server's screen",
            f"User={self.settings.user}",
            # The compositor's group opens its socket; render opens the GPU.
            f"SupplementaryGroups={self.settings.compositor_group} render",
            f"WorkingDirectory={home}",
            f"RuntimeDirectory=harbor-desktop-{app.name}",
            "RuntimeDirectoryMode=0700",
            "NoNewPrivileges=yes",
            "PrivateTmp=yes",
            "ProtectSystem=strict",
            "ProtectHome=yes",
            f"ReadWritePaths={home}",
            # Web pages must not reach Pilot, Harbor or Box GUI behind nginx. Only DNS stays open.
            "IPAddressDeny=localhost",
            "IPAddressAllow=127.0.0.53",
            # When Harbor runs out of memory, a browser tab goes before a server app.
            "OOMScoreAdjust=500",
            "OOMPolicy=continue",
            "TimeoutStopSec=10",
        ]

    def _get_environment(self, app: DesktopApp, home: Path, display: Path) -> list[str]:
        return [
            f"HOME={home}",
            f"XDG_RUNTIME_DIR=/run/harbor-desktop-{app.name}",
            f"WAYLAND_DISPLAY={display}",
            f"PULSE_SERVER=unix:{display.parent}/pulse/native",
            "MOZ_ENABLE_WAYLAND=1",
        ]

    def _make_home(self, app: DesktopApp) -> Path:
        home = Path(self.settings.home_dir) / app.name
        home.parent.mkdir(mode=0o711, parents=True, exist_ok=True)
        home.parent.chmod(0o711)
        if not home.exists():
            try:
                owner = pwd.getpwnam(self.settings.user)
            except KeyError:
                raise Invalid("no_desktop_user", f"This server has no user named {self.settings.user}.") from None
            home.mkdir(mode=0o700)
            os.chown(home, owner.pw_uid, owner.pw_gid)
        return home

    def _move_window(self, action: str, app: DesktopApp) -> None:
        """Nothing to do when the window is gone or not there yet, so a failure is fine."""
        display = self._display
        if display:
            environment = {"WAYLAND_DISPLAY": str(display), "XDG_RUNTIME_DIR": str(display.parent)}
            self._run([self.settings.wlrctl, "toplevel", action, f"app_id:{app.window}"], env=environment)

    def _get(self, name: str) -> DesktopApp:
        app = next((app for app in self._installed if app.name == name), None)
        if app is None:
            raise NotFound(f"No desktop app named {name}.")
        return app

    @property
    def _installed(self) -> list[DesktopApp]:
        if not self.settings.runtime_dir:
            return []
        chosen = (CATALOG[name] for name in self.settings.apps if name in CATALOG)
        return [app for app in chosen if Path(app.command[0]).exists()]

    @property
    def _running(self) -> list[DesktopApp]:
        return [app for app in self._installed if self._is_running(app)]

    def _is_running(self, app: DesktopApp) -> bool:
        return self._run(["systemctl", "is-active", "--quiet", app.unit]).returncode == 0

    @property
    def _display(self) -> Path | None:
        """The compositor's socket. There is none while no screen is connected."""
        if not self.settings.runtime_dir:
            return None
        found = sorted(Path(self.settings.runtime_dir).glob("wayland-[0-9]"))
        return found[0] if found else None

    @property
    def _idle_mark(self) -> Path:
        """The desktop session keeps this file while nobody touches the screen and no video plays."""
        return Path(self.settings.runtime_dir) / "idle"

    def _run(self, argv: list[str], **options) -> subprocess.CompletedProcess:
        return self.runner(
            argv, shell=False, check=False, capture_output=True, text=True, timeout=TIMEOUT, **options
        )

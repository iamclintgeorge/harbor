from __future__ import annotations

import getpass
from types import SimpleNamespace

import pytest

from harbor.agent import desktop_apps
from harbor.agent.desktop_apps import DesktopApp, DesktopApps
from harbor.agent.slices import Slices
from harbor.core.errors import HarborError
from harbor.core.settings import DesktopSettings


class FakeSystem:
    def __init__(self):
        self.calls = []
        self.running = set()

    def __call__(self, argv, **options):
        self.calls.append(argv)
        if argv[:2] == ["systemctl", "is-active"]:
            return SimpleNamespace(returncode=0 if argv[-1] in self.running else 3, stderr="")
        if argv[0] == "systemd-run":
            self.running |= {item.split("=")[1] for item in argv if item.startswith("--unit=")}
        if argv[:2] == ["systemctl", "stop"]:
            self.running.discard(argv[-1])
        return SimpleNamespace(returncode=0, stderr="")


@pytest.fixture
def system():
    return FakeSystem()


@pytest.fixture
def desktop(tmp_path, system, monkeypatch):
    binary = tmp_path / "firefox-esr"
    binary.touch()
    firefox = DesktopApp("firefox", "Firefox", (str(binary),), "firefox-esr", "")
    monkeypatch.setattr(desktop_apps, "CATALOG", {"firefox": firefox})
    (tmp_path / "run").mkdir()
    (tmp_path / "run/wayland-0").touch()
    (tmp_path / "run/wayland-0.lock").touch()
    settings = DesktopSettings(
        runtime_dir=str(tmp_path / "run"), home_dir=str(tmp_path / "homes"), user=getpass.getuser()
    )
    return DesktopApps(settings, Slices(str(tmp_path), False), system)


def test_open_starts_the_app_under_harbors_slice_away_from_loopback(desktop, system, tmp_path):
    assert desktop.get_status()["apps"] == [{"name": "firefox", "title": "Firefox", "running": False}]
    desktop.open("firefox")
    command = next(argv for argv in system.calls if argv[0] == "systemd-run")
    assert "--slice=harbor-Desktop.slice" in command
    assert "--property=IPAddressDeny=localhost" in command
    assert f"--setenv=WAYLAND_DISPLAY={tmp_path}/run/wayland-0" in command
    assert (tmp_path / "homes/firefox").stat().st_mode & 0o777 == 0o700
    assert desktop.get_status()["apps"][0]["running"] is True


def test_open_again_focuses_the_window(desktop, system):
    desktop.open("firefox")
    desktop.open("firefox")
    assert [argv[0] for argv in system.calls].count("systemd-run") == 1
    assert system.calls[-1][1:] == ["toplevel", "focus", "app_id:firefox-esr"]


def test_hide_and_close_touch_only_running_apps(desktop, system):
    desktop.hide_all()
    desktop.close_all()
    assert all(argv[1] == "is-active" for argv in system.calls)
    desktop.open("firefox")
    desktop.hide_all()
    assert ["toplevel", "minimize", "app_id:firefox-esr"] in [argv[1:] for argv in system.calls]
    assert desktop.close_all()["apps"][0]["running"] is False


def test_open_needs_a_screen_and_a_known_app(desktop, tmp_path):
    with pytest.raises(HarborError, match="No desktop app"):
        desktop.open("steam")
    (tmp_path / "run/wayland-0").unlink()
    with pytest.raises(HarborError, match="Connect a screen"):
        desktop.open("firefox")


def test_servers_without_a_desktop_have_no_desktop_apps(system):
    desktop = DesktopApps(DesktopSettings(), Slices("/unused", False), system)
    assert desktop.get_status() == {"apps": [], "in_use": False}
    assert system.calls == []


def test_the_screen_is_in_use_until_the_session_marks_it_idle(desktop, tmp_path):
    assert desktop.get_status()["in_use"] is True
    (tmp_path / "run/idle").touch()
    assert desktop.get_status()["in_use"] is False

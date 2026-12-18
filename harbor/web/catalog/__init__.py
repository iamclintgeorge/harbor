from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path

from harbor.core.errors import NotFound, Unavailable
from harbor.core.settings import CatalogSettings
from harbor.web.catalog.runtipi import RuntipiApp

ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
STATE_FILE = "state.json"
GIT_TIMEOUT = 300


class Catalog:
    """Runtipi appstores cloned into the web user's state folder. Disposable: a sync rebuilds it."""

    def __init__(self, settings: CatalogSettings, runner=subprocess.run, architecture: str | None = None):
        self.settings = settings
        self.cache_dir = Path(settings.cache_dir)
        self.runner = runner
        self.architecture = architecture or ARCHITECTURES.get(platform.machine(), platform.machine())
        self._apps: dict[str, tuple[str, list[RuntipiApp]]] = {}
        self._sync_lock = threading.Lock()

    @property
    def repos(self) -> list[dict]:
        state = self._read_state()
        return [{"repo": repo, **state.get(repo, {"commit": None, "synced_at": None})} for repo in self.settings.repos]

    def sync(self) -> list[dict]:
        if not self._sync_lock.acquire(blocking=False):
            raise Unavailable("catalog_busy", "The catalog is already syncing.")
        try:
            state = self._read_state()
            for repo in self.settings.repos:
                state[repo] = {"commit": self._fetch(repo), "synced_at": _now()}
            self._write_state(state)
        finally:
            self._sync_lock.release()
        return self.repos

    def get_apps(self) -> list[tuple[dict, RuntipiApp]]:
        """(repo state, app) for every listable app, first repo first."""
        apps = []
        for repo in self.repos:
            if repo["commit"]:
                apps.extend((repo, app) for app in self._load_repo(repo["repo"], repo["commit"]))
        return apps

    def get_app(self, app_id: str) -> tuple[dict, RuntipiApp]:
        for repo, app in self.get_apps():
            if app.id == app_id:
                return repo, app
        raise NotFound(f"No catalog app named {app_id}.")

    def _load_repo(self, repo: str, commit: str) -> list[RuntipiApp]:
        cached = self._apps.get(repo)
        if cached and cached[0] == commit:
            return cached[1]
        apps_dir = self._checkout(repo) / "apps"
        folders = sorted(path for path in apps_dir.iterdir() if path.is_dir() and not path.is_symlink())
        apps = [app for app in (RuntipiApp.load(path, self.architecture) for path in folders) if app]
        self._apps[repo] = (commit, apps)
        return apps

    def _fetch(self, repo: str) -> str:
        checkout = self._checkout(repo)
        if (checkout / ".git").is_dir():
            self._git("-C", str(checkout), "fetch", "--depth", "1", "origin", "HEAD")
            self._git("-C", str(checkout), "reset", "--hard", "--quiet", "FETCH_HEAD")
        else:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            # Links in an untrusted repo are checked out as plain files, so reads can't escape it.
            self._git("clone", "--quiet", "--depth", "1", "-c", "core.symlinks=false", repo, str(checkout))
        return self._git("-C", str(checkout), "rev-parse", "HEAD").strip()

    def _git(self, *args: str) -> str:
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.cache_dir),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        try:
            result = self.runner(
                [self.settings.git, *args],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                env=environment,
                timeout=GIT_TIMEOUT,
            )
        except FileNotFoundError:
            raise Unavailable("git_missing", "git is not installed, so the catalog can't sync.") from None
        except subprocess.TimeoutExpired:
            raise Unavailable("catalog_timeout", "Syncing the catalog took too long.") from None
        if result.returncode != 0:
            raise Unavailable("catalog_sync_failed", f"git {args[0]} failed: {(result.stderr or '').strip()[-300:]}")
        return result.stdout

    def _checkout(self, repo: str) -> Path:
        return self.cache_dir / re.sub(r"[^a-z0-9]+", "-", repo.lower().removeprefix("https://")).strip("-")

    def _read_state(self) -> dict:
        path = self.cache_dir / STATE_FILE
        return json.loads(path.read_text()) if path.is_file() else {}

    def _write_state(self, state: dict) -> None:
        path = self.cache_dir / STATE_FILE
        temporary = path.with_name(f".{STATE_FILE}.tmp")
        temporary.write_text(json.dumps(state, indent=2))
        temporary.replace(path)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def host_timezone() -> str:
    """The server's IANA timezone, from /etc/timezone or the /etc/localtime link."""
    path = Path("/etc/timezone")
    if path.is_file():
        name = path.read_text().strip()
        if name:
            return name
    target = os.path.realpath("/etc/localtime")
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else "UTC"

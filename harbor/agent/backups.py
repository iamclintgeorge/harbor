from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from harbor import __version__
from harbor.agent.deployment import Deployment
from harbor.core.errors import Conflict, HarborError, Invalid, NotFound
from harbor.core.validation import SNAPSHOT_PATTERN, SNAPSHOT_SUFFIX, validate_snapshot

if TYPE_CHECKING:
    from harbor.agent.harbor import Harbor

SUFFIX = SNAPSHOT_SUFFIX
MANIFEST = "manifest.json"
APP_PREFIX = "app"
VOLUMES_PREFIX = "volumes"
PRE_RESTORE = ".harbor-pre-restore"
NIGHTLY_TIMER = "harbor-backup.timer"
RUNNING = {"running", "partial"}


class Backups:
    """Snapshots of one app: its folder (config, compose files, env, data/) and its named volumes.

    Tarballs live in <backups_dir>/<name>/, readable by the web group so the dashboard can offer
    downloads without streaming them through the socket. Storage roots are never included.
    """

    def __init__(self, harbor: Harbor, backups_dir: str, web_gid: int | None, runner=subprocess.run):
        self.harbor = harbor
        self.root = Path(backups_dir)
        self.web_gid = web_gid
        self.runner = runner

    def set_nightly(self, enabled: bool) -> None:
        """harbor-backup.timer snapshots every app at 02:00; install.sh installs it switched off."""
        timer = Path(self.harbor.settings.agent.systemd_dir) / NIGHTLY_TIMER
        if not timer.exists():
            raise Invalid("timer_missing", f"{NIGHTLY_TIMER} is not installed. Rerun install.sh.")
        action = ["enable", "--now"] if enabled else ["disable", "--now"]
        result = self.runner(["systemctl", *action, NIGHTLY_TIMER], shell=False, check=False, capture_output=True, text=True)
        if result.returncode != 0:
            raise Invalid("timer_failed", f"systemctl could not change {NIGHTLY_TIMER}: {(result.stderr or '').strip()}")

    def restore_nightly(self) -> None:
        """Switch the timer back on if the owner wants it but the system forgot, as after an OS update."""
        if self.harbor.router.preferences.get().backup_nightly:
            with contextlib.suppress(HarborError):
                self.set_nightly(True)

    def create(self, name: str, stop: bool = True) -> dict:
        deployment = self.harbor.get_existing_deployment(name)
        return self.harbor.run_locked(deployment.name, lambda: self._create(deployment, stop))

    def create_all(self, stop: bool = True) -> list[dict]:
        results = []
        for deployment in self.harbor.get_deployments():
            try:
                results.append(self.create(deployment.name, stop))
            except HarborError as error:
                results.append({"name": deployment.name, "error": error.message})
        return results

    def list(self, name: str | None = None) -> list[dict]:
        folders = [self.root / name] if name else sorted(path for path in self.root.glob("*") if path.is_dir())
        snapshots = [
            _describe(path) for folder in folders for path in sorted(folder.glob(f"harbor-*{SUFFIX}"), reverse=True)
        ]
        return [snapshot for snapshot in snapshots if snapshot]

    def delete(self, snapshot: str) -> dict:
        path = self.get_path(snapshot)
        path.unlink()
        return {"snapshot": snapshot, "deleted": True}

    def get_path(self, snapshot: str) -> Path:
        name, _stamp = validate_snapshot(snapshot)
        path = self.root / name / f"{snapshot}{SUFFIX}"
        if not path.is_file():
            raise NotFound(f"No snapshot named {snapshot}.")
        return path

    def restore(self, name: str, snapshot: str) -> dict:
        path = self.get_path(snapshot)
        if validate_snapshot(snapshot)[0] != name:
            raise Invalid("invalid_snapshot", f"{snapshot} is a snapshot of another app.")
        with tarfile.open(path, "r:gz") as archive:
            manifest = _read_manifest(archive, name)
            members = _check_members(archive)
        deployment = self.harbor.deployment(name)
        self.harbor.run_locked(name, lambda: _Restore(self.harbor, deployment, path, manifest, members).run())
        return self.harbor.get_status(deployment)

    def _create(self, deployment: Deployment, stop: bool) -> dict:
        docker = self.harbor.docker
        was_running = deployment.config["status"] in RUNNING
        if stop and was_running:
            docker.compose(deployment.project, deployment.path, "stop", log_path=deployment.log_path)
        try:
            return self._write(deployment, consistent=stop or not was_running)
        finally:
            if stop and was_running:
                docker.compose(deployment.project, deployment.path, "start", log_path=deployment.log_path)

    def _write(self, deployment: Deployment, consistent: bool) -> dict:
        docker = self.harbor.docker
        volumes = {volume: docker.get_volume_mountpoint(volume) for volume in docker.get_volumes(deployment.project)}
        manifest = {
            "harbor_version": __version__,
            "name": deployment.name,
            "created_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "consistent": consistent,
            "images": docker.get_images(deployment.project, deployment.path),
            "volumes": sorted(volumes),
        }
        folder = self._folder(deployment.name)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        target = folder / f"harbor-{deployment.name}-{stamp}{SUFFIX}"
        partial = target.with_name(target.name + ".partial")
        try:
            with tarfile.open(partial, "w:gz", compresslevel=6) as archive:
                _add_bytes(archive, MANIFEST, json.dumps(manifest, indent=2).encode())
                archive.add(deployment.path, APP_PREFIX)
                for volume, mountpoint in volumes.items():
                    archive.add(mountpoint, f"{VOLUMES_PREFIX}/{volume}")
            self._share(partial, 0o640)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        snapshot = _describe(target)
        self._prune(deployment.name)
        return snapshot

    def _folder(self, name: str) -> Path:
        for folder in (self.root, self.root / name):
            folder.mkdir(exist_ok=True, parents=True)
            self._share(folder, 0o750)
        return self.root / name

    def _share(self, path: Path, mode: int) -> None:
        """root:<web group>, so harbor-web can offer downloads; explicit because of the agent's UMask=0077."""
        path.chmod(mode)
        if self.web_gid is not None and os.geteuid() == 0:
            os.chown(path, 0, self.web_gid)

    def _prune(self, name: str) -> None:
        keep = self.harbor.router.preferences.get().backup_keep
        for old in sorted((self.root / name).glob(f"harbor-*{SUFFIX}"), reverse=True)[keep:]:
            old.unlink()


class _Restore:
    """Put a snapshot back. The current folder and volume contents are moved aside first and put back
    if the restored app does not come up running."""

    def __init__(self, harbor: Harbor, deployment: Deployment, path: Path, manifest: dict, members: list):
        self.harbor = harbor
        self.deployment = deployment
        self.path = path
        self.manifest = manifest
        self.members = members
        self.aside = Path(harbor.apps_dir).parent / "restore" / deployment.name
        self.volumes: dict[str, Path] = {}

    def run(self) -> None:
        docker = self.harbor.docker
        if self.deployment.exists:
            docker.compose(self.deployment.project, self.deployment.path, "stop", log_path=self.deployment.log_path)
        self._set_aside()
        try:
            self._extract_app()
            self._restore_host_config()
            docker.compose(self.deployment.project, self.deployment.path, "create", "--pull", "missing")
            self._extract_volumes()
            self.deployment.up()
            if self.deployment.config["status"] != "running":
                raise Conflict("restore_failed", "The restored app did not start. The previous version is back.")
        except BaseException:
            self._put_back()
            raise
        self._discard_aside()

    def _set_aside(self) -> None:
        shutil.rmtree(self.aside, ignore_errors=True)
        self.aside.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.deployment.path.exists():
            self.deployment.path.replace(self.aside)

    def _extract_app(self) -> None:
        members = [_strip(member, APP_PREFIX) for member in self.members if _is_under(member.name, APP_PREFIX)]
        _extract(self.path, self.deployment.path, members)
        self.deployment.path.chmod(0o700)

    def _restore_host_config(self) -> None:
        """The slice and route live outside the app folder, and remove() deletes them."""
        config = self.deployment.config
        self.harbor.slices.write_app(self.deployment.name, config["memory_mb"], config["cpus"])
        if config.get("subdomain"):
            self.harbor.router.apply(config)

    def _extract_volumes(self) -> None:
        docker = self.harbor.docker
        for volume in self.manifest["volumes"]:
            mountpoint = Path(docker.get_volume_mountpoint(volume))
            prefix = f"{VOLUMES_PREFIX}/{volume}"
            members = [_strip(member, prefix) for member in self.members if _is_under(member.name, prefix)]
            aside = mountpoint.with_name(mountpoint.name + PRE_RESTORE)
            shutil.rmtree(aside, ignore_errors=True)
            mountpoint.replace(aside)
            self.volumes[volume] = mountpoint
            _extract(self.path, mountpoint, members)

    def _put_back(self) -> None:
        docker = self.harbor.docker
        with contextlib.suppress(HarborError):
            docker.compose(self.deployment.project, self.deployment.path, "down", "--remove-orphans")
        for mountpoint in self.volumes.values():
            aside = mountpoint.with_name(mountpoint.name + PRE_RESTORE)
            shutil.rmtree(mountpoint, ignore_errors=True)
            aside.replace(mountpoint)
        shutil.rmtree(self.deployment.path, ignore_errors=True)
        if self.aside.exists():
            self.aside.replace(self.deployment.path)
            with contextlib.suppress(HarborError):
                self.deployment.up()

    def _discard_aside(self) -> None:
        shutil.rmtree(self.aside, ignore_errors=True)
        for mountpoint in self.volumes.values():
            shutil.rmtree(mountpoint.with_name(mountpoint.name + PRE_RESTORE), ignore_errors=True)


def _extract(path: Path, target: Path, members: list[tarfile.TarInfo | None]) -> None:
    """The "tar" filter keeps owners (app data needs them) and refuses any entry whose real path,
    links followed, leaves `target`."""
    try:
        with tarfile.open(path, "r:gz") as archive:
            archive.extractall(target, members=[member for member in members if member], filter="tar")
    except tarfile.FilterError as error:
        raise Invalid("unsafe_snapshot", f"The snapshot tried to write outside its folder: {error}") from None


def _read_manifest(archive: tarfile.TarFile, name: str) -> dict:
    try:
        manifest = json.load(archive.extractfile(MANIFEST))
    except (KeyError, TypeError, json.JSONDecodeError):
        raise Invalid("invalid_snapshot", "The snapshot has no readable manifest.") from None
    volumes = manifest.get("volumes") if isinstance(manifest, dict) else None
    if manifest.get("name") != name or not isinstance(volumes, list):
        raise Invalid("invalid_snapshot", "The snapshot's manifest doesn't match this app.")
    if not all(isinstance(volume, str) and re.match(r"^harbor-[a-z0-9_.-]+$", volume) for volume in volumes):
        raise Invalid("invalid_snapshot", "The snapshot lists a volume Harbor doesn't own.")
    return manifest


def _check_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """Refuse the whole snapshot if any entry could land outside its folder.

    Symlinks are kept as links (apps store them); extraction never follows them because the
    "tar" filter checks each destination's real path. Device files and fifos are skipped.
    """
    members = []
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise Invalid("unsafe_snapshot", f"The snapshot has an unsafe path: {member.name}")
        if member.islnk() and (PurePosixPath(member.linkname).is_absolute() or ".." in PurePosixPath(member.linkname).parts):
            raise Invalid("unsafe_snapshot", f"The snapshot has an unsafe hard link: {member.name}")
        if member.isdev() or member.isfifo():
            continue
        members.append(member)
    return members


def _is_under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(f"{prefix}/")


def _strip(member: tarfile.TarInfo, prefix: str) -> tarfile.TarInfo | None:
    """The member relative to `prefix`; hard links are rebased the same way."""
    relative = member.name[len(prefix) :].lstrip("/")
    if not relative:
        return None
    stripped = member.replace(name=relative, deep=False)
    if member.islnk():
        if not _is_under(member.linkname, prefix):
            raise Invalid("unsafe_snapshot", f"The snapshot links {member.name} across folders.")
        stripped = stripped.replace(linkname=member.linkname[len(prefix) :].lstrip("/"), deep=False)
    return stripped


def _add_bytes(archive: tarfile.TarFile, name: str, content: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(content)
    info.mtime = int(datetime.now(UTC).timestamp())
    info.mode = 0o600
    archive.addfile(info, io.BytesIO(content))


def _describe(path: Path) -> dict | None:
    match = SNAPSHOT_PATTERN.match(path.name.removesuffix(SUFFIX))
    if not match or not path.is_file():
        return None
    created = datetime.strptime(match["stamp"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    return {
        "snapshot": path.name.removesuffix(SUFFIX),
        "name": match["name"],
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "created_at": created.isoformat(),
    }

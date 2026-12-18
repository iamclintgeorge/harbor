from __future__ import annotations

import io
import json
import stat
import tarfile
from pathlib import Path

import pytest

from harbor.cli import _get_verb, _parser, _verb_args
from harbor.core.errors import HarborError
from tests.agent.test_deployments import deploy
from tests.conftest import wait_until_settled


@pytest.fixture
def app(harbor, runner, tmp_path):
    """whoami with a data file and a named volume holding one file."""
    volume = tmp_path / "volumes/harbor-whoami_cache/_data"
    volume.mkdir(parents=True)
    (volume / "cache.db").write_text("cached")
    runner.volumes = {"harbor-whoami_cache": str(volume)}
    deploy(harbor)
    wait_until_settled(harbor, "whoami")
    data = harbor.deployment("whoami").data_dir
    (data / "notes.txt").write_text("hello")
    return harbor.deployment("whoami"), volume


def members(path: str) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(path, "r:gz") as archive:
        return {member.name: member for member in archive.getmembers()}


def manifest(path: str) -> dict:
    with tarfile.open(path, "r:gz") as archive:
        return json.load(archive.extractfile("manifest.json"))


def test_snapshot_archives_folder_volumes_and_manifest(harbor, app, runner):
    snapshot = harbor.backups.create("whoami")
    assert snapshot["snapshot"].startswith("harbor-whoami-") and snapshot["path"].endswith(".tar.gz")
    names = members(snapshot["path"])
    assert {"app/harbor.toml", "app/docker-compose.json", "app/app.env", "app/data/notes.txt"} <= set(names)
    assert "volumes/harbor-whoami_cache/cache.db" in names
    info = manifest(snapshot["path"])
    assert info["name"] == "whoami" and info["volumes"] == ["harbor-whoami_cache"] and info["consistent"] is True
    assert info["images"][0]["image"] == "traefik/whoami:v1"
    assert stat.S_IMODE(Path(snapshot["path"]).stat().st_mode) == 0o640
    assert runner.commands()[-2:] == ["stop", "start"] or "stop" in runner.commands()


def test_running_app_is_stopped_while_archiving_unless_asked_not_to(harbor, app, runner):
    harbor.backups.create("whoami")
    assert runner.commands().count("stop") == 1 and runner.commands().count("start") == 1
    snapshot = harbor.backups.create("whoami", stop=False)
    assert runner.commands().count("stop") == 1
    assert manifest(snapshot["path"])["consistent"] is False


def test_retention_keeps_the_newest_and_partials_are_never_listed(harbor, app):
    folder = Path(harbor.settings.agent.backups_dir) / "whoami"
    folder.mkdir(parents=True)
    for day in ("01", "02", "03"):
        (folder / f"harbor-whoami-202501{day}T020000Z.tar.gz").write_bytes(b"x")
    (folder / "harbor-whoami-20250104T020000Z.tar.gz.partial").write_bytes(b"x")
    harbor.update_settings({"backup_keep": 2})
    newest = harbor.backups.create("whoami")
    listed = [item["snapshot"] for item in harbor.backups.list("whoami")]
    assert listed == [newest["snapshot"], "harbor-whoami-20250103T020000Z"]


def test_restore_puts_data_and_volumes_back(harbor, app, runner):
    deployment, volume = app
    snapshot = harbor.backups.create("whoami")["snapshot"]
    (deployment.data_dir / "notes.txt").unlink()
    (volume / "cache.db").write_text("changed")
    status = harbor.backups.restore("whoami", snapshot)
    assert status["name"] == "whoami"
    assert (deployment.data_dir / "notes.txt").read_text() == "hello"
    assert (volume / "cache.db").read_text() == "cached"
    assert deployment.config["status"] == "running"
    assert stat.S_IMODE(deployment.path.stat().st_mode) == 0o700
    assert not (Path(harbor.apps_dir).parent / "restore/whoami").exists()


def test_restore_brings_back_a_removed_app(harbor, app):
    deployment, _volume = app
    snapshot = harbor.backups.create("whoami")["snapshot"]
    harbor.remove("whoami", delete_data=True)
    harbor.backups.restore("whoami", snapshot)
    assert deployment.exists and (deployment.data_dir / "notes.txt").read_text() == "hello"


def test_failed_restore_puts_the_previous_version_back(harbor, app, runner):
    deployment, volume = app
    snapshot = harbor.backups.create("whoami")["snapshot"]
    (deployment.data_dir / "notes.txt").write_text("newer")
    (volume / "cache.db").write_text("newer")
    runner.failing = {"up"}
    with pytest.raises(HarborError) as error:
        harbor.backups.restore("whoami", snapshot)
    assert error.value.code == "restore_failed"
    assert (deployment.data_dir / "notes.txt").read_text() == "newer"
    assert (volume / "cache.db").read_text() == "newer"


def write_archive(path: Path, entries: list[tuple[tarfile.TarInfo, bytes]], name="whoami", volumes=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as archive:
        content = json.dumps({"name": name, "volumes": list(volumes)}).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
        for info, data in entries:
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def file_entry(name: str, data: bytes = b"x") -> tuple[tarfile.TarInfo, bytes]:
    return tarfile.TarInfo(name), data


def link_entry(name: str, target: str, hard=False) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE if hard else tarfile.SYMTYPE
    info.linkname = target
    return info, b""


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([file_entry("app/../../etc/cron.d/evil")], "unsafe path"),
        ([file_entry("/etc/passwd")], "unsafe path"),
        ([link_entry("app/data/link", "../../../etc/shadow", hard=True)], "unsafe hard link"),
    ],
)
def test_unsafe_snapshots_are_refused_before_anything_changes(harbor, app, entries, message):
    deployment, _volume = app
    path = Path(harbor.settings.agent.backups_dir) / "whoami/harbor-whoami-20270101T020000Z.tar.gz"
    write_archive(path, entries)
    with pytest.raises(HarborError, match=message):
        harbor.backups.restore("whoami", "harbor-whoami-20270101T020000Z")
    assert (deployment.data_dir / "notes.txt").read_text() == "hello"


def test_writing_through_a_symlink_in_the_snapshot_is_refused(harbor, app, tmp_path):
    deployment, _volume = app
    outside = tmp_path / "outside"
    outside.mkdir()
    entries = [
        file_entry("app/harbor.toml", deployment.path.joinpath("harbor.toml").read_bytes()),
        link_entry("app/data/escape", str(outside)),
        file_entry("app/data/escape/planted", b"evil"),
    ]
    path = Path(harbor.settings.agent.backups_dir) / "whoami/harbor-whoami-20270101T020000Z.tar.gz"
    write_archive(path, entries)
    with pytest.raises(HarborError, match="outside its folder"):
        harbor.backups.restore("whoami", "harbor-whoami-20270101T020000Z")
    assert list(outside.iterdir()) == []
    assert (deployment.data_dir / "notes.txt").read_text() == "hello"


def test_snapshot_names_and_owners_are_checked(harbor, app):
    with pytest.raises(HarborError, match="not a snapshot name"):
        harbor.backups.restore("whoami", "../../etc/passwd")
    path = Path(harbor.settings.agent.backups_dir) / "other/harbor-other-20270101T020000Z.tar.gz"
    write_archive(path, [], name="other")
    with pytest.raises(HarborError, match="another app"):
        harbor.backups.restore("whoami", "harbor-other-20270101T020000Z")
    with pytest.raises(HarborError, match="No snapshot"):
        harbor.backups.delete("harbor-whoami-20990101T000000Z")


def test_snapshot_all_reports_each_app(harbor, app):
    results = harbor.backups.create_all()
    assert [result["name"] for result in results] == ["whoami"] and "path" in results[0]


def test_nightly_timer_switch(harbor, tmp_path, runner):
    with pytest.raises(HarborError, match="not installed"):
        harbor.update_settings({"backup_nightly": True})
    systemd = tmp_path / "systemd"
    systemd.mkdir()
    (systemd / "harbor-backup.timer").write_text("")
    object.__setattr__(harbor.settings.agent, "systemd_dir", str(systemd))
    harbor.backups.runner = runner
    harbor.update_settings({"backup_nightly": True})
    assert runner.calls[-1] == ["systemctl", "enable", "--now", "harbor-backup.timer"]
    assert harbor.get_settings()["backup_nightly"] is True
    runner.calls.clear()
    harbor.prepare()
    assert ["systemctl", "enable", "--now", "harbor-backup.timer"] in runner.calls


@pytest.mark.parametrize(
    ("argv", "verb", "args"),
    [
        (["backup", "whoami"], "snapshot", {"name": "whoami", "stop": True}),
        (["backup", "--all", "--no-stop", "--json"], "snapshot_all", {"stop": False}),
        (["restore", "whoami", "harbor-whoami-20270101T020000Z"], "restore", {"name": "whoami", "snapshot": "harbor-whoami-20270101T020000Z"}),
        (["snapshots"], "snapshots", {}),
    ],
)
def test_cli_backup_commands(argv, verb, args):
    arguments = _parser().parse_args(argv)
    assert _get_verb(arguments) == verb and _verb_args(arguments) == args

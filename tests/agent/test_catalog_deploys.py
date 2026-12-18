from __future__ import annotations

import base64
import os
import stat

import pytest

from harbor.agent.compose_guard import ComposeGuard
from harbor.core.errors import HarborError
from harbor.core.validation import validate_files
from tests.agent.test_deployments import deploy
from tests.conftest import wait_until_settled, whoami_compose

SOURCE = {"type": "catalog", "repo": "https://github.com/runtipi/runtipi-appstore", "commit": "b" * 40, "app_id": "whoami"}


def seed(path, content=b"x", executable=False):
    return {"path": path, "content": base64.b64encode(content).decode(), "executable": executable}


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_catalog_deploy_records_source_and_seeds_files_readable_under_a_strict_umask(harbor):
    previous = os.umask(0o077)
    try:
        deploy(harbor, files=[seed("init.sh", b"echo hi\n", True), seed("conf/app.ini")], source=SOURCE)
    finally:
        os.umask(previous)
    status = wait_until_settled(harbor, "whoami")
    assert status["source"] == "catalog" and status["catalog_app"] == "whoami"
    data = harbor.deployment("whoami").data_dir
    assert (data / "init.sh").read_bytes() == b"echo hi\n"
    assert (data / "init.sh").stat().st_uid == os.getuid()
    assert mode(data) == 0o755 and mode(data / "init.sh") == 0o755
    assert mode(data / "conf") == 0o755 and mode(data / "conf/app.ini") == 0o644


def test_seeding_never_overwrites_kept_data(harbor):
    deployment = harbor.deployment("whoami")
    deployment.data_dir.mkdir(parents=True)
    (deployment.data_dir / "init.sh").write_text("mine")
    deploy(harbor, files=[seed("init.sh", b"theirs")])
    wait_until_settled(harbor, "whoami")
    assert (deployment.data_dir / "init.sh").read_text() == "mine"


def test_seeding_does_not_follow_links_a_container_left_in_data(harbor, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    data = harbor.deployment("whoami").data_dir
    data.mkdir(parents=True)
    (data / "conf").symlink_to(outside)
    (data / "init.sh").symlink_to(outside / "init.sh")
    with pytest.raises(HarborError, match=r"data/conf/app\.ini") as error:
        deploy(harbor, files=[seed("conf/app.ini")])
    assert error.value.code == "data_unsafe"
    assert not harbor.deployment("whoami").exists and (data / "conf").is_symlink()
    deploy(harbor, files=[seed("init.sh")])
    wait_until_settled(harbor, "whoami")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ([seed("../etc/passwd")], "safe relative path"),
        ([seed("/etc/passwd")], "safe relative path"),
        ([seed(".ssh/authorized_keys")], "safe relative path"),
        ([{"path": "a", "content": "!!!"}], "not base64"),
        ([seed("big", b"x" * (512 * 1024 + 1))], "512 KiB"),
        ([{"path": "a", "content": "", "mode": "777"}], "takes path"),
    ],
)
def test_bad_seed_files(files, message):
    with pytest.raises(HarborError, match=message):
        validate_files(files)


def test_bad_sources_are_refused(harbor):
    with pytest.raises(HarborError, match="40-character"):
        deploy(harbor, source={**SOURCE, "commit": "main"})
    with pytest.raises(HarborError, match="https"):
        deploy(harbor, source={**SOURCE, "repo": "file:///etc"})


def test_storage_roots_allow_binds_under_approved_folders(harbor, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    harbor.update_settings({"storage_roots": [str(media)]})
    guard = ComposeGuard(tmp_path / "app/data", harbor.router.preferences.get().storage_roots)
    compose = whoami_compose(volumes=[{"type": "bind", "source": str(media / "movies"), "target": "/movies"}])
    guard.check(compose)
    compose = whoami_compose(volumes=[{"type": "bind", "source": str(tmp_path), "target": "/all"}])
    with pytest.raises(HarborError, match="approved in Settings"):
        guard.check(compose)


@pytest.mark.parametrize("root", ["/", "/etc", "/var", "/var/lib/docker/volumes", "relative", "/nonexistent-folder"])
def test_dangerous_storage_roots_are_refused(harbor, root):
    with pytest.raises(HarborError):
        harbor.update_settings({"storage_roots": [root]})


def test_data_owner_creates_missing_bind_folders_for_that_user(harbor, runner):
    data = harbor.deployment("whoami").data_dir
    runner.resolved = whoami_compose(
        volumes=[
            {"type": "bind", "source": str(data / "n8n"), "target": "/home/node/.n8n"},
            {"type": "bind", "source": str(data / "init.sh"), "target": "/init.sh"},
            {"type": "volume", "source": "cache", "target": "/cache"},
        ]
    )
    owner = {"uid": os.getuid(), "gid": os.getgid()}
    deploy(harbor, files=[seed("init.sh")], data_owner=owner)
    wait_until_settled(harbor, "whoami")
    assert (data / "n8n").is_dir() and mode(data / "n8n") == 0o755
    assert (data / "init.sh").is_file()


def test_data_owner_is_validated(harbor):
    with pytest.raises(HarborError, match="between 0 and 65535"):
        deploy(harbor, data_owner={"uid": -1, "gid": 0})

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harbor.core.errors import HarborError
from harbor.core.settings import CatalogSettings, Settings
from harbor.web.app import create_app
from harbor.web.auth import SessionSigner
from harbor.web.catalog import Catalog
from harbor.web.catalog.forms import generate_random, get_fields, validate_values
from harbor.web.catalog.runtipi import RenderContext
from tests.web.test_web import FakeAgent, FakeLogin, sign_in

FIXTURE = Path(__file__).parents[1] / "fixtures/appstore"
REPO = "https://github.com/example/appstore"
COMMIT = "a" * 40


class FakeGit:
    """Answers git like a clone of the fixture appstore at COMMIT."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **options):
        self.calls.append(argv)
        if argv[1] == "clone":
            shutil.copytree(FIXTURE, argv[-1])
            (Path(argv[-1]) / ".git").mkdir()
        stdout = f"{COMMIT}\n" if "rev-parse" in argv else ""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")


@pytest.fixture
def catalog(tmp_path):
    instance = Catalog(CatalogSettings(repos=(REPO,), cache_dir=str(tmp_path / "catalog")), FakeGit(), "amd64")
    instance.sync()
    return instance


def context(**overrides):
    values = {
        "hostname": "notes-box.local",
        "host_port": 8500,
        "lan_ip": "192.168.1.20",
        "timezone": "Europe/Berlin",
        "architecture": "amd64",
    }
    return RenderContext(**{**values, **overrides})


def test_sync_clones_without_symlinks_and_records_the_commit(catalog):
    clone = next(argv for argv in catalog.runner.calls if argv[1] == "clone")
    assert "core.symlinks=false" in clone and clone[-2] == REPO
    assert catalog.repos == [{"repo": REPO, "commit": COMMIT, "synced_at": catalog.repos[0]["synced_at"]}]


def test_listing_skips_unavailable_and_other_architectures(catalog):
    listed = {app.id: app.problems for _repo, app in catalog.get_apps()}
    assert set(listed) == {"whoami", "notes", "takeover", "legacy"}
    assert listed["whoami"] == [] and listed["notes"] == []
    assert listed["legacy"] == ["Only Runtipi's older compose format is available for this app."]
    assert "Needs privileged access to the host, which Harbor doesn't allow." in listed["takeover"]
    assert "Mounts host folders outside its data folder." in listed["takeover"]


def test_render_maps_runtipi_variables_and_drops_traefik(catalog):
    _repo, app = catalog.get_app("whoami")
    rendered = app.render({}, context(hostname="192.168.1.20:8382", host_port=8382))
    compose = json.loads(rendered.compose)
    assert compose == {"services": {"whoami": {"image": "traefik/whoami:v1.10", "ports": ["8382:80"]}}}
    assert rendered.env["TZ"] == "Europe/Berlin"
    assert rendered.proxy == {"service": "whoami", "port": 80}


def test_render_multi_service_app(catalog):
    _repo, app = catalog.get_app("notes")
    rendered = app.render({"NOTES_ADMIN_EMAIL": "me@example.com", "NOTES_SIGNUPS": True}, context())
    services = json.loads(rendered.compose)["services"]
    assert services["notes"]["ports"] == ["8500:3000", "8501:9000/udp"]
    assert services["notes"]["volumes"] == ["${APP_DATA_DIR}/data/uploads:/uploads", "${ROOT_FOLDER_HOST}/media:/media:ro"]
    assert rendered.env["APP_DATA_DIR"] == "./data"
    assert services["notes"]["depends_on"] == {"notes-db": {"condition": "service_healthy"}}
    assert services["notes-db"]["healthcheck"] == {
        "test": "pg_isready -U $$POSTGRES_USER",
        "interval": "5s",
        "retries": 10,
        "start_period": "10s",
    }
    assert "ports" not in services["notes-db"]
    assert len(rendered.env["NOTES_DB_PASSWORD"]) == 24 and rendered.env["NOTES_SIGNUPS"] == "true"
    assert rendered.env["ROOT_FOLDER_HOST"] == "./data/storage"
    assert rendered.env["APP_DOMAIN"] == "notes-box.local"


def test_seed_files_skip_dotfiles_and_keep_the_executable_bit(catalog):
    _repo, app = catalog.get_app("notes")
    files = app.get_seed_files()
    assert [(item["path"], item["executable"]) for item in files] == [("data/init.sh", True)]
    assert base64.b64decode(files[0]["content"]) == b"#!/bin/sh\necho init\n"


def test_arm_override_picks_the_arm_image(tmp_path):
    catalog = Catalog(CatalogSettings(repos=(REPO,), cache_dir=str(tmp_path / "c")), FakeGit(), "arm64")
    catalog.sync()
    _repo, app = catalog.get_app("notes")
    rendered = app.render({"NOTES_ADMIN_EMAIL": "me@example.com"}, context(architecture="arm64"))
    assert json.loads(rendered.compose)["services"]["notes"]["image"] == "example/notes-arm64:2.0"
    assert {item.id for _repo, item in catalog.get_apps()} >= {"armonly"}


def test_form_fields_and_values():
    fields = get_fields(json.loads((FIXTURE / "apps/notes/config.json").read_text())["form_fields"])
    by_key = {field["env_variable"]: field for field in fields}
    assert len(by_key["NOTES_SECRET"]["default"]) == 16
    assert by_key["NOTES_THEME"]["type"] == "text" and "colour" in by_key["NOTES_THEME"]["warning"]
    form = json.loads((FIXTURE / "apps/notes/config.json").read_text())["form_fields"]
    with pytest.raises(HarborError, match="required"):
        validate_values(form, {})
    with pytest.raises(HarborError, match="valid email"):
        validate_values(form, {"NOTES_ADMIN_EMAIL": "nope"})
    with pytest.raises(HarborError, match="on or off"):
        validate_values(form, {"NOTES_ADMIN_EMAIL": "a@b.co", "NOTES_SIGNUPS": "yes"})


@pytest.mark.parametrize(("encoding", "alphabet"), [("hex", "0123456789abcdef"), (None, None)])
def test_random_values_honour_length_and_encoding(encoding, alphabet):
    value = generate_random({"min": 40, "encoding": encoding})
    assert len(value) == 40
    if alphabet:
        assert set(value) <= set(alphabet)
    else:
        assert value.isalnum()


class CatalogAgent(FakeAgent):
    def __init__(self, nginx=True):
        super().__init__()
        self.nginx = nginx

    def call(self, verb, **args):
        if verb == "settings_get":
            return {
                "hostname_pattern": "{label}-box.local",
                "nginx": self.nginx,
                "lan_ip": "192.168.1.20",
                "storage_roots": ["/srv/media"],
            }
        return super().call(verb, **args)


@pytest.fixture
def web(catalog):
    agent = CatalogAgent()
    app = create_app(Settings(), agent=agent, pilot_login=FakeLogin(), sessions=SessionSigner("s", 60), catalog=catalog)
    client = app.test_client()
    sign_in(client)
    return client, agent


def test_catalog_routes(web):
    client, _agent = web
    listing = client.get("/api/v1/catalog").json["data"]
    assert listing["repos"][0]["commit"] == COMMIT
    assert {app["id"] for app in listing["apps"]} == {"whoami", "notes", "takeover", "legacy"}
    detail = client.get("/api/v1/catalog/apps/notes").json["data"]
    assert detail["uses_storage"] is True and len(detail["fields"]) == 5
    assert client.get("/api/v1/catalog/apps/whoami/logo").data == b"PNG"
    assert client.get("/api/v1/catalog/apps/armonly").status_code == 404


def test_install_deploys_through_the_agent_with_a_hostname(web):
    client, agent = web
    body = {"name": "notes", "values": {"NOTES_ADMIN_EMAIL": "me@example.com"}, "hostname": True, "memory_mb": 1024,
            "storage_root": "/srv/media"}
    assert client.post("/api/v1/catalog/apps/notes/install", json=body).status_code == 201
    verb, args = agent.calls[-1]
    assert verb == "deploy"
    assert args["subdomain"] == "notes" and args["proxy"] == {"service": "notes", "port": 3000}
    assert args["source"] == {"type": "catalog", "repo": REPO, "commit": COMMIT, "app_id": "notes"}
    assert args["env"]["APP_DOMAIN"] == "notes-box.local" and args["env"]["ROOT_FOLDER_HOST"] == "/srv/media"
    assert args["memory_mb"] == 1024 and [item["path"] for item in args["files"]] == ["data/init.sh"]
    assert args["data_owner"] == {"uid": 1000, "gid": 1000}


def test_install_without_hostname_uses_ip_and_port(web):
    client, agent = web
    client.post("/api/v1/catalog/apps/whoami/install", json={"host_port": 9090})
    args = agent.calls[-1][1]
    assert "proxy" not in args and args["env"]["APP_DOMAIN"] == "192.168.1.20:9090"
    assert json.loads(args["compose"])["services"]["whoami"]["ports"] == ["9090:80"]


def test_install_refusals(web):
    client, _agent = web
    assert client.post("/api/v1/catalog/apps/takeover/install", json={}).json["errors"][0]["code"] == "app_unsupported"
    response = client.post("/api/v1/catalog/apps/whoami/install", json={"storage_root": "/etc"})
    assert response.json["errors"][0]["code"] == "invalid_storage"
    response = client.post("/api/v1/catalog/apps/whoami/install", json={"host_port": "80"})
    assert response.json["errors"][0]["code"] == "invalid_port"

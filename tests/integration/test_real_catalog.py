from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from harbor.agent.compose_guard import ComposeGuard
from harbor.agent.docker import Docker
from harbor.core.errors import HarborError
from harbor.core.settings import CatalogSettings
from harbor.web.catalog import Catalog
from harbor.web.catalog.runtipi import RenderContext

pytestmark = pytest.mark.integration
CACHE = os.environ.get("HARBOR_CATALOG_CACHE")


SAMPLES = {
    "email": "owner@example.com",
    "url": "https://example.com",
    "fqdn": "example.com",
    "ip": "192.168.1.20",
    "fqdnip": "example.com",
}


def sample_values(fields: list[dict]) -> dict:
    """A value for every field, the way an owner would fill the install form."""
    values = {}
    for field in fields:
        if field["options"]:
            values[field["env_variable"]] = field["options"][0]["value"]
        elif field["type"] == "boolean":
            values[field["env_variable"]] = False
        elif field["type"] == "number":
            values[field["env_variable"]] = field["min"] or 1
        elif field["type"] != "random":
            minimum = int(field["min"] or 1)
            values[field["env_variable"]] = SAMPLES.get(field["type"], "harbor-test-value".ljust(minimum, "x"))
    return values


@pytest.mark.skipif(not CACHE, reason="set HARBOR_CATALOG_CACHE to a synced catalog folder")
def test_every_installable_app_renders_resolves_and_passes_the_guard():
    """Render each app the store offers, resolve it with the real `docker compose config`, then guard it."""
    catalog = Catalog(CatalogSettings(cache_dir=CACHE))
    docker = Docker("docker")
    failures = {}
    apps = [app for _repo, app in catalog.get_apps() if not app.problems]
    for app in apps:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            context = RenderContext(f"{app.id}-box.local", int(app.config["port"]), "192.168.1.20", "UTC", "amd64")
            try:
                rendered = app.render(sample_values(app.get_detail()["fields"]), context)
                resolved = docker.resolve(f"harbor-{app.id}", project, rendered.compose, rendered.env, None)
                ComposeGuard(project / "data").check(resolved)
            except HarborError as error:
                failures[app.id] = error.message.splitlines()[-1]
            except Exception as error:
                failures[app.id] = f"{type(error).__name__}: {error}"
    assert not failures, f"{len(failures)} of {len(apps)} failed: {failures}"

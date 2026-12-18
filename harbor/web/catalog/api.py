from __future__ import annotations

from flask import Blueprint, current_app, send_file

from harbor.core.errors import Invalid, NotFound
from harbor.web.api import agent, ok, read_body
from harbor.web.catalog import Catalog, host_timezone
from harbor.web.catalog.runtipi import RenderContext

catalog_api = Blueprint("catalog_api", __name__, url_prefix="/api/v1/catalog")


def catalog() -> Catalog:
    return current_app.extensions["harbor_catalog"]


@catalog_api.get("")
def list_apps():
    apps = [{**app.get_summary(), "repo": repo["repo"]} for repo, app in catalog().get_apps()]
    return ok({"repos": catalog().repos, "apps": apps})


@catalog_api.post("/sync")
def sync():
    return ok({"repos": catalog().sync()})


@catalog_api.get("/apps/<app_id>")
def get_app(app_id: str):
    repo, app = catalog().get_app(app_id)
    return ok({**app.get_detail(), "repo": repo["repo"], "commit": repo["commit"]})


@catalog_api.get("/apps/<app_id>/logo")
def get_logo(app_id: str):
    _repo, app = catalog().get_app(app_id)
    if app.logo_path is None:
        raise NotFound(f"{app_id} has no logo.")
    return send_file(app.logo_path, max_age=86400)


@catalog_api.post("/apps/<app_id>/install")
def install(app_id: str):
    """Render the catalog app into a compose file and deploy it like a pasted one."""
    body = read_body()
    repo, app = catalog().get_app(app_id)
    if app.problems:
        raise Invalid("app_unsupported", app.problems[0])
    settings = agent().call("settings_get")
    name = str(body.get("name") or app_id)
    host_port = _host_port(body.get("host_port", app.config.get("port")))
    label = str(body.get("subdomain") or name)
    use_hostname = body.get("hostname") is True and bool(settings["hostname_pattern"]) and settings["nginx"]
    context = RenderContext(
        hostname=settings["hostname_pattern"].format(label=label) if use_hostname else f"{settings['lan_ip']}:{host_port}",
        host_port=host_port,
        lan_ip=settings["lan_ip"] or "127.0.0.1",
        timezone=host_timezone(),
        architecture=catalog().architecture,
        storage_root=_storage_root(body.get("storage_root"), settings["storage_roots"]),
    )
    rendered = app.render(body.get("values") or {}, context)
    args = {
        "name": name,
        "compose": rendered.compose,
        "env": rendered.env,
        "files": rendered.files,
        "source": {"type": "catalog", "repo": repo["repo"], "commit": repo["commit"], "app_id": app.id},
        "data_owner": app.data_owner,
        **{key: body[key] for key in ("memory_mb", "cpus") if key in body},
        **({"gpu": True} if body.get("gpu") is True else {}),
    }
    if use_hostname:
        args.update(subdomain=label, proxy=rendered.proxy)
    return ok(agent().call("deploy", **args), 201)


def _host_port(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise Invalid("invalid_port", "The port must be a number between 1 and 65535.")
    return value


def _storage_root(value: object, approved: list[str]) -> str | None:
    if not value:
        return None
    if value not in approved:
        raise Invalid("invalid_storage", "Pick a storage folder approved in Settings.")
    return str(value)

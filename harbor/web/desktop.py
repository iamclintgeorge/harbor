"""Desktop apps: programs on the server's own screen. Box GUI opens them."""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, request, send_file

from harbor.agent.desktop_apps import CATALOG
from harbor.core.errors import HarborError, NotFound
from harbor.web.api import LOOPBACK, agent, ok

CLOSE_PATH = "/api/v1/desktop/close"

desktop_api = Blueprint("desktop", __name__, url_prefix="/api/v1/desktop")


@desktop_api.get("/apps")
def list_apps():
    return ok(agent().call("desktop_list"))


@desktop_api.post("/apps/<name>/open")
def open_app(name: str):
    return ok(agent().call("desktop_open", name=name))


@desktop_api.get("/apps/<name>/logo")
def get_logo(name: str):
    app = CATALOG.get(name)
    if app is None or not Path(app.logo).is_file():
        raise NotFound(f"{name} has no logo.")
    return send_file(app.logo, mimetype="image/png", max_age=86400)


@desktop_api.post("/hide")
def hide_apps():
    return ok(agent().call("desktop_hide"))


@desktop_api.post("/close")
def close_apps():
    """Works without a session, because the screen locks when the session has already ended. Only for
    programs on this server: nginx adds X-Real-IP to everything it passes on."""
    if request.remote_addr not in LOOPBACK or request.headers.get("X-Real-IP"):
        raise HarborError("forbidden", "Only this server can close its desktop apps.", 403)
    return ok(agent().call("desktop_close"))

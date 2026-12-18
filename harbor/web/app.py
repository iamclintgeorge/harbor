from __future__ import annotations

from pathlib import Path

from flask import Flask, current_app, jsonify, request, send_from_directory

from harbor.core.client import AgentClient
from harbor.core.errors import HarborError
from harbor.core.settings import Settings
from harbor.web.api import api
from harbor.web.auth import SESSION_COOKIE, PilotLogin, SessionSigner
from harbor.web.catalog import Catalog
from harbor.web.catalog.api import catalog_api
from harbor.web.desktop import CLOSE_PATH, desktop_api

STATIC_DIR = Path(__file__).parent / "static"
PUBLIC_ROUTES = {("GET", "/api/v1/session"), ("POST", "/api/v1/session"), ("POST", CLOSE_PATH)}


def create_app(
    settings: Settings | None = None, agent=None, pilot_login=None, sessions=None, catalog=None
) -> Flask:
    settings = settings or Settings.load()
    app = Flask(__name__, static_folder=None)
    app.extensions["harbor_settings"] = settings
    app.extensions["harbor_agent"] = agent or AgentClient(settings.agent.socket_path)
    app.extensions["harbor_pilot_login"] = pilot_login or PilotLogin(*settings.web.pilot_admin_urls)
    app.extensions["harbor_sessions"] = sessions or SessionSigner.from_file(
        settings.web.secret_path, settings.web.session_hours * 3600
    )
    app.extensions["harbor_catalog"] = catalog or Catalog(settings.catalog)
    app.register_blueprint(api)
    app.register_blueprint(catalog_api)
    app.register_blueprint(desktop_api)
    app.before_request(_guard_api)
    app.register_error_handler(HarborError, _harbor_error)
    app.add_url_rule("/", "index", _spa)
    app.add_url_rule("/<path:path>", "spa", _spa)
    return app


def _guard_api() -> None:
    if not request.path.startswith("/api/"):
        return
    if request.method not in {"GET", "HEAD"} and not request.is_json:
        # A cross-site form cannot send JSON without a CORS preflight, so this blocks CSRF.
        raise HarborError("bad_request", "Send JSON with Content-Type: application/json.", 415)
    is_public = (request.method, request.path) in PUBLIC_ROUTES
    if not is_public and not current_app.extensions["harbor_sessions"].is_valid(
        request.cookies.get(SESSION_COOKIE)
    ):
        raise HarborError("not_authenticated", "Sign in to continue.", 401)


def _harbor_error(error: HarborError):
    # frappe-ui's data layer reads errors from `errors[0]`.
    body = {"errors": [{"type": "Error", "title": error.code, "code": error.code, "message": error.message}]}
    return jsonify(body), error.status


def _spa(path: str = ""):
    if path.startswith("api/"):
        return jsonify({"errors": [{"type": "Error", "code": "not_found", "message": "Not found."}]}), 404
    if path and (STATIC_DIR / path).is_file():
        return send_from_directory(STATIC_DIR, path)
    if not (STATIC_DIR / "index.html").is_file():
        return "Harbor's dashboard is not built. Run `npm run build` in frontend/.", 503
    return send_from_directory(STATIC_DIR, "index.html")

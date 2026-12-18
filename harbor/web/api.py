from __future__ import annotations

import json
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file

from harbor.core.errors import HarborError, Invalid, NotFound
from harbor.core.validation import SNAPSHOT_SUFFIX, validate_snapshot
from harbor.web.auth import SESSION_COOKIE

api = Blueprint("api", __name__, url_prefix="/api/v1")
DEPLOY_KEYS = ("name", "compose", "env", "memory_mb", "cpus", "subdomain", "proxy", "validate_only", "gpu")
SETTINGS_KEYS = (
    "lan_name",
    "lan_enabled",
    "hostname_style",
    "storage_roots",
    "base_domain",
    "letsencrypt_email",
    "dashboard_public",
    "backup_keep",
    "backup_nightly",
)
LOOPBACK = frozenset({"127.0.0.1", "::1"})


def ok(data: object, status: int = 200):
    return jsonify({"data": data}), status


def agent():
    return current_app.extensions["harbor_agent"]


@api.get("/session")
def get_session():
    signer = current_app.extensions["harbor_sessions"]
    return ok({"authenticated": signer.is_valid(request.cookies.get(SESSION_COOKIE))})


@api.post("/session")
def create_session():
    body = read_body()
    login = current_app.extensions["harbor_pilot_login"]
    result = login.verify(str(body.get("password", "")), str(body.get("otp", "")), get_client_ip())
    response, status = ok(
        {"authenticated": result.authenticated, "two_factor_required": result.two_factor_required}
    )
    if result.authenticated:
        settings = current_app.extensions["harbor_settings"].web
        response.set_cookie(
            SESSION_COOKIE,
            current_app.extensions["harbor_sessions"].issue(),
            max_age=settings.session_hours * 3600,
            httponly=True,
            samesite="Strict",
            secure=settings.secure_cookie or is_https(),
        )
    return response, status


@api.delete("/session")
def delete_session():
    response, status = ok({"authenticated": False})
    response.delete_cookie(SESSION_COOKIE)
    return response, status


@api.get("/agent")
def get_agent():
    return ok(agent().call("ping"))


@api.get("/budget")
def get_budget():
    return ok(agent().call("budget"))


@api.get("/settings")
def get_settings():
    return ok(agent().call("settings_get"))


@api.put("/settings")
def update_settings():
    body = read_body()
    return ok(agent().call("settings_set", **{key: body[key] for key in SETTINGS_KEYS if key in body}))


@api.get("/deployments")
def list_deployments():
    return ok(agent().call("list"))


@api.post("/deployments")
def create_deployment():
    body = read_body()
    result = agent().call("deploy", **{key: body[key] for key in DEPLOY_KEYS if key in body})
    return ok(result, 200 if body.get("validate_only") else 201)


@api.get("/deployments/<name>")
def get_deployment(name: str):
    return ok(agent().call("status", name=name))


@api.post("/deployments/<name>/start")
def start_deployment(name: str):
    return ok(agent().call("start", name=name))


@api.post("/deployments/<name>/stop")
def stop_deployment(name: str):
    return ok(agent().call("stop", name=name))


@api.put("/deployments/<name>/public")
def set_public(name: str):
    return ok(agent().call("route_set", name=name, public=read_body().get("public") is True))


@api.get("/deployments/<name>/public")
def get_public(name: str):
    return ok(agent().call("cert_status", name=name))


@api.put("/deployments/<name>/gpu")
def set_gpu(name: str):
    return ok(agent().call("hardware_set", name=name, gpu=read_body().get("gpu") is True))


@api.get("/hardware")
def get_hardware():
    return ok(agent().call("hardware"))


@api.post("/hardware/zram")
def enable_zram():
    body = read_body()
    return ok(agent().call("zram_enable", **{key: body[key] for key in ("size_percent", "algorithm") if key in body}))


@api.delete("/hardware/zram")
def disable_zram():
    return ok(agent().call("zram_disable"))


@api.get("/deployments/<name>/backups")
def list_backups(name: str):
    return ok(agent().call("snapshots", name=name))


@api.post("/deployments/<name>/backups")
def create_backup(name: str):
    return ok(agent().call("snapshot", name=name, stop=read_body().get("stop", True) is not False), 201)


@api.post("/deployments/<name>/backups/<snapshot>/restore")
def restore_backup(name: str, snapshot: str):
    return ok(agent().call("restore", name=name, snapshot=snapshot))


@api.delete("/deployments/<name>/backups/<snapshot>")
def delete_backup(name: str, snapshot: str):
    _snapshot_path(name, snapshot)
    return ok(agent().call("snapshot_delete", snapshot=snapshot))


@api.get("/deployments/<name>/backups/<snapshot>/download")
def download_backup(name: str, snapshot: str):
    """Read straight from disk: snapshots are root:harbor 0640, so the web user can read but not change them."""
    path = _snapshot_path(name, snapshot)
    return send_file(path, as_attachment=True, download_name=path.name, mimetype="application/gzip")


@api.post("/deployments/<name>/update")
def update_deployment(name: str):
    return ok(agent().call("update", name=name))


@api.get("/stats")
def get_stats():
    return ok(agent().call("stats"))


@api.get("/deployments/<name>/stats")
def get_deployment_stats(name: str):
    return ok(agent().call("stats", name=name, containers=True))


@api.get("/deployments/<name>/logs")
def get_logs(name: str):
    return ok(agent().call("logs", name=name, **_log_args()))


@api.get("/deployments/<name>/logs/stream")
def stream_logs(name: str):
    """Server-sent events relayed from the agent. Closing the browser tab closes the agent stream."""
    events = agent().stream("logs", name=name, follow=True, **_log_args())
    next(events)  # The opening heartbeat, or the agent's error before any HTTP response is sent.
    return Response(
        _sse(events),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api.delete("/deployments/<name>")
def remove_deployment(name: str):
    delete_data = request.args.get("delete_data") == "1"
    return ok(agent().call("remove", name=name, delete_data=delete_data))


def _snapshot_path(name: str, snapshot: str) -> Path:
    owner, _stamp = validate_snapshot(snapshot)
    if owner != name:
        raise Invalid("invalid_snapshot", f"{snapshot} is a snapshot of another app.")
    path = Path(current_app.extensions["harbor_settings"].agent.backups_dir) / name / f"{snapshot}{SNAPSHOT_SUFFIX}"
    if not path.is_file():
        raise NotFound(f"No snapshot named {snapshot}.")
    return path


def _log_args() -> dict:
    args = {"tail": request.args.get("tail", 200, type=int)}
    if request.args.get("service"):
        args["service"] = request.args["service"]
    return args


def _sse(events):
    try:
        for event in events:
            yield ": ping\n\n" if event is None else f"data: {json.dumps(event)}\n\n"
        yield "event: done\ndata: {}\n\n"
    except HarborError as error:
        yield f"event: error\ndata: {json.dumps(error.to_dict())}\n\n"
    finally:
        events.close()


def is_https() -> bool:
    """Reached over HTTPS through nginx on this host, which sets X-Forwarded-Proto."""
    return request.remote_addr in LOOPBACK and request.headers.get("X-Forwarded-Proto") == "https"


def get_client_ip() -> str:
    """The browser's address. Only nginx on this host may set it through X-Real-IP."""
    peer = request.remote_addr or ""
    if peer in LOOPBACK and request.headers.get("X-Real-IP"):
        return request.headers["X-Real-IP"]
    return peer


def read_body() -> dict:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise Invalid("bad_request", "Send a JSON object.")
    return body

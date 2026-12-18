from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from harbor.core.errors import HarborError
from harbor.core.settings import Settings
from harbor.web.app import create_app
from harbor.web.auth import LoginResult, PilotLogin, SessionSigner


class FakeAgent:
    def __init__(self):
        self.calls = []

    def call(self, verb, **args):
        self.calls.append((verb, args))
        if verb == "status" and args["name"] == "missing":
            raise HarborError("not_found", "No app named missing.", 404)
        return {"verb": verb}

    def stream(self, verb, **args):
        self.calls.append((verb, args))
        if args["name"] == "missing":
            raise HarborError("not_found", "No app named missing.", 404)
        self.closed = False
        try:
            yield None
            yield {"line": "GET /"}
            yield None
            raise HarborError("agent_timeout", "Harbor's host agent stopped sending.", 503)
        finally:
            self.closed = True


class FakeLogin:
    def __init__(self, result: LoginResult | None = None):
        self.result = result or LoginResult(True)
        self.seen = []

    def verify(self, password, otp, client_ip):
        self.seen.append((password, otp, client_ip))
        if password == "wrong":
            raise HarborError("invalid_credentials", "Incorrect password.", 401)
        return self.result


@pytest.fixture
def agent():
    return FakeAgent()


@pytest.fixture
def login():
    return FakeLogin()


@pytest.fixture
def client(agent, login):
    app = create_app(Settings(), agent=agent, pilot_login=login, sessions=SessionSigner("test-secret", 3600))
    return app.test_client()


def sign_in(client):
    response = client.post("/api/v1/session", json={"password": "right"})
    assert response.status_code == 200
    return response


def test_api_requires_a_session(client):
    response = client.get("/api/v1/deployments")
    assert response.status_code == 401
    assert response.json["errors"][0]["code"] == "not_authenticated"


def test_login_sets_strict_http_only_cookie(client, login):
    response = sign_in(client)
    cookie = response.headers["Set-Cookie"]
    assert "harbor_sid=" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert login.seen == [("right", "", "127.0.0.1")]
    assert client.get("/api/v1/session").json == {"data": {"authenticated": True}}
    assert client.get("/api/v1/deployments").json == {"data": {"verb": "list"}}


def test_two_factor_passes_through_without_a_cookie(agent):
    login = FakeLogin(LoginResult(False, two_factor_required=True))
    app = create_app(Settings(), agent=agent, pilot_login=login, sessions=SessionSigner("s", 60))
    response = app.test_client().post("/api/v1/session", json={"password": "right"})
    assert response.json["data"]["two_factor_required"] is True
    assert "Set-Cookie" not in response.headers


def test_wrong_password_uses_error_envelope(client):
    response = client.post("/api/v1/session", json={"password": "wrong"})
    assert response.status_code == 401
    assert response.json["errors"][0]["message"] == "Incorrect password."


def test_writes_require_json(client):
    sign_in(client)
    response = client.post("/api/v1/deployments", data="name=x")
    assert response.status_code == 415


def test_deploy_forwards_only_known_keys(client, agent):
    sign_in(client)
    body = {"name": "web", "compose": "x", "env": {}, "memory_mb": 256, "cpus": 1, "path": "/etc"}
    response = client.post("/api/v1/deployments", json=body)
    assert response.status_code == 201
    assert agent.calls[-1] == (
        "deploy",
        {"name": "web", "compose": "x", "env": {}, "memory_mb": 256, "cpus": 1},
    )


def test_lifecycle_routes_map_to_verbs(client, agent):
    sign_in(client)
    client.post("/api/v1/deployments/web/stop", json={})
    client.post("/api/v1/deployments/web/start", json={})
    client.delete("/api/v1/deployments/web?delete_data=1", json={})
    assert agent.calls[-3:] == [
        ("stop", {"name": "web"}),
        ("start", {"name": "web"}),
        ("remove", {"name": "web", "delete_data": True}),
    ]
    assert client.get("/api/v1/deployments/missing").status_code == 404


def test_logout_clears_cookie(client):
    sign_in(client)
    client.delete("/api/v1/session", json={})
    assert client.get("/api/v1/deployments").status_code == 401


def test_forged_cookie_is_rejected(client):
    client.set_cookie("harbor_sid", SessionSigner("other-secret", 3600).issue())
    assert client.get("/api/v1/deployments").status_code == 401


class FakePilot(BaseHTTPRequestHandler):
    requests: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakePilot.requests.append(("POST", body, self.headers.get("X-Real-IP")))
        if body["password"] != "right":
            self._reply(401, {"error": {"code": "invalid_credentials", "message": "Incorrect password."}})
        elif body["otp"] == "" and body["password"] == "right" and self.server.two_factor:
            self._reply(200, {"authenticated": False, "two_factor_required": True})
        else:
            self._reply(201, {"authenticated": True}, cookie="sid=pilot-token; HttpOnly; Path=/")

    def do_DELETE(self):
        FakePilot.requests.append(("DELETE", self.headers.get("Cookie"), None))
        self._reply(204, None)

    def _reply(self, status, body, cookie=None):
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def pilot():
    FakePilot.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePilot)
    server.two_factor = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_pilot_login_success_revokes_pilot_session(pilot):
    result = PilotLogin(f"http://127.0.0.1:{pilot.server_port}").verify("right", "", "203.0.113.9")
    assert result.authenticated
    assert FakePilot.requests == [
        ("POST", {"password": "right", "otp": ""}, "203.0.113.9"),
        ("DELETE", "sid=pilot-token", None),
    ]


def test_pilot_login_two_factor_and_failure(pilot):
    pilot.two_factor = True
    login = PilotLogin(f"http://127.0.0.1:{pilot.server_port}")
    assert login.verify("right", "", "1.1.1.1") == LoginResult(False, two_factor_required=True)
    with pytest.raises(HarborError, match="Incorrect password") as error:
        login.verify("wrong", "", "1.1.1.1")
    assert error.value.status == 401


def test_pilot_unreachable():
    with pytest.raises(HarborError, match="Couldn't reach Pilot"):
        PilotLogin("http://127.0.0.1:1", timeout=1).verify("x", "", "1.1.1.1")


def test_pilot_login_tries_the_next_address_when_nothing_listens(pilot):
    login = PilotLogin("http://127.0.0.1:1", f"http://127.0.0.1:{pilot.server_port}")
    assert login.verify("right", "", "1.1.1.1").authenticated


def test_secret_file_is_created_private(tmp_path):
    SessionSigner.from_file(str(tmp_path / "web/secret"), 60)
    assert oct((tmp_path / "web/secret").stat().st_mode)[-3:] == "600"
    assert SessionSigner.from_file(str(tmp_path / "web/secret"), 60).is_valid(
        SessionSigner.from_file(str(tmp_path / "web/secret"), 60).issue()
    )


def test_settings_routes_forward_only_known_keys(client, agent):
    sign_in(client)
    assert client.get("/api/v1/settings").json == {"data": {"verb": "settings_get"}}
    client.put("/api/v1/settings", json={"lan_name": "home", "apps_dir": "/etc"})
    assert agent.calls[-1] == ("settings_set", {"lan_name": "home"})


def test_deploy_validate_only_is_not_a_create(client, agent):
    sign_in(client)
    body = {"name": "web", "compose": "x", "validate_only": True, "subdomain": "web", "proxy": {}}
    assert client.post("/api/v1/deployments", json=body).status_code == 200
    assert agent.calls[-1][1]["validate_only"] is True


def test_real_ip_is_trusted_only_from_loopback(client, login):
    client.post("/api/v1/session", json={"password": "right"}, headers={"X-Real-IP": "203.0.113.9"})
    client.post(
        "/api/v1/session",
        json={"password": "right"},
        headers={"X-Real-IP": "203.0.113.9"},
        environ_base={"REMOTE_ADDR": "192.168.1.50"},
    )
    assert [seen[2] for seen in login.seen] == ["203.0.113.9", "192.168.1.50"]


def test_log_stream_is_server_sent_events(client, agent):
    sign_in(client)
    response = client.get("/api/v1/deployments/web/logs/stream?service=web&tail=10")
    assert response.mimetype == "text/event-stream"
    body = response.get_data(as_text=True)
    assert body.startswith('data: {"line": "GET /"}\n\n: ping\n\n')
    assert "event: error" in body and agent.closed
    assert agent.calls[-1] == ("logs", {"name": "web", "follow": True, "tail": 10, "service": "web"})


def test_log_stream_error_before_streaming_is_a_normal_error(client):
    sign_in(client)
    response = client.get("/api/v1/deployments/missing/logs/stream")
    assert response.status_code == 404
    assert response.json["errors"][0]["code"] == "not_found"


def test_stats_logs_and_update_routes(client, agent):
    sign_in(client)
    client.get("/api/v1/stats")
    client.get("/api/v1/deployments/web/stats")
    client.get("/api/v1/deployments/web/logs")
    client.post("/api/v1/deployments/web/update", json={})
    assert agent.calls[-4:] == [
        ("stats", {}),
        ("stats", {"name": "web", "containers": True}),
        ("logs", {"name": "web", "tail": 200}),
        ("update", {"name": "web"}),
    ]


def test_cookie_is_secure_behind_https_nginx(client):
    response = client.post("/api/v1/session", json={"password": "right"}, headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in response.headers["Set-Cookie"]
    response = client.post(
        "/api/v1/session",
        json={"password": "right"},
        headers={"X-Forwarded-Proto": "https"},
        environ_base={"REMOTE_ADDR": "192.168.1.50"},
    )
    assert "Secure" not in response.headers["Set-Cookie"]


def test_public_routes(client, agent):
    sign_in(client)
    client.put("/api/v1/deployments/web/public", json={"public": True})
    client.get("/api/v1/deployments/web/public")
    assert agent.calls[-2:] == [("route_set", {"name": "web", "public": True}), ("cert_status", {"name": "web"})]


def test_backup_routes_and_download(agent, tmp_path):
    from dataclasses import replace

    from harbor.core.settings import AgentSettings

    settings = replace(Settings(), agent=AgentSettings(backups_dir=str(tmp_path)))
    app = create_app(settings, agent=agent, pilot_login=FakeLogin(), sessions=SessionSigner("s", 60))
    client = app.test_client()
    sign_in(client)
    (tmp_path / "web").mkdir()
    (tmp_path / "web/harbor-web-20270101T020000Z.tar.gz").write_bytes(b"tarball")
    client.get("/api/v1/deployments/web/backups")
    client.post("/api/v1/deployments/web/backups", json={"stop": False})
    client.post("/api/v1/deployments/web/backups/harbor-web-20270101T020000Z/restore", json={})
    client.delete("/api/v1/deployments/web/backups/harbor-web-20270101T020000Z", json={})
    assert agent.calls[-4:] == [
        ("snapshots", {"name": "web"}),
        ("snapshot", {"name": "web", "stop": False}),
        ("restore", {"name": "web", "snapshot": "harbor-web-20270101T020000Z"}),
        ("snapshot_delete", {"snapshot": "harbor-web-20270101T020000Z"}),
    ]
    response = client.get("/api/v1/deployments/web/backups/harbor-web-20270101T020000Z/download")
    assert response.data == b"tarball" and "attachment" in response.headers["Content-Disposition"]
    assert client.get("/api/v1/deployments/web/backups/harbor-db-20270101T020000Z/download").status_code == 422
    assert client.get("/api/v1/deployments/web/backups/..%2F..%2Fetc%2Fpasswd/download").status_code in {404, 422}


def test_desktop_apps_open_for_a_signed_in_owner(client, agent):
    assert client.post("/api/v1/desktop/apps/firefox/open", json={}).status_code == 401
    sign_in(client)
    assert client.post("/api/v1/desktop/apps/firefox/open", json={}).status_code == 200
    assert agent.calls[-1] == ("desktop_open", {"name": "firefox"})
    assert client.get("/api/v1/desktop/apps/steam/logo").status_code == 404


def test_desktop_apps_close_without_a_session_but_only_from_this_server(client, agent):
    close = "/api/v1/desktop/close"
    assert client.post(close, json={}, headers={"X-Real-IP": "192.168.1.9"}).status_code == 403
    assert client.post(close, json={}, environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403
    assert agent.calls == []
    assert client.post(close, json={}).status_code == 200
    assert agent.calls[-1] == ("desktop_close", {})

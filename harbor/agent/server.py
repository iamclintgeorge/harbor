from __future__ import annotations

import contextlib
import logging
import os
import pwd
import socket
import socketserver
import struct
from pathlib import Path

from harbor.agent.stream import Stream
from harbor.agent.verbs import Dispatcher
from harbor.core import protocol
from harbor.core.errors import HarborError

log = logging.getLogger("harbor.agent")
PEER_CREDENTIALS = struct.Struct("3i")


class AgentServer(socketserver.ThreadingUnixStreamServer):
    """Unix socket server. Only root and the web user may connect; each connection carries one request."""

    daemon_threads = True

    def __init__(self, socket_path: str, dispatcher: Dispatcher, web_user: str):
        self.dispatcher = dispatcher
        self.allowed_uids = _allowed_uids(web_user)
        _remove_stale_socket(Path(socket_path))
        super().__init__(socket_path, RequestHandler)
        _secure_socket(socket_path, web_user)


class RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        response = self._respond()
        if isinstance(response, Stream):
            response.pump(self.request, self._write_flush)
            return
        try:
            self.wfile.write(protocol.encode(response))
        except HarborError as error:
            self.wfile.write(protocol.encode(protocol.failure(error)))

    def _write_flush(self, data: bytes) -> None:
        self.wfile.write(data)
        self.wfile.flush()

    def _respond(self) -> dict | Stream:
        uid = peer_uid(self.request)
        if uid not in self.server.allowed_uids:
            log.warning("refused connection from uid %s", uid)
            return protocol.failure(HarborError("forbidden", "This user may not use Harbor's agent.", 403))
        try:
            message = protocol.read_message(self.rfile)
        except HarborError as error:
            return protocol.failure(error)
        log.info("verb %s from uid %s", message.get("verb"), uid)
        try:
            return self.server.dispatcher.dispatch(message)
        except Exception:
            log.exception("verb %s failed", message.get("verb"))
            return protocol.failure(HarborError("internal", "The agent hit an unexpected error.", 500))


def peer_uid(connection: socket.socket) -> int:
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size)
    _pid, uid, _gid = PEER_CREDENTIALS.unpack(credentials)
    return uid


def _allowed_uids(web_user: str) -> set[int]:
    uids = {0, os.geteuid()}
    try:
        uids.add(pwd.getpwnam(web_user).pw_uid)
    except KeyError:
        log.warning("web user %s does not exist; only root may connect", web_user)
    return uids


def _remove_stale_socket(path: Path) -> None:
    if path.is_socket():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)


def _secure_socket(socket_path: str, web_user: str) -> None:
    os.chmod(socket_path, 0o660)
    if os.geteuid() != 0:
        return
    with contextlib.suppress(KeyError):
        os.chown(socket_path, 0, pwd.getpwnam(web_user).pw_gid)

from __future__ import annotations

import contextlib
import socket
from collections.abc import Iterator
from typing import BinaryIO

from harbor.core import protocol
from harbor.core.errors import HarborError, Unavailable

# docker compose waits up to 10 s per container on stop, one service after another.
SLOW_VERB_TIMEOUT = 300.0
SLOW_VERBS = frozenset({"start", "stop", "remove"})
# Archiving or restoring a large data folder can take a long time.
BACKUP_VERB_TIMEOUT = 3600.0
BACKUP_VERBS = frozenset({"snapshot", "snapshot_all", "restore"})
# The agent sends a heartbeat every 15 s, so silence this long means it is gone.
STREAM_IDLE_TIMEOUT = 60.0


class AgentClient:
    """Calls harbor-agent over its Unix socket. Used by harbor-web and the CLI."""

    def __init__(self, socket_path: str, timeout: float = 30.0):
        self.socket_path = socket_path
        self.timeout = timeout

    def call(self, verb: str, **args) -> object:
        response = self._exchange(protocol.encode(protocol.request(verb, args)), self.get_timeout(verb))
        if not response.get("ok"):
            raise HarborError.from_dict(response.get("error") or {})
        return response.get("data")

    def stream(self, verb: str, **args) -> Iterator[dict | None]:
        """Yield a streaming verb's events; None is a heartbeat. Closing the generator hangs up."""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(STREAM_IDLE_TIMEOUT)
                connection.connect(self.socket_path)
                _send(connection, protocol.encode(protocol.request(verb, args)))
                with connection.makefile("rb") as stream:
                    yield from _read_events(stream)
        except (FileNotFoundError, ConnectionRefusedError):
            raise Unavailable("agent_unavailable", "Harbor's host agent is not running.") from None
        except TimeoutError:
            raise Unavailable("agent_timeout", "Harbor's host agent stopped sending.") from None

    def get_timeout(self, verb: str) -> float:
        if verb in BACKUP_VERBS:
            return max(self.timeout, BACKUP_VERB_TIMEOUT)
        return max(self.timeout, SLOW_VERB_TIMEOUT) if verb in SLOW_VERBS else self.timeout

    def _exchange(self, payload: bytes, timeout: float) -> dict:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(timeout)
                connection.connect(self.socket_path)
                _send(connection, payload)
                with connection.makefile("rb") as stream:
                    return protocol.read_message(stream)
        except (FileNotFoundError, ConnectionRefusedError):
            raise Unavailable("agent_unavailable", "Harbor's host agent is not running.") from None
        except PermissionError:
            raise Unavailable("agent_forbidden", "This user may not talk to Harbor's host agent.") from None
        except TimeoutError:
            raise Unavailable("agent_timeout", "Harbor's host agent did not answer in time.") from None


def _send(connection: socket.socket, payload: bytes) -> None:
    """The agent may refuse and hang up before reading; its reply is still waiting to be read."""
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        connection.sendall(payload)


def _read_events(stream: BinaryIO) -> Iterator[dict | None]:
    while True:
        message = protocol.read_message(stream)
        if not message.get("ok"):
            raise HarborError.from_dict(message.get("error") or {})
        if message.get("done"):
            return
        if "data" in message:
            # A plain reply where a stream was expected: the verb answered without streaming.
            yield message["data"]
            return
        yield message.get("event")

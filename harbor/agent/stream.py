from __future__ import annotations

import os
import select
import socket
import subprocess
import threading
import time
from collections.abc import Callable

from harbor.core import protocol
from harbor.core.errors import Unavailable

HEARTBEAT_SECONDS = 15
MAX_SECONDS = 30 * 60
MAX_LINE_CHARACTERS = 4000
CHUNK_BYTES = 65536


class StreamLimiter:
    """Caps concurrent follows so a few open browser tabs can't pile up docker processes."""

    def __init__(self, limit: int = 4):
        self._slots = threading.BoundedSemaphore(limit)

    def acquire(self) -> None:
        if not self._slots.acquire(blocking=False):
            raise Unavailable("too_many_streams", "Too many live log views are open. Close one and try again.")

    def release(self) -> None:
        self._slots.release()


class Stream:
    """A verb result sent as JSON lines: one event per output line, a heartbeat when idle, then done.

    The process is killed when the peer disconnects, the process ends, or MAX_SECONDS pass.
    """

    def __init__(
        self,
        start: Callable[[], subprocess.Popen],
        limiter: StreamLimiter,
        max_seconds: float = MAX_SECONDS,
        heartbeat: float = HEARTBEAT_SECONDS,
    ):
        self.start = start
        self.limiter = limiter
        self.max_seconds = max_seconds
        self.heartbeat = heartbeat

    def pump(self, connection: socket.socket, write: Callable[[bytes], None]) -> None:
        try:
            process = self.start()
        except BaseException:
            self.limiter.release()
            raise
        try:
            # An early heartbeat tells the client the stream opened, before any output arrives.
            write(protocol.encode({"ok": True, "event": None}))
            self._relay(process, connection, write)
            write(protocol.encode({"ok": True, "done": True}))
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.kill()
            process.wait()
            self.limiter.release()

    def _relay(self, process: subprocess.Popen, connection: socket.socket, write) -> None:
        deadline = time.monotonic() + self.max_seconds
        output = process.stdout.fileno()
        pending = b""
        while time.monotonic() < deadline:
            ready, _, _ = select.select([output, connection], [], [], self.heartbeat)
            if connection in ready and _is_closed(connection):
                return
            if output not in ready:
                write(protocol.encode({"ok": True, "event": None}))
                continue
            chunk = os.read(output, CHUNK_BYTES)
            if not chunk:
                return
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                text = line.decode(errors="replace")[:MAX_LINE_CHARACTERS]
                write(protocol.encode({"ok": True, "event": {"line": text}}))


def _is_closed(connection: socket.socket) -> bool:
    try:
        return connection.recv(1, socket.MSG_PEEK) == b""
    except ConnectionResetError:
        return True

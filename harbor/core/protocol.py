from __future__ import annotations

import json
from typing import BinaryIO

from harbor.core.errors import HarborError

MAX_MESSAGE_BYTES = 1024 * 1024


def encode(message: dict) -> bytes:
    data = json.dumps(message, separators=(",", ":")).encode() + b"\n"
    if len(data) > MAX_MESSAGE_BYTES:
        raise HarborError("message_too_large", "The message is larger than 1 MiB.", 413)
    return data


def decode(line: bytes) -> dict:
    try:
        message = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HarborError("bad_message", "The message is not valid JSON.") from None
    if not isinstance(message, dict):
        raise HarborError("bad_message", "The message must be a JSON object.")
    return message


def read_message(stream: BinaryIO) -> dict:
    line = stream.readline(MAX_MESSAGE_BYTES + 1)
    if len(line) > MAX_MESSAGE_BYTES:
        raise HarborError("message_too_large", "The message is larger than 1 MiB.", 413)
    if not line:
        raise HarborError("bad_message", "The connection closed before a message arrived.")
    return decode(line)


def request(verb: str, args: dict) -> dict:
    return {"verb": verb, "args": args}


def success(data: object) -> dict:
    return {"ok": True, "data": data}


def failure(error: HarborError) -> dict:
    return {"ok": False, "error": error.to_dict()}

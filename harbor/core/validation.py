from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass

from harbor.core.errors import Invalid

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,29}[a-z0-9]$")
# "ui" is the dashboard's own vhost and certificate (harbor-ui).
RESERVED_NAMES = frozenset({"harbor", "www", "admin", "pilot", "ui"})
ENV_KEY_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
RESERVED_ENV_PREFIXES = ("COMPOSE_", "DOCKER_")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
MAX_ENV_VALUE_BYTES = 4096
MAX_ENV_ENTRIES = 200
MAX_COMPOSE_BYTES = 256 * 1024


def validate_name(name: object) -> str:
    if not isinstance(name, str) or not NAME_PATTERN.match(name) or "--" in name:
        raise Invalid(
            "invalid_name",
            "Use 2-31 lowercase letters, digits or single hyphens, starting with a letter.",
        )
    if name in RESERVED_NAMES:
        raise Invalid("reserved_name", f"The name {name!r} is reserved.")
    return name


def validate_env(env: object) -> dict[str, str]:
    if not isinstance(env, dict):
        raise Invalid("invalid_env", "Environment variables must be an object.")
    if len(env) > MAX_ENV_ENTRIES:
        raise Invalid("invalid_env", f"At most {MAX_ENV_ENTRIES} environment variables are allowed.")
    return {validate_env_key(key): validate_env_value(key, value) for key, value in env.items()}


def validate_env_key(key: object) -> str:
    if not isinstance(key, str) or not ENV_KEY_PATTERN.match(key):
        raise Invalid("invalid_env_key", f"{key!r} is not a valid variable name. Use A-Z, 0-9 and _.")
    if key.startswith(RESERVED_ENV_PREFIXES):
        raise Invalid("invalid_env_key", f"{key} is reserved for Docker.")
    return key


def validate_env_value(key: str, value: object) -> str:
    if not isinstance(value, str):
        raise Invalid("invalid_env_value", f"The value of {key} must be text.")
    if CONTROL_CHARACTERS.search(value):
        raise Invalid("invalid_env_value", f"The value of {key} must be one line of printable text.")
    if len(value.encode()) > MAX_ENV_VALUE_BYTES:
        raise Invalid("invalid_env_value", f"The value of {key} is longer than 4 KiB.")
    return value


def validate_compose_text(text: object) -> str:
    if not isinstance(text, str) or not text.strip():
        raise Invalid("compose_invalid", "Paste a docker-compose.yml.")
    if len(text.encode()) > MAX_COMPOSE_BYTES:
        raise Invalid("compose_invalid", "The compose file is larger than 256 KiB.")
    if "\x00" in text:
        raise Invalid("compose_invalid", "The compose file contains a NUL byte.")
    return text


LABEL_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_BODY_MB_LIMIT = 10240


def validate_label(label: object, what: str = "name") -> str:
    """One DNS label: lowercase letters, digits and inner hyphens, at most 63 characters."""
    if not isinstance(label, str) or not LABEL_PATTERN.match(label):
        raise Invalid("invalid_label", f"The {what} must be lowercase letters, digits and inner hyphens.")
    return label


def validate_proxy(proxy: object) -> dict:
    """{service, port, max_body_mb}: which container port nginx forwards the app's hostname to."""
    if not isinstance(proxy, dict) or set(proxy) - {"service", "port", "max_body_mb"}:
        raise Invalid("invalid_proxy", "proxy takes service, port and max_body_mb.")
    service, port = proxy.get("service"), proxy.get("port")
    max_body_mb = proxy.get("max_body_mb", 1024)
    if not isinstance(service, str) or not service:
        raise Invalid("invalid_proxy", "Pick the service that serves the web page.")
    if not _is_int(port) or not 1 <= port <= 65535:
        raise Invalid("invalid_proxy", "The container port must be between 1 and 65535.")
    if not _is_int(max_body_mb) or not 1 <= max_body_mb <= MAX_BODY_MB_LIMIT:
        raise Invalid("invalid_proxy", f"The upload limit must be between 1 and {MAX_BODY_MB_LIMIT} MB.")
    return {"service": service, "port": port, "max_body_mb": max_body_mb}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
MAX_SEED_FILES = 200
MAX_SEED_BYTES = 512 * 1024
MAX_SEED_DEPTH = 8


@dataclass(frozen=True)
class SeedFile:
    """A starter file written under the app's data/ folder on first deploy, never over an existing one."""

    path: tuple[str, ...]
    content: bytes
    executable: bool = False


def validate_files(files: object) -> list[SeedFile]:
    """[{path, content (base64), executable}]: relative paths of plain segments, 512 KiB in total."""
    if not isinstance(files, list) or len(files) > MAX_SEED_FILES:
        raise Invalid("invalid_files", f"files must be a list of at most {MAX_SEED_FILES} entries.")
    seeds = [_validate_file(item) for item in files]
    if sum(len(seed.content) for seed in seeds) > MAX_SEED_BYTES:
        raise Invalid("invalid_files", "Starter files are larger than 512 KiB in total.")
    return seeds


def _validate_file(item: object) -> SeedFile:
    if not isinstance(item, dict) or set(item) - {"path", "content", "executable"}:
        raise Invalid("invalid_files", "Each file takes path, content and executable.")
    path = item.get("path")
    segments = tuple(path.split("/")) if isinstance(path, str) else ()
    if not segments or len(segments) > MAX_SEED_DEPTH or not all(PATH_SEGMENT.match(part) for part in segments):
        raise Invalid("invalid_files", f"{path!r} is not a safe relative path.")
    try:
        content = base64.b64decode(item.get("content", ""), validate=True)
    except (binascii.Error, TypeError, ValueError):
        raise Invalid("invalid_files", f"The content of {path} is not base64.") from None
    return SeedFile(segments, content, item.get("executable") is True)


COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
APP_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def validate_source(source: object) -> dict:
    """Where a catalog app came from. Stored for display and updates; the agent never fetches it."""
    if not isinstance(source, dict) or set(source) != {"type", "repo", "commit", "app_id"}:
        raise Invalid("invalid_source", "source takes type, repo, commit and app_id.")
    repo, commit, app_id = source["repo"], source["commit"], source["app_id"]
    if source["type"] != "catalog" or not isinstance(repo, str) or not repo.startswith("https://"):
        raise Invalid("invalid_source", "Only catalog sources with an https repository are supported.")
    if not isinstance(commit, str) or not COMMIT_PATTERN.match(commit):
        raise Invalid("invalid_source", "The catalog commit must be a 40-character SHA.")
    if not isinstance(app_id, str) or not APP_ID_PATTERN.match(app_id) or len(repo) > 300:
        raise Invalid("invalid_source", "The catalog app id is not valid.")
    return {"source": "catalog", "catalog_repo": repo, "catalog_commit": commit, "catalog_app": app_id}


def validate_owner(owner: object) -> tuple[int, int]:
    """{uid, gid} that new bind folders under data/ belong to, so non-root containers can write there."""
    if not isinstance(owner, dict) or set(owner) != {"uid", "gid"}:
        raise Invalid("invalid_owner", "data_owner takes uid and gid.")
    ids = (owner["uid"], owner["gid"])
    if not all(_is_int(value) and 0 <= value <= 65535 for value in ids):
        raise Invalid("invalid_owner", "uid and gid must be numbers between 0 and 65535.")
    return ids


SNAPSHOT_PATTERN = re.compile(r"^harbor-(?P<name>[a-z][a-z0-9-]{0,30}[a-z0-9])-(?P<stamp>\d{8}T\d{6}Z)$")
SNAPSHOT_SUFFIX = ".tar.gz"


def validate_snapshot(snapshot: object) -> tuple[str, str]:
    """`harbor-<app>-<UTC stamp>`; returns (app name, stamp). Paths are always built from these."""
    match = SNAPSHOT_PATTERN.match(snapshot) if isinstance(snapshot, str) else None
    if not match:
        raise Invalid("invalid_snapshot", f"{snapshot!r} is not a snapshot name.")
    return match["name"], match["stamp"]

from __future__ import annotations

import json
import os
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from harbor.agent.data_folder import DataFolder
from harbor.agent.docker import COMPOSE_FILE, Docker
from harbor.core import toml_writer
from harbor.core.errors import NotFound
from harbor.core.validation import SeedFile

CONFIG_FILE = "harbor.toml"
SOURCE_FILE = "compose.yml"
ENV_FILE = "app.env"
LOG_FILE = "deploy.log"
DATA_DIR = "data"
LOG_TAIL_LINES = 60


class Deployment:
    """One app under /var/lib/harbor/apps/<name>/. harbor.toml holds intent; Docker holds runtime state."""

    def __init__(self, apps_dir: Path, name: str, docker: Docker):
        self.name = name
        self.path = apps_dir / name
        self.docker = docker

    @property
    def project(self) -> str:
        return f"harbor-{self.name}"

    @property
    def data_dir(self) -> Path:
        return self.path / DATA_DIR

    @property
    def exists(self) -> bool:
        return (self.path / CONFIG_FILE).exists()

    @property
    def config(self) -> dict:
        if not self.exists:
            raise NotFound(f"No app named {self.name}.")
        with (self.path / CONFIG_FILE).open("rb") as file:
            return tomllib.load(file)

    def write(self, compose_text: str, env: dict[str, str], guarded: dict, config: dict) -> None:
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.data_dir.mkdir(exist_ok=True)
        # The agent runs with UMask=0077; containers that don't run as root still need to read data/.
        self.data_dir.chmod(0o755)
        _write_private(self.path / SOURCE_FILE, compose_text)
        _write_private(
            self.path / ENV_FILE, "".join(f"{key}={json.dumps(value)}\n" for key, value in env.items())
        )
        _write_private(self.path / COMPOSE_FILE, json.dumps(guarded, indent=2))
        (self.path / LOG_FILE).write_text("")
        self.save_config(config)

    def prepare_data(self, files: list[SeedFile], compose: dict, owner: tuple[int, int] | None) -> None:
        """Write starter files, then, when the app names an owner, create its missing bind folders."""
        folder = DataFolder(self.data_dir, owner)
        folder.seed(files)
        if owner is not None:
            folder.make_dirs(self.get_missing_bind_dirs(compose))

    def get_missing_bind_dirs(self, compose: dict) -> list[tuple[str, ...]]:
        data_dir = Path(os.path.realpath(self.data_dir))
        paths = []
        for service in compose.get("services", {}).values():
            for volume in service.get("volumes") or []:
                source = Path(volume.get("source", ""))
                if volume.get("type") == "bind" and data_dir in source.parents and not os.path.lexists(source):
                    paths.append(source.relative_to(data_dir).parts)
        return paths

    def discard(self) -> None:
        """Undo a write() whose deploy never started. data/ is kept, like remove()."""
        for name in (CONFIG_FILE, SOURCE_FILE, ENV_FILE, COMPOSE_FILE, LOG_FILE):
            (self.path / name).unlink(missing_ok=True)

    def save_config(self, config: dict) -> None:
        config["updated_at"] = now()
        _write_private(self.path / CONFIG_FILE, toml_writer.dumps(config))

    def set_status(self, status: str, error: str = "") -> None:
        config = self.config
        config["status"] = status
        config["error"] = error
        self.save_config(config)

    @property
    def services(self) -> list[str]:
        return sorted(self.read_compose().get("services", {}))

    def read_compose(self) -> dict:
        """The generated docker-compose.json: the resolved file with Harbor's guardrails."""
        with (self.path / COMPOSE_FILE).open() as file:
            return json.load(file)

    def write_compose(self, compose: dict) -> None:
        _write_private(self.path / COMPOSE_FILE, json.dumps(compose, indent=2))

    def up(self, pull: str = "missing") -> None:
        """Pull images (`missing` on deploy, `always` on update) and start, on a worker thread.

        The outcome lands in harbor.toml.
        """
        result = self.docker.compose(
            self.project,
            self.path,
            "up",
            "-d",
            "--pull",
            pull,
            "--remove-orphans",
            log_path=self.log_path,
        )
        if result.returncode == 0:
            self.set_status("running")
        else:
            self.set_status("error", "docker compose up failed. See the deploy log.")

    def run(self, command: str) -> None:
        result = self.docker.compose(self.project, self.path, command, log_path=self.log_path)
        if result.returncode != 0:
            self.set_status("error", f"docker compose {command} failed. See the deploy log.")
            return
        self.set_status("running" if command == "start" else "stopped")

    def remove(self, delete_data: bool) -> None:
        down = ["down", "--remove-orphans", *(["--volumes"] if delete_data else [])]
        self.docker.compose(self.project, self.path, *down, log_path=self.log_path)
        if delete_data:
            shutil.rmtree(self.path)
            return
        for child in self.path.iterdir():
            if child.name != DATA_DIR:
                child.unlink()

    @property
    def log_path(self) -> Path:
        return self.path / LOG_FILE

    def get_status(self, detail: bool = False) -> dict:
        config = self.config
        containers = [] if config["status"] == "deploying" else self._containers()
        status = {
            "name": self.name,
            "status": self._get_status(config["status"], containers),
            "error": config.get("error", ""),
            "source": config.get("source", "custom"),
            "catalog_app": config.get("catalog_app", ""),
            "catalog_commit": config.get("catalog_commit", ""),
            "memory_mb": config["memory_mb"],
            "cpus": config["cpus"],
            "ports": config.get("ports", []),
            "subdomain": config.get("subdomain", ""),
            "public": config.get("public", False),
            "gpu": config.get("gpu", False),
            "proxy_service": config.get("proxy_service", ""),
            "proxy_port": config.get("proxy_port", 0),
            "created_at": config.get("created_at"),
            "updated_at": config.get("updated_at"),
            "containers": containers,
        }
        if detail:
            status["log"] = self._log_tail()
            status["compose"] = (self.path / SOURCE_FILE).read_text()
        return status

    def _get_status(self, stored: str, containers: list[dict]) -> str:
        status = derive_status(stored, containers)
        failed = [row["container"] for row in containers if _is_failed(row)]
        if status == "error" and failed and self.docker.ran_out_of_memory(failed):
            return "out_of_memory"
        return status

    def _containers(self) -> list[dict]:
        return [
            {
                "service": row.get("Service", ""),
                "container": row.get("Name", ""),
                "state": row.get("State", ""),
                "status": row.get("Status", ""),
                "exit_code": row.get("ExitCode", 0),
            }
            for row in self.docker.get_containers(self.project, self.path)
        ]

    def _log_tail(self) -> str:
        if not self.log_path.exists():
            return ""
        return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-LOG_TAIL_LINES:])


def derive_status(stored: str, containers: list[dict]) -> str:
    """Combine the last lifecycle outcome with what Docker reports right now."""
    if stored in {"deploying", "error"}:
        return stored
    if not containers:
        return "stopped"
    if stored == "stopped" and all(container["state"] == "exited" for container in containers):
        # An app that ignores the stop signal is killed, which leaves a non-zero exit code.
        return "stopped"
    if any(_is_failed(container) for container in containers):
        return "error"
    running = [container for container in containers if container["state"] == "running"]
    if len(running) == len(containers):
        return "running"
    return "partial" if running else "stopped"


def _is_failed(container: dict) -> bool:
    return container["state"] in {"restarting", "dead"} or (
        container["state"] == "exited" and bool(container["exit_code"])
    )


def now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _write_private(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(content)
    os.replace(temporary, path)

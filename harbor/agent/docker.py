from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from harbor.core.errors import Invalid, Unavailable

COMPOSE_FILE = "docker-compose.json"
RESOLVE_TIMEOUT = 30
COMMAND_TIMEOUT = 900
Runner = Callable[..., subprocess.CompletedProcess]


class Docker:
    """argv-only wrapper around the docker CLI. The runner is injectable for tests."""

    def __init__(self, binary: str, runner: Runner = subprocess.run, popen=subprocess.Popen):
        self.binary = binary
        self.runner = runner
        self.popen = popen

    def get_info(self) -> dict:
        return {
            "docker_version": self._query("version", "--format", "{{.Server.Version}}"),
            "compose_version": self._query("compose", "version", "--short"),
            "cgroup_driver": self._query("info", "--format", "{{.CgroupDriver}}"),
        }

    def resolve(
        self, project: str, project_dir: Path, compose_text: str, env: dict[str, str], user: str | None
    ):
        """Normalise a compose file with `docker compose config`.

        Runs as the unprivileged web user when the agent is root, so any file the compose
        file references (env_file, extends, include) is read with that user's permissions.
        """
        # The default .env lookup would stat the root-only app folder and fail as the web user.
        argv = [
            *self._compose_base(project, project_dir, "-"),
            "--env-file",
            "/dev/null",
            "config",
            "--format",
            "json",
        ]
        environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", **env}
        options = {"user": user, "group": user, "extra_groups": []} if user else {}
        result = self._run(argv, input=compose_text, env=environment, timeout=RESOLVE_TIMEOUT, **options)
        if result.returncode != 0:
            raise Invalid(
                "compose_invalid", _last_lines(result.stderr) or "docker compose rejected the file."
            )
        return json.loads(result.stdout)

    def compose(self, project: str, project_dir: Path, *args: str, log_path: Path | None = None):
        argv = [*self._compose_base(project, project_dir, str(project_dir / COMPOSE_FILE)), *args]
        if log_path is None:
            return self._run(argv, timeout=COMMAND_TIMEOUT)
        with log_path.open("a") as log:
            log.write(f"$ docker compose {' '.join(args)}\n")
            log.flush()
            return self._run(argv, timeout=COMMAND_TIMEOUT, stdout=log, stderr=subprocess.STDOUT)

    def get_containers(self, project: str, project_dir: Path) -> list[dict]:
        result = self.compose(project, project_dir, "ps", "--all", "--format", "json")
        if result.returncode != 0:
            return []
        return _parse_json_rows(result.stdout)

    def ran_out_of_memory(self, containers: list[str]) -> bool:
        """Whether the kernel stopped one of these stopped containers for its memory."""
        result = self._run(
            [self.binary, "inspect", "--format", "{{.State.OOMKilled}}", *containers], timeout=COMMAND_TIMEOUT
        )
        return "true" in (result.stdout or "").split()

    def get_logs(self, project: str, project_dir: Path, service: str | None, tail: int) -> list[str]:
        result = self.compose(project, project_dir, *_logs_args(service, tail))
        return (result.stdout or "").splitlines()

    def open_logs(self, project: str, project_dir: Path, service: str | None, tail: int) -> subprocess.Popen:
        argv = [
            *self._compose_base(project, project_dir, str(project_dir / COMPOSE_FILE)),
            *_logs_args(service, tail),
            "--follow",
        ]
        return self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, shell=False)

    def get_volumes(self, project: str) -> list[str]:
        """Named volumes Compose created for the project."""
        result = self._run(
            [self.binary, "volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={project}"],
            timeout=RESOLVE_TIMEOUT,
        )
        return sorted(line for line in (result.stdout or "").split() if line) if result.returncode == 0 else []

    def get_volume_mountpoint(self, volume: str) -> str:
        result = self._run([self.binary, "volume", "inspect", "--format", "{{.Mountpoint}}", volume], timeout=RESOLVE_TIMEOUT)
        if result.returncode != 0 or not result.stdout.strip():
            raise Unavailable("volume_missing", f"Docker has no volume named {volume}.")
        return result.stdout.strip()

    def get_images(self, project: str, project_dir: Path) -> list[dict]:
        result = self.compose(project, project_dir, "images", "--format", "json")
        rows = _parse_json_rows(result.stdout) if result.returncode == 0 else []
        return [
            {"service": row.get("ContainerName", ""), "image": f"{row.get('Repository', '')}:{row.get('Tag', '')}", "id": row.get("ID", "")}
            for row in rows
        ]

    def get_container_stats(self, containers: list[str]) -> list[dict]:
        """One `docker stats` snapshot for the given container names."""
        if not containers:
            return []
        result = self._run(
            [self.binary, "stats", "--no-stream", "--format", "{{json .}}", *containers],
            timeout=RESOLVE_TIMEOUT,
        )
        return _parse_json_rows(result.stdout) if result.returncode == 0 else []

    def _compose_base(self, project: str, project_dir: Path, compose_file: str) -> list[str]:
        return [
            self.binary,
            "compose",
            "-p",
            project,
            "--project-directory",
            str(project_dir),
            "-f",
            compose_file,
        ]

    def _query(self, *args: str) -> str | None:
        try:
            result = self._run([self.binary, *args], timeout=RESOLVE_TIMEOUT)
        except Unavailable:
            return None
        if result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def _run(self, argv: list[str], **options) -> subprocess.CompletedProcess:
        options.setdefault("capture_output", "stdout" not in options)
        try:
            return self.runner(argv, text=True, check=False, shell=False, **options)
        except FileNotFoundError:
            raise Unavailable("docker_unavailable", f"Docker is not installed at {self.binary}.") from None
        except subprocess.TimeoutExpired:
            raise Unavailable("docker_timeout", f"docker {argv[1]} did not finish in time.") from None


def _parse_json_rows(output: str) -> list[dict]:
    """`compose ps --format json` prints a JSON array on older versions and JSON lines on newer ones."""
    output = output.strip()
    if not output:
        return []
    if output.startswith("["):
        return json.loads(output)
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def _logs_args(service: str | None, tail: int) -> list[str]:
    return ["logs", "--no-color", "--timestamps", "--tail", str(tail), *([service] if service else [])]


def _last_lines(text: str | None, count: int = 5) -> str:
    return "\n".join((text or "").strip().splitlines()[-count:])

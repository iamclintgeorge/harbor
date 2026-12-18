from __future__ import annotations

import contextlib
import os
from pathlib import Path

from harbor.core.errors import Conflict
from harbor.core.validation import SeedFile

DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
NEW_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


class DataFolder:
    """An app's data/ folder, written by the root agent.

    Containers write here as root and may leave symlinks, so every directory is opened without
    following links, files are created exclusively, and nothing that exists is changed.
    Modes are explicit because the agent runs with UMask=0077.
    """

    def __init__(self, path: Path, owner: tuple[int, int] | None = None):
        self.path = path
        self.owner = owner

    def seed(self, files: list[SeedFile]) -> list[str]:
        """Write starter files that don't exist yet. Returns the paths written."""
        return [path for path, is_new in self._each(files, self._create_file) if is_new]

    def make_dirs(self, paths: list[tuple[str, ...]]) -> list[str]:
        """Create missing bind folders, owned by the app's user, before Docker creates them as root."""
        return [path for path, is_new in self._each(paths, self._create_dirs) if is_new]

    def _each(self, items: list, action) -> list[tuple[str, bool]]:
        results = []
        root = os.open(self.path, DIRECTORY_FLAGS)
        try:
            for item in items:
                parts = item.path if isinstance(item, SeedFile) else item
                path = "/".join(parts)
                try:
                    results.append((path, action(root, item)))
                except OSError as error:
                    raise Conflict(
                        "data_unsafe", f"Couldn't write data/{path}: {error.strerror}. Remove it and try again."
                    ) from None
        finally:
            os.close(root)
        return results

    def _create_file(self, root: int, seed: SeedFile) -> bool:
        directory, _ = self._open_dirs(root, seed.path[:-1])
        try:
            mode = 0o755 if seed.executable else 0o644
            try:
                descriptor = os.open(seed.path[-1], NEW_FILE_FLAGS, mode, dir_fd=directory)
            except FileExistsError:
                return False
            self._own(descriptor, mode)
            with os.fdopen(descriptor, "wb") as file:
                file.write(seed.content)
            return True
        finally:
            os.close(directory)

    def _create_dirs(self, root: int, parts: tuple[str, ...]) -> bool:
        directory, created = self._open_dirs(root, parts)
        os.close(directory)
        return created

    def _open_dirs(self, root: int, parts: tuple[str, ...]) -> tuple[int, bool]:
        """Open data/<parts>, creating missing folders. Returns the descriptor and whether the last was new."""
        directory = os.dup(root)
        created = False
        try:
            for part in parts:
                created = False
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=directory)
                    created = True
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
                if created:
                    self._own(directory, 0o755)
        except BaseException:
            os.close(directory)
            raise
        return directory, created

    def _own(self, descriptor: int, mode: int) -> None:
        os.fchmod(descriptor, mode)
        if self.owner is not None:
            os.fchown(descriptor, *self.owner)

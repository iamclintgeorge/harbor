"""Change single keys of harbor.toml in place: `python -m harbor.core.config_file <path> web.pilot_admin_port=7000`.

install.sh uses it, so a rerun with new options keeps the operator's other settings and comments.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

from harbor.core.settings import Settings
from harbor.core.toml_writer import Scalar, dumps


def set_value(text: str, section: str, key: str, value: Scalar | None) -> str:
    """Replace, add or (with None) drop one key, leaving every other line alone."""
    lines = text.splitlines()
    start, end = _find_section(lines, section)
    new = [] if value is None else [dumps({key: value}).strip()]
    if start is None:
        return "\n".join([*lines, *(["", f"[{section}]", *new] if new else [])]).lstrip("\n") + "\n"
    body = lines[start:end]
    index = next((i for i, line in enumerate(body) if re.match(rf"\s*{re.escape(key)}\s*=", line)), None)
    if index is None:
        body = new + body
    else:
        body[index : index + 1] = new
    return "\n".join([*lines[:start], *body, *lines[end:]]) + "\n"


def _find_section(lines: list[str], section: str) -> tuple[int | None, int]:
    """The lines after `[section]`, up to the next table."""
    header = re.compile(rf"\s*\[{re.escape(section)}\]\s*(#.*)?$")
    start = next((i + 1 for i, line in enumerate(lines) if header.match(line)), None)
    if start is None:
        return None, len(lines)
    end = next((i for i in range(start, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
    return start, end


def main(argv: list[str]) -> None:
    path = Path(argv[0])
    text = path.read_text() if path.exists() else ""
    for item in argv[1:]:
        name, _, raw = item.partition("=")
        section, _, key = name.partition(".")
        text = set_value(text, section, key, (int(raw) if raw.isdigit() else raw) if raw else None)
    Settings.from_dict(tomllib.loads(text))
    path.write_text(text)
    path.chmod(0o644)


if __name__ == "__main__":
    main(sys.argv[1:])

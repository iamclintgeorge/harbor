from __future__ import annotations

import json

Scalar = str | int | float | bool


def dumps(data: dict) -> str:
    """Write a flat TOML document: top-level scalars and lists, then one level of tables."""
    tables = {key: value for key, value in data.items() if isinstance(value, dict)}
    lines = [
        f"{key} = {_value(value)}" for key, value in data.items() if key not in tables and value is not None
    ]
    for name, table in tables.items():
        lines.append(f"\n[{name}]")
        lines.extend(f"{key} = {_value(value)}" for key, value in table.items() if value is not None)
    return "\n".join(lines) + "\n"


def _value(value: Scalar | list) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        # JSON string escapes are a subset of TOML basic-string escapes.
        return json.dumps(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    raise TypeError(f"Cannot write {type(value).__name__} to TOML")

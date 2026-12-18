from __future__ import annotations

import base64
import ipaddress
import re
import secrets
import string

from harbor.core.errors import Invalid

INPUT_TYPES = {"text", "password", "email", "number", "fqdn", "ip", "fqdnip", "url", "random", "boolean"}
FQDN = re.compile(r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
URL = re.compile(r"^https?://[^\s]+$")
DEFAULT_RANDOM_LENGTH = 32
ALPHANUMERIC = string.ascii_letters + string.digits


def get_fields(form_fields: list[dict]) -> list[dict]:
    """The install form: Runtipi form_fields with random values already generated.

    Only keys Harbor understands are kept. An unknown type becomes a text input with a warning.
    """
    fields = []
    for field in form_fields:
        if not isinstance(field, dict) or not isinstance(field.get("env_variable"), str):
            continue
        kind = field.get("type") if field.get("type") in INPUT_TYPES else "text"
        fields.append(
            {
                "env_variable": field["env_variable"],
                "label": str(field.get("label") or field["env_variable"]),
                "type": kind,
                "required": field.get("required") is True,
                "hint": str(field.get("hint") or ""),
                "placeholder": str(field.get("placeholder") or ""),
                "min": field.get("min"),
                "max": field.get("max"),
                "options": [option for option in field.get("options") or [] if isinstance(option, dict)],
                "default": generate_random(field) if kind == "random" else field.get("default"),
                "warning": "" if kind == field.get("type") else f"Unknown field type {field.get('type')!r}.",
            }
        )
    return fields


def validate_values(form_fields: list[dict], values: dict) -> dict[str, str]:
    """Check submitted values against the form and return them as env strings."""
    if not isinstance(values, dict):
        raise Invalid("invalid_values", "values must be an object.")
    env = {}
    for field in get_fields(form_fields):
        key = field["env_variable"]
        value = values.get(key, field["default"] if field["type"] == "random" else None)
        if value in (None, ""):
            if field["required"]:
                raise Invalid("invalid_values", f"{field['label']} is required.")
            continue
        env[key] = _check_value(field, value)
    return env


def generate_random(field: dict) -> str:
    """Runtipi's random field: `min` characters, alphanumeric unless `encoding` is hex or base64."""
    length = int(field.get("min") or DEFAULT_RANDOM_LENGTH)
    if field.get("encoding") == "hex":
        return secrets.token_hex(length)[:length]
    if field.get("encoding") == "base64":
        return base64.b64encode(secrets.token_bytes(length)).decode()[:length]
    return "".join(secrets.choice(ALPHANUMERIC) for _ in range(length))


def _check_value(field: dict, value: object) -> str:
    label = field["label"]
    if field["type"] == "boolean":
        if not isinstance(value, bool):
            raise Invalid("invalid_values", f"{label} must be on or off.")
        return "true" if value else "false"
    if field["type"] == "number":
        return _check_number(field, value)
    text = str(value)
    if field["options"] and text not in {str(option.get("value")) for option in field["options"]}:
        raise Invalid("invalid_values", f"Pick one of the listed values for {label}.")
    if field["type"] != "random":
        _check_length(field, text)
    if not _matches_type(field["type"], text):
        raise Invalid("invalid_values", f"{label} is not a valid {field['type']}.")
    return text


def _check_number(field: dict, value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise Invalid("invalid_values", f"{field['label']} must be a number.")
    too_small = field["min"] is not None and value < field["min"]
    too_large = field["max"] is not None and value > field["max"]
    if too_small or too_large:
        raise Invalid("invalid_values", f"{field['label']} must be between {field['min']} and {field['max']}.")
    return str(value)


def _check_length(field: dict, text: str) -> None:
    if field["min"] is not None and len(text) < field["min"]:
        raise Invalid("invalid_values", f"{field['label']} needs at least {field['min']} characters.")
    if field["max"] is not None and len(text) > field["max"]:
        raise Invalid("invalid_values", f"{field['label']} allows at most {field['max']} characters.")


def _matches_type(kind: str, text: str) -> bool:
    checks = {
        "email": lambda: bool(EMAIL.match(text)),
        "url": lambda: bool(URL.match(text)),
        "fqdn": lambda: bool(FQDN.match(text)),
        "ip": lambda: _is_ip(text),
        "fqdnip": lambda: bool(FQDN.match(text)) or _is_ip(text),
    }
    return checks.get(kind, lambda: True)()


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True

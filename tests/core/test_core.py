from __future__ import annotations

import io
import tomllib

import pytest

from harbor.core import protocol, toml_writer
from harbor.core.errors import HarborError
from harbor.core.settings import PortSettings, Settings
from harbor.core.validation import validate_compose_text, validate_env, validate_name


@pytest.mark.parametrize("name", ["ab", "whoami", "n8n", "my-app", "a" * 31])
def test_valid_names(name):
    assert validate_name(name) == name


@pytest.mark.parametrize(
    "name", ["a", "1app", "App", "my_app", "my--app", "app-", "../etc", "a" * 32, "harbor", "pilot", None, 3]
)
def test_invalid_names(name):
    with pytest.raises(HarborError):
        validate_name(name)


def test_env_accepts_plain_values():
    assert validate_env({"TZ": "Asia/Kolkata", "SECRET": "a b=c\t\"'"}) == {
        "TZ": "Asia/Kolkata",
        "SECRET": "a b=c\t\"'",
    }


@pytest.mark.parametrize(
    "env",
    [
        {"lower": "x"},
        {"1KEY": "x"},
        {"KEY": "line\nbreak"},
        {"KEY": "carriage\rreturn"},
        {"KEY": "nul\x00byte"},
        {"KEY": 5},
        {"KEY": "x" * 5000},
        {"COMPOSE_FILE": "/etc/passwd"},
        {"DOCKER_HOST": "tcp://evil"},
        ["KEY=x"],
    ],
)
def test_env_rejects_unsafe_input(env):
    with pytest.raises(HarborError):
        validate_env(env)


@pytest.mark.parametrize("text", ["", "   ", "x" * (256 * 1024 + 1), "a\x00b", None])
def test_compose_text_rejected(text):
    with pytest.raises(HarborError):
        validate_compose_text(text)


def test_protocol_round_trip():
    stream = io.BytesIO(protocol.encode(protocol.request("ping", {})))
    assert protocol.read_message(stream) == {"verb": "ping", "args": {}}


def test_protocol_rejects_oversized_and_non_objects():
    with pytest.raises(HarborError, match="1 MiB"):
        protocol.read_message(io.BytesIO(b"x" * (protocol.MAX_MESSAGE_BYTES + 10)))
    with pytest.raises(HarborError, match="object"):
        protocol.decode(b"[1, 2]")
    with pytest.raises(HarborError, match="JSON"):
        protocol.decode(b"{nope")


def test_settings_defaults_and_overrides(tmp_path):
    path = tmp_path / "harbor.toml"
    path.write_text(
        "[budget]\nreserve_mb = 4096\n[ports]\nreserved = [80]\nreserved_ranges = [[9000, 9100]]\n"
    )
    settings = Settings.load(path)
    assert settings.budget.reserve_mb == 4096
    assert settings.ports.is_reserved(9050)
    assert not settings.ports.is_reserved(443)
    assert Settings.load(tmp_path / "missing.toml") == Settings()


def test_settings_reject_unknown_keys(tmp_path):
    path = tmp_path / "harbor.toml"
    path.write_text("[agent]\nsocket = '/tmp/x'\n")
    with pytest.raises(HarborError, match="socket"):
        Settings.load(path)


def test_default_reserved_ports_cover_system_services():
    ports = PortSettings()
    assert all(ports.is_reserved(port) for port in (80, 443, 3306, 6379, 7000, 7100))
    assert not ports.is_reserved(8081)


def test_toml_writer_round_trips():
    data = {
        "name": 'quote " and \\',
        "memory_mb": 512,
        "cpus": 1.5,
        "ports": [8081],
        "ok": True,
        "source": {"repo": "x"},
    }
    assert tomllib.loads(toml_writer.dumps(data)) == data


def test_example_config_loads_and_matches_defaults():
    from pathlib import Path

    example = Settings.load(Path(__file__).parents[2] / "system/harbor.toml.example")
    assert example == Settings()

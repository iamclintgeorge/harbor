import tomllib

import pytest

from harbor.core import config_file
from harbor.core.errors import HarborError
from harbor.core.settings import Settings

CONFIG = """# mine
[web]
pilot_admin_url = "http://127.0.0.1:7001"
session_hours = 4  # short

[budget]
reserve_mb = 4096
"""


def test_changes_one_key_and_keeps_the_rest():
    text = config_file.set_value(CONFIG, "web", "pilot_admin_url", "http://127.0.0.1:7000")
    assert text == CONFIG.replace("7001", "7000")


def test_adds_a_key_and_a_section():
    text = config_file.set_value(CONFIG, "web", "pilot_admin_port", 7010)
    text = config_file.set_value(text, "routing", "web_port", 7200)
    data = tomllib.loads(text)
    assert data["web"] == {"pilot_admin_port": 7010, "pilot_admin_url": "http://127.0.0.1:7001", "session_hours": 4}
    assert data["routing"] == {"web_port": 7200}
    assert "# mine" in text and "# short" in text


def test_drops_a_key():
    text = config_file.set_value(CONFIG, "web", "pilot_admin_url", None)
    assert tomllib.loads(text)["web"] == {"session_hours": 4}
    assert config_file.set_value("", "web", "pilot_admin_url", None).strip() == ""


def test_main_creates_the_file_and_refuses_unknown_keys(tmp_path):
    path = tmp_path / "harbor.toml"
    config_file.main([str(path), "web.pilot_admin_port=7000", "web.pilot_admin_url=", "routing.nginx_lock_path=/p/.lock"])
    settings = Settings.load(path)
    assert settings.web.pilot_admin_port == 7000
    assert settings.routing.nginx_lock_path == "/p/.lock"
    before = path.read_text()
    with pytest.raises(HarborError, match="Unknown keys"):
        config_file.main([str(path), "web.typo=1"])
    assert path.read_text() == before


def test_pilot_is_looked_for_on_both_of_its_ports():
    assert Settings().web.pilot_admin_urls == ("http://127.0.0.1:7001", "http://127.0.0.1:7000")
    only = Settings.from_dict({"web": {"pilot_admin_url": "http://10.0.0.2:7001"}})
    assert only.web.pilot_admin_urls == ("http://10.0.0.2:7001",)

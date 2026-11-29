"""Keep provider tests away from installed profiles, credentials and live synthesis."""
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_hermes_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    home = tmp_path / "hermes-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(tmp_path / "no-managed-scope"))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(tmp_path / "no-bundled-plugins"))
    for name in ("VOX_VOICE", "VOX_URL", "VOX_API_KEY", "VOX_API_KEY_REF"):
        monkeypatch.delenv(name, raising=False)
    token = set_hermes_home_override(home)
    try:
        yield home
    finally:
        reset_hermes_home_override(token)

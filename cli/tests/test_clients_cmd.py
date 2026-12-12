"""``voxxy join`` and ``voxxy clients``: scoped client keys, against a mocked server."""

from __future__ import annotations

import json
import stat
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

import voxxy.client as client_mod
import voxxy.commands.clients as clients_cmd
import voxxy.commands.consent as consent_cmd
import voxxy.config as config_mod
import voxxy.keystore as keystore
from voxxy.app import app
from voxxy.client import VoxClient, env_api_key, is_key_ref

runner = CliRunner()
CODE = "Abc_def-123456789012345678901234"
LINK = f"https://vox.test/join#{CODE}"
KEY = "vxc_" + "k" * 43


class Server:
    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []
        self.join_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path == "/clients/join":
            if self.join_status != 200:
                return httpx.Response(self.join_status, json={"detail": "this link is used or expired"})
            return httpx.Response(200, json={"name": "pete", "url": "https://vox.test", "key": KEY,
                                             "voices": ["house-f1", "house-m1"], "daily_chars": 20000})
        if path == "/clients/pete/invite":
            body = json.loads(request.content)
            return httpx.Response(200, json={"name": "pete", "voices": body["voices"],
                                             "daily_chars": body["daily_chars"], "joined": False, "joined_at": None,
                                             "revoked_at": None, "link": LINK, "expires_in": 604800})
        if path == "/clients" and request.method == "GET":
            return httpx.Response(200, json=[{"name": "pete", "voices": ["house-f1"], "daily_chars": 20000,
                                              "joined": True, "joined_at": "x", "revoked_at": None}])
        if path == "/clients/pete" and request.method == "DELETE":
            return httpx.Response(200, json={"name": "pete", "revoked": True})
        return httpx.Response(404, json={"detail": "nope"})


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr(keystore, "KEY_DIR", tmp_path / "keys")
    monkeypatch.delenv("VOX_API_KEY", raising=False)
    monkeypatch.delenv("VOX_API_KEY_REF", raising=False)
    client_mod._REF_CACHE.clear()
    return tmp_path


@pytest.fixture()
def server(monkeypatch, home):
    srv = Server()
    real = VoxClient

    def make(url, api_key=None, timeout=30, **_):
        return real(url, api_key=api_key, timeout=timeout, transport=httpx.MockTransport(srv))

    monkeypatch.setattr(clients_cmd, "VoxClient", make)
    monkeypatch.setattr(consent_cmd, "VoxClient", make)
    monkeypatch.setenv("VOX_OPERATOR_KEY", "op-key")
    monkeypatch.setattr(consent_cmd, "load_config", lambda: SimpleNamespace(default_url="https://vox.test"))
    return srv


@pytest.mark.parametrize("link, why", [
    ("http://vox.test/join#" + CODE, "https://"),
    ("https://vox.test/join", "cut off"),
    ("https://vox.test/join#short", "cut off"),
    ("https://vox.test/join?x=1#" + CODE, "expected"),
    ("https://vox.test/device#" + CODE, "expected"),
    ("vox.test/join#" + CODE, "https://"),
])
def test_a_bad_link_is_refused_before_anything_is_sent(server, link, why) -> None:
    result = runner.invoke(app, ["join", link])
    assert result.exit_code == 2
    assert why in result.output
    assert server.seen == []


def test_join_parts_keeps_a_path_prefix_and_allows_plain_http_only_locally() -> None:
    assert clients_cmd.join_parts(f"https://h.test/vox/join#{CODE}") == ("https://h.test/vox", CODE)
    assert clients_cmd.join_parts(f"http://localhost:8790/join#{CODE}") == ("http://localhost:8790", CODE)


def test_join_keeps_the_key_in_a_private_file_and_points_config_at_it(server, home) -> None:
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 0, result.output
    sent = server.seen[0]
    assert sent.url.path == "/clients/join" and json.loads(sent.content) == {"code": CODE}
    assert "authorization" not in sent.headers  # the code is the credential; no other key rides along
    keyfile = home / "keys" / "key-vox.test"
    assert keyfile.read_text().strip() == KEY
    assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600
    cfg = config_mod.load_config()
    assert cfg.default_url == "https://vox.test"
    assert cfg.api_key_ref == f"file:{keyfile}"
    assert cfg.default_voice == "house-f1"
    assert KEY not in config_mod.CONFIG_PATH.read_text()
    assert KEY not in result.output
    assert env_api_key() == KEY


def test_a_computer_with_a_key_keeps_it_and_the_code_is_not_spent(server, home) -> None:
    cfg = config_mod.load_config()
    cfg.api_key_ref = "op://DeLoSecrets/vox/key"
    config_mod.save_config(cfg)
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 5
    assert "--replace" in result.output
    assert server.seen == []
    assert runner.invoke(app, ["join", LINK, "--replace"]).exit_code == 0
    assert config_mod.load_config().api_key_ref.startswith("file:")


def test_a_used_link_says_so_and_saves_nothing(server, home) -> None:
    server.join_status = 404
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 4
    assert "used or expired" in result.output
    assert not config_mod.CONFIG_PATH.exists()
    server.join_status = 429
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 5 and "wait an hour" in result.output


def test_on_a_mac_the_key_goes_to_the_keychain_through_stdin(monkeypatch, server, home) -> None:
    calls = []
    item: dict = {}

    def fake_run(argv, input=None, **kw):
        calls.append((argv, input))
        if argv[1] == "-i":
            words = input.decode().split()
            item["value"] = bytes.fromhex(words[words.index("-X") + 1]).decode()
            item["where"] = (words[words.index("-s") + 1], words[words.index("-a") + 1])
            return SimpleNamespace(returncode=0, stdout=b"")
        if argv[1] == "find-generic-password" and "value" in item:
            return SimpleNamespace(returncode=0, stdout=(item["value"] + "\n").encode())
        return SimpleNamespace(returncode=44, stdout=b"")

    monkeypatch.setattr(keystore, "is_mac", lambda: True)
    monkeypatch.setattr(keystore.subprocess, "run", fake_run)
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 0, result.output
    assert item == {"value": KEY, "where": ("io.automaticai.voxxy", "vox.test")}
    assert all(KEY not in " ".join(argv) for argv, _ in calls)  # never on a command line
    ref = config_mod.load_config().api_key_ref
    assert ref == "keychain:io.automaticai.voxxy/vox.test" and is_key_ref(ref)
    client_mod._REF_CACHE.clear()
    assert env_api_key() == KEY
    assert not (home / "keys").exists()


def test_a_keychain_that_does_not_keep_the_key_fails_loudly(monkeypatch, server, home) -> None:
    monkeypatch.setattr(keystore, "is_mac", lambda: True)
    monkeypatch.setattr(keystore.subprocess, "run", lambda argv, **kw: SimpleNamespace(returncode=44, stdout=b""))
    result = runner.invoke(app, ["join", LINK])
    assert result.exit_code == 1
    assert "Keychain" in result.output and "ask for a new one" in result.output
    assert not config_mod.CONFIG_PATH.exists()


def test_operator_invites_lists_and_revokes(server) -> None:
    result = runner.invoke(app, ["clients", "invite", "pete", "-v", "house-f1", "-v", "house-m1",
                                 "--daily-chars", "5000"])
    assert result.exit_code == 0, result.output
    assert LINK in result.output
    sent = server.seen[-1]
    assert sent.headers["authorization"] == "Bearer op-key"
    assert json.loads(sent.content) == {"voices": ["house-f1", "house-m1"], "daily_chars": 5000}
    listed = runner.invoke(app, ["clients", "list"])
    assert listed.exit_code == 0 and "pete" in listed.output and "joined" in listed.output
    revoked = runner.invoke(app, ["clients", "revoke", "pete"])
    assert revoked.exit_code == 0 and server.seen[-1].method == "DELETE"


def test_operator_commands_need_the_operator_key(server, monkeypatch) -> None:
    monkeypatch.delenv("VOX_OPERATOR_KEY", raising=False)
    monkeypatch.delenv("VOX_OPERATOR_KEY_REF", raising=False)
    result = runner.invoke(app, ["clients", "list"])
    assert result.exit_code == 2 and "operator key" in result.output

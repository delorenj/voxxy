"""Client keys (app/clients.py): the operator invites a client by name, the client joins once, and its key can only speak
in its own voices, on the local engines, within its daily budget.

Same harness as test_synthesize_routing: bare TestClient, fake engines, in-memory voice repo, memory client store."""

from __future__ import annotations

import pytest

from app import clients as clients_mod
from tests.test_synthesize_routing import FakeEngine, vox  # noqa: F401  (vox is a fixture)

ROOT, OPERATOR = "root-key-0123456789", "operator-key-0123456789"


@pytest.fixture()
def keys(monkeypatch, vox):  # noqa: F811
    monkeypatch.setenv("VOX_API_KEY", ROOT)
    monkeypatch.setenv("VOX_OPERATOR_KEY", OPERATOR)
    registry = clients_mod.Clients(clients_mod.MemoryClientStore())
    clients_mod.install(registry)
    voxcpm, eleven = FakeEngine("voxcpm"), FakeEngine("elevenlabs", accepts_reference=False)
    client = vox(voxcpm, eleven)
    client.registry, client.voxcpm, client.eleven = registry, voxcpm, eleven  # type: ignore[attr-defined]
    yield client
    clients_mod.install(None)


def op(client, method, path, **kw):
    return client.request(method, path, headers={"X-API-Key": OPERATOR}, **kw)


def invite(client, name="pete", voices=("house-f1",), daily_chars=1_000):
    r = op(client, "POST", f"/clients/{name}/invite", json={"voices": list(voices), "daily_chars": daily_chars})
    assert r.status_code == 200, r.text
    return r.json()


def join(client, link):
    return client.post("/clients/join", json={"code": link.split("#", 1)[1]})


def as_client(key):
    return {"Authorization": f"Bearer {key}"}


def joined(client, **kw):
    out = join(client, invite(client, **kw)["link"])
    assert out.status_code == 200, out.text
    return out.json()["key"]


def test_the_operator_invites_and_the_link_works_once(keys) -> None:
    out = invite(keys)
    assert out["link"].startswith("http://testserver/join#")
    assert out["expires_in"] == 7 * 86400 and out["joined"] is False
    first = join(keys, out["link"])
    assert first.status_code == 200
    body = first.json()
    assert body["key"].startswith("vxc_") and body["voices"] == ["house-f1"] and body["name"] == "pete"
    again = join(keys, out["link"])
    assert again.status_code == 404 and again.headers["x-vox-error"] == "invalid_or_used_code"
    listed = op(keys, "GET", "/clients").json()
    assert listed == [{"name": "pete", "voices": ["house-f1"], "daily_chars": 1000, "joined": True,
                       "joined_at": listed[0]["joined_at"], "revoked_at": None}]
    assert body["key"] not in op(keys, "GET", "/clients").text


def test_only_the_operator_key_invites_lists_and_revokes(keys) -> None:
    for headers in ({}, {"X-API-Key": ROOT}):
        r = keys.post("/clients/pete/invite", json={"voices": ["house-f1"]}, headers=headers)
        assert r.status_code in (401, 403), r.status_code
    key = joined(keys)
    assert keys.get("/clients", headers=as_client(key)).status_code == 403
    assert keys.post("/clients/x/invite", json={"voices": ["house-f1"]}, headers=as_client(key)).status_code == 403


def test_an_invite_names_only_voices_that_exist_and_may_be_spoken(keys) -> None:
    r = op(keys, "POST", "/clients/pete/invite", json={"voices": ["nobody"]})
    assert r.status_code == 422
    r = op(keys, "POST", "/clients/Bad_Name/invite", json={"voices": ["house-f1"]})
    assert r.status_code == 422 and r.headers["x-vox-error"] == "invalid_name"
    r = op(keys, "POST", "/clients/pete/invite", json={"voices": ["house-f1"], "daily_chars": 5})
    assert r.status_code == 422 and r.headers["x-vox-error"] == "invalid_daily_chars"


def test_a_client_key_speaks_in_its_voices_on_the_local_engines_only(keys) -> None:
    key = joined(keys)
    r = keys.post("/synthesize", json={"text": "hello", "voice": "house-f1"}, headers=as_client(key))
    assert r.status_code == 200, r.text
    assert len(keys.voxcpm.calls) == 1
    keys.voxcpm.fail = RuntimeError("gpu down")
    r = keys.post("/synthesize", json={"text": "hello", "voice": "house-f1"}, headers=as_client(key))
    assert r.status_code == 503
    assert keys.eleven.calls == [], "a client key never reaches the paid fallback"


def test_a_client_key_cannot_use_another_voice_a_clip_or_any_other_route(keys) -> None:
    key = joined(keys)
    h = as_client(key)
    r = keys.post("/synthesize", json={"text": "hello", "voice": "rick"}, headers=h)
    assert r.status_code == 403 and r.headers["x-vox-error"] == "client_key_voice"
    r = keys.post("/synthesize", json={"text": "hello"}, headers=h)
    assert r.status_code == 403 and r.headers["x-vox-error"] == "client_key_voice"
    r = keys.post("/synthesize-url", json={"text": "hi", "voice": "house-f1", "reference_audio_b64": "AAAA"}, headers=h)
    assert r.status_code == 403 and r.headers["x-vox-error"] == "client_key_field"
    r = keys.post("/synthesize", json={"text": "hi", "voice": "house-f1", "engines": ["elevenlabs"]}, headers=h)
    assert r.status_code == 403 and r.headers["x-vox-error"] == "client_key_field"
    r = keys.post("/v1/audio/speech", json={"input": "hi", "voice": {"id": "rick"}}, headers=h)
    assert r.status_code == 403
    for method, path in (("DELETE", "/voices/rick"), ("POST", "/voices"), ("GET", "/mcp/"), ("POST", "/sink/k/say"),
                         ("GET", "/consent/reviews"), ("POST", "/voices/design"), ("GET", "/license")):
        r = keys.request(method, path, headers=h)
        assert r.status_code == 403 and r.headers["x-vox-error"] == "client_key_scope", (method, path, r.status_code)
    assert keys.voxcpm.calls == []


def test_a_client_key_sees_only_its_own_voices(keys) -> None:
    key = joined(keys)
    assert [v["name"] for v in keys.get("/voices", headers=as_client(key)).json()] == ["house-f1"]
    assert [v["id"] for v in keys.get("/v1/audio/voices", headers=as_client(key)).json()["voices"]] == ["house-f1"]
    assert [v["name"] for v in keys.get("/voices", headers={"X-API-Key": ROOT}).json()] == ["house-f1", "rick"]


def test_the_daily_budget_is_counted_in_characters(keys) -> None:
    key = joined(keys, daily_chars=1_000)
    h = as_client(key)
    assert keys.post("/synthesize", json={"text": "a" * 900, "voice": "house-f1"}, headers=h).status_code == 200
    r = keys.post("/synthesize", json={"text": "a" * 200, "voice": "house-f1"}, headers=h)
    assert r.status_code == 429 and r.headers["x-vox-error"] == "client_daily_budget"
    assert keys.post("/synthesize", json={"text": "a" * 100, "voice": "house-f1"}, headers=h).status_code == 200


def test_revoking_or_joining_again_ends_the_old_key(keys) -> None:
    old = joined(keys)
    new = joined(keys)
    assert keys.get("/voices", headers=as_client(old)).status_code == 401
    assert keys.get("/voices", headers=as_client(new)).status_code == 200
    assert op(keys, "DELETE", "/clients/pete").json() == {"name": "pete", "revoked": True}
    assert keys.get("/voices", headers=as_client(new)).status_code == 401
    assert op(keys, "DELETE", "/clients/nobody").status_code == 404


def test_reinviting_voids_the_unused_link_and_a_made_up_key_is_just_unauthorized(keys) -> None:
    first, second = invite(keys)["link"], invite(keys)["link"]
    assert join(keys, first).status_code == 404
    assert join(keys, second).status_code == 200
    assert keys.get("/voices", headers=as_client("vxc_made-up")).status_code == 401


def test_join_failures_are_limited_and_the_join_page_is_public(keys) -> None:
    for _ in range(clients_mod.JOIN_FAILURES_PER_HOUR):
        assert keys.post("/clients/join", json={"code": "x" * 30}).status_code == 404
    r = keys.post("/clients/join", json={"code": "x" * 30})
    assert r.status_code == 429 and r.headers["x-vox-error"] == "join_rate_limited"
    page = keys.get("/join")
    assert page.status_code == 200 and "voxxy join" in page.text

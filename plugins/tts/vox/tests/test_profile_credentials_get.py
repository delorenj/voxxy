"""GET-only provider credential regressions against the installed Hermes scope API."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import logging
import os
from pathlib import Path
import subprocess
import threading

import httpx
import pytest
from agent.runtime_scope import bind_state, scope_for_profile
from agent.secret_scope import UnscopedSecretError, get_secret_str, reset_multiplex_context, set_multiplex_context

PLUGIN = Path(__file__).resolve().parents[1] / "__init__.py"
TARGET = "https://vox.delo.sh/voices"


@pytest.fixture(scope="module")
def vox():
    # Reruns in an isolated candidate can require this guard; ordinary checkouts
    # remain testable after the candidate is eventually integrated.
    if os.environ.get("VOX_TEST_ISOLATED_ONLY") == "1" or os.environ.get("VOX_SCOPED_GET_LIVE") == "1":
        assert ".worktrees" in PLUGIN.parts
        assert PLUGIN.resolve() != Path("/home/delorenj/.hermes/plugins/vox/__init__.py").resolve()
    spec = importlib.util.spec_from_file_location("vox_scoped_get_test", PLUGIN)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "launch"))
    monkeypatch.delenv("VOX_API_KEY", raising=False)
    monkeypatch.delenv("VOX_API_KEY_REF", raising=False)
    monkeypatch.delenv("VOX_URL", raising=False)
    for name in ("launch", "a", "b"):
        home = tmp_path / name
        home.mkdir()
        (home / "config.yaml").write_text("tts:\n  provider: vox\n  vox:\n    base_url: https://vox.delo.sh\n")
    return tmp_path


def bound(homes, name, secrets):
    return bind_state(scope_for_profile(homes / name), secrets=secrets, terminal=False)


def checked_provider(vox, expected, **kwargs):
    seen = []
    def handler(request):
        assert request.method == "GET" and str(request.url) == TARGET
        assert request.headers.get("authorization") == (f"Bearer {expected}" if expected else None)
        assert request.headers.get("x-api-key") == expected
        seen.append(True)
        return httpx.Response(200, json=[])
    provider = vox.VoxTTSProvider(base_url="https://vox.delo.sh", transport=httpx.MockTransport(handler), **kwargs)
    return provider, seen


def send(vox, expected, **kwargs):
    provider, seen = checked_provider(vox, expected, **kwargs)
    assert provider._request("GET", "/voices").status_code == 200
    assert seen == [True]


@pytest.mark.parametrize("ambient", [None, "dummy-ambient"])
def test_profile_key_over_ambient(vox, homes, monkeypatch, ambient):
    if ambient:
        monkeypatch.setenv("VOX_API_KEY", ambient)
    token = set_multiplex_context(True)
    try:
        with bound(homes, "a", {"VOX_API_KEY": "dummy-profile-a"}):
            assert get_secret_str("VOX_API_KEY") == "dummy-profile-a"
            send(vox, "dummy-profile-a")
    finally:
        reset_multiplex_context(token)


def test_simultaneous_profiles(vox, homes, monkeypatch):
    monkeypatch.setenv("VOX_API_KEY", "dummy-ambient")
    barrier = threading.Barrier(2)
    def worker(name, key):
        token = set_multiplex_context(True)
        try:
            with bound(homes, name, {"VOX_API_KEY": key}):
                barrier.wait(timeout=10)
                send(vox, key)
        finally:
            reset_multiplex_context(token)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(worker, "a", "dummy-a"), pool.submit(worker, "b", "dummy-b")]
        for task in tasks:
            task.result(timeout=20)


def test_scoped_miss_and_unbound_multiplex_fail_closed(vox, homes, monkeypatch):
    monkeypatch.setenv("VOX_API_KEY", "dummy-ambient")
    monkeypatch.setenv("VOX_API_KEY_REF", "op://ambient/secret/key")
    token = set_multiplex_context(True)
    try:
        with bound(homes, "a", {}):
            send(vox, None)
        provider, seen = checked_provider(vox, None)
        with pytest.raises(UnscopedSecretError):
            provider._request("GET", "/voices")
        assert seen == []
    finally:
        reset_multiplex_context(token)


def test_single_profile_ambient_fallback(vox, homes, monkeypatch):
    monkeypatch.setenv("VOX_API_KEY", "dummy-single")
    token = set_multiplex_context(False)
    try:
        with bound(homes, "launch", {}):
            send(vox, "dummy-single")
        send(vox, "dummy-single")
    finally:
        reset_multiplex_context(token)


def test_explicit_and_reference_precedence(vox, homes, monkeypatch):
    monkeypatch.setenv("VOX_API_KEY", "dummy-ambient")
    monkeypatch.setenv("VOX_API_KEY_REF", "op://ambient/item/key")
    calls = []
    monkeypatch.setattr(vox, "_read_op_ref", lambda ref: calls.append(ref) or "dummy-ref-result")
    token = set_multiplex_context(True)
    try:
        with bound(homes, "a", {"VOX_API_KEY": "dummy-scoped", "VOX_API_KEY_REF": "op://scoped/item/key"}):
            monkeypatch.setattr(vox.VoxTTSProvider, "_service_config", staticmethod(lambda: {"api_key": "dummy-config", "api_key_ref": "op://config/item/key"}))
            send(vox, "dummy-constructor", api_key="dummy-constructor")
            send(vox, "dummy-config")
            monkeypatch.setattr(vox.VoxTTSProvider, "_service_config", staticmethod(lambda: {"api_key_ref": "op://config/item/key"}))
            send(vox, "dummy-scoped")
        with bound(homes, "a", {"VOX_API_KEY_REF": "op://scoped/item/key"}):
            send(vox, "dummy-ref-result")
            assert calls == ["op://config/item/key"]
            monkeypatch.setattr(vox.VoxTTSProvider, "_service_config", staticmethod(lambda: {}))
            send(vox, "dummy-ref-result")
            assert calls[-1] == "op://scoped/item/key"
        with bound(homes, "b", {}):
            send(vox, None)
            assert len(calls) == 2
    finally:
        reset_multiplex_context(token)


@pytest.mark.parametrize("source", ["constructor", "config", "scope", "ref-result"])
def test_unresolved_reference_never_sent(vox, homes, monkeypatch, source):
    raw = "op://dummy/item/key"
    config = {"api_key": raw} if source == "config" else ({"api_key_ref": raw} if source == "ref-result" else {})
    monkeypatch.setattr(vox.VoxTTSProvider, "_service_config", staticmethod(lambda: config))
    monkeypatch.setattr(vox, "_read_op_ref", lambda ref: raw)
    token = set_multiplex_context(True)
    try:
        with bound(homes, "a", {"VOX_API_KEY": raw} if source == "scope" else {}):
            send(vox, None, **({"api_key": raw} if source == "constructor" else {}))
    finally:
        reset_multiplex_context(token)


def test_unresolved_op_read_is_not_cached(vox, homes, monkeypatch):
    reference = "op://dummy/item/key"
    results = iter([reference, "dummy-resolved"])
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=next(results), stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(vox, "_OP_REF_CACHE", {})
    monkeypatch.setattr(vox.VoxTTSProvider, "_service_config", staticmethod(lambda: {"api_key_ref": reference}))
    token = set_multiplex_context(True)
    try:
        with bound(homes, "a", {}):
            send(vox, None)
            send(vox, "dummy-resolved")
            send(vox, "dummy-resolved")
        assert len(calls) == 2
    finally:
        reset_multiplex_context(token)


class GuardedTransport(httpx.BaseTransport):
    def __init__(self, inner=None):
        self.inner = inner or httpx.HTTPTransport(trust_env=False, retries=0)
    def handle_request(self, request):
        if request.method != "GET" or str(request.url) != TARGET:
            raise RuntimeError("blocked non-allowlisted request")
        return self.inner.handle_request(request)
    def close(self):
        self.inner.close()


def test_guard_blocks_methods_hosts_and_redirects():
    inner = httpx.MockTransport(lambda req: httpx.Response(302, headers={"location": "https://other.invalid/voices"}))
    with httpx.Client(transport=GuardedTransport(inner), follow_redirects=True, trust_env=False) as client:
        with pytest.raises(RuntimeError, match="blocked"):
            client.get(TARGET)
        with pytest.raises(RuntimeError, match="blocked"):
            client.post(TARGET)
        with pytest.raises(RuntimeError, match="blocked"):
            client.get("https://other.invalid/voices")


@pytest.mark.skipif(os.environ.get("VOX_SCOPED_GET_LIVE") != "1", reason="explicit live GET opt-in required")
def test_live_scoped_provider_get_only(vox, homes, monkeypatch):
    # Suppress URL/status debug logging; never print credentials or response content.
    logging.getLogger("httpx").disabled = True
    logging.getLogger("httpcore").disabled = True
    result = subprocess.run(["op", "read", "--no-newline", "op://DeLoSecrets/mpxfavdfzeqh7ahqc2r3qa6aki/credential"], capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0 or not result.stdout.strip() or result.stdout.strip().startswith("op://"):
        pytest.fail("credential read failed or returned an unresolved reference", pytrace=False)
    key = result.stdout.strip()
    del result
    token = set_multiplex_context(True)
    try:
        for ambient in (None, "dummy-ambient"):
            if ambient:
                monkeypatch.setenv("VOX_API_KEY", ambient)
            else:
                monkeypatch.delenv("VOX_API_KEY", raising=False)
            with bound(homes, "a", {"VOX_API_KEY": key}):
                provider = vox.VoxTTSProvider(base_url="https://vox.delo.sh", transport=GuardedTransport())
                response = provider._request("GET", "/voices")
                if response.status_code != 200:
                    pytest.fail(f"guarded provider GET returned HTTP {response.status_code}", pytrace=False)
    finally:
        reset_multiplex_context(token)

"""Real Hermes modules + maintained Vox provider; all synthesis/delivery is mocked.

The config files below are rendered-input fixtures, not a registry/assignment writer.
No function is reconstructed with AST or replaced with a model of Hermes dispatch.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
import yaml

from test_vox_tts_plugin import _load_plugin_module, _ogg_opus_bytes


@contextlib.contextmanager
def profile_home(home):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(home)
    try:
        yield
    finally:
        reset_hermes_home_override(token)


def render_config(home: Path, voice=None, *, service_voice: str | None = "house-m1", cap=500):
    home.mkdir(exist_ok=True)
    tts = {"provider": "vox", "output_format": "ogg",
           "vox": {"base_url": "https://vox.example", "voice": service_voice, "max_text_length": cap}}
    if voice is not None:
        tts["voice"] = voice
    (home / "config.yaml").write_text(yaml.safe_dump({"tts": tts}))


@pytest.fixture
def reply_runtime(monkeypatch):
    from agent import tts_registry
    from hermes_cli import plugins
    from tools import tts_tool

    module = _load_plugin_module()
    requests = []
    on_post = Mock()

    def handle(request):
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/synthesize-url":
            requests.append(json.loads(request.content))
            on_post()
            return httpx.Response(200, json={"audio_url": "/audio/mock.ogg", "engine": "voxcpm"})
        assert request.url.path == "/audio/mock.ogg"
        return httpx.Response(200, content=_ogg_opus_bytes())

    provider = module.VoxTTSProvider(transport=httpx.MockTransport(handle))
    # Only plugin discovery is bypassed: registry, config loader, dispatcher,
    # chunking and provider.synthesize are the actual source implementations.
    tts_registry._reset_for_tests()
    tts_registry.register_provider(provider)
    monkeypatch.setattr(plugins, "_ensure_plugins_discovered", lambda force=False: None)
    monkeypatch.setattr(tts_tool, "_session_platform", lambda: ("telegram", True))
    monkeypatch.setattr(tts_tool, "_repair_ogg_container", lambda path: path)
    delivery = Mock(side_effect=lambda paths, *args, **kwargs: (paths, False))
    monkeypatch.setattr(tts_tool, "_build_audio_delivery_files", delivery)

    def reply(home, name="reply"):
        with profile_home(home):
            result = json.loads(tts_tool.text_to_speech_tool(
                "A short reply.", str(home / f"{name}.ogg"), transform_text=False))
        assert result["success"] is True, result
        assert result["voice_compatible"] is True
        assert Path(result["file_path"]).read_bytes() == _ogg_opus_bytes()
        return result

    yield SimpleNamespace(provider=provider, requests=requests, on_post=on_post,
                          delivery=delivery, reply=reply, tool=tts_tool)
    tts_registry._reset_for_tests()


def test_two_rendered_profiles_change_and_clear_on_next_reply(tmp_path, monkeypatch, reply_runtime):
    rt = reply_runtime
    a, b = tmp_path / "agent-a", tmp_path / "agent-b"
    render_config(a, "carlin")
    render_config(b, "brule")
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")
    rt.reply(a)
    rt.reply(b)
    render_config(a, "peter")
    rt.reply(a, "changed")
    # Clearing removes the rendered assignment, not the shared service fallback.
    render_config(a)
    rt.reply(a, "cleared")
    rt.reply(b, "unchanged")
    assert [r["voice"] for r in rt.requests] == ["carlin", "brule", "peter", "house-m1", "brule"]
    assert rt.delivery.call_count == 5
    # No stale registered voice survives when only legacy/default fallback remains.
    render_config(a, service_voice=None)
    rt.reply(a, "legacy")
    monkeypatch.delenv("VOX_VOICE")
    rt.reply(a, "builtin")
    assert [r["voice"] for r in rt.requests[-2:]] == ["legacy-pin", "rick"]


@pytest.mark.parametrize("next_voice", ["brule", None])
def test_rendered_voice_is_stable_across_inflight_chunks(tmp_path, monkeypatch, reply_runtime, next_voice):
    rt = reply_runtime
    home = tmp_path / "agent-a"
    render_config(home, "carlin", cap=30)
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")

    def change_assignment():
        render_config(home, next_voice, cap=30)
        monkeypatch.setenv("VOX_VOICE", "changed-pin")

    rt.on_post.side_effect = change_assignment
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool(
            "First sentence is ready. Second sentence is ready.",
            str(home / "inflight.ogg"), transform_text=False))
    assert result["success"] is True, result
    assert result["chunk_count"] == 2
    assert [r["voice"] for r in rt.requests] == ["carlin", "carlin"]
    rt.on_post.side_effect = None
    rt.reply(home, "next")
    assert rt.requests[-1]["voice"] == (next_voice or "house-m1")


def test_auto_tts_reenters_source_scope_but_does_not_carry_responder_identity(tmp_path, monkeypatch, reply_runtime):
    from gateway.platforms.base_auto_tts import synthesize_auto_tts

    rt = reply_runtime
    parent, child = tmp_path / "parent", tmp_path / "child"
    render_config(parent, "carlin")
    render_config(child, "brule")
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")
    entered = []

    @contextlib.asynccontextmanager
    async def source_scope(source):
        entered.append(source)
        with profile_home(source):
            yield

    adapter = SimpleNamespace(platform="telegram", name="telegram", prepare_tts_text=lambda text: text,
                              gateway_runner=SimpleNamespace(_async_profile_scope_for_source=source_scope))
    # The real entrypoint uses asyncio.to_thread; the context-local home must cross it.
    for source in (parent, child):
        paths, requested = asyncio.run(synthesize_auto_tts(
            adapter, "A source reply.", source, lambda platform: str(source / "auto.ogg")))
        assert paths == [requested]
    assert entered == [parent, child]
    assert [r["voice"] for r in rt.requests] == ["carlin", "brule"]
    # A delegated child's text returned through the parent's source still speaks as
    # the parent. This is an observed owner seam, NOT delegated final-reply proof.
    asyncio.run(synthesize_auto_tts(adapter, "Delegated child result.", parent,
                                   lambda platform: str(parent / "delegated.ogg")))
    assert rt.requests[-1]["voice"] == "carlin"


def test_child_profile_scope_uses_child_voice_and_restores_parent(tmp_path, monkeypatch, reply_runtime):
    from tools.delegate_tool_routes import child_profile_scope

    rt = reply_runtime
    parent, child = tmp_path / "parent", tmp_path / "child"
    render_config(parent, "carlin")
    render_config(child, "brule")
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")
    with profile_home(parent):
        with child_profile_scope(SimpleNamespace(_delegate_profile_home=child)):
            result = json.loads(rt.tool.text_to_speech_tool(
                "A child reply.", str(child / "delegated.ogg"), transform_text=False))
            assert result["success"] is True, result
        result = json.loads(rt.tool.text_to_speech_tool(
            "A parent reply.", str(parent / "restored.ogg"), transform_text=False))
        assert result["success"] is True, result
    assert [r["voice"] for r in rt.requests] == ["brule", "carlin"]


@pytest.mark.parametrize("status", [404, 503])
def test_invalid_assignment_or_unavailable_engine_fails_without_voice_substitution(
    tmp_path, monkeypatch, reply_runtime, status,
):
    rt = reply_runtime
    home = tmp_path / "agent"
    render_config(home, "unavailable-voice")
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")
    seen = []

    def fail(request):
        seen.append(json.loads(request.content)["voice"])
        return httpx.Response(status, json={"detail": "unavailable"})

    rt.provider._transport = httpx.MockTransport(fail)
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool(
            "A short reply.", str(home / "failed.ogg"), transform_text=False))
    assert result["success"] is False
    assert seen == ["unavailable-voice"]
    assert rt.delivery.call_count == 0
    assert not (home / "failed.ogg").exists()


def test_sentence_fallback_reloads_voice_between_invocations_owner_seam(tmp_path, monkeypatch, reply_runtime):
    import threading
    from tools.tts_tool_speaker import _SyncSentencePipeline

    rt = reply_runtime
    home = tmp_path / "agent"
    render_config(home, "carlin")
    monkeypatch.setenv("VOX_VOICE", "legacy-pin")
    # Exercise the real synthesis entrypoint without starting its playback worker.
    pipeline = _SyncSentencePipeline.__new__(_SyncSentencePipeline)
    pipeline._stop = threading.Event()
    written = []
    try:
        with profile_home(home):
            written.append(pipeline._synthesize_to_tmp("First sentence."))
            render_config(home, "brule")
            written.append(pipeline._synthesize_to_tmp("Second sentence."))
        assert all(path and Path(path).exists() for path in written)
        # Records the actual limitation rather than counterfeiting a frozen reply.
        assert [r["voice"] for r in rt.requests] == ["carlin", "brule"]
    finally:
        for path in written:
            if path:
                Path(path).unlink(missing_ok=True)


def test_persona_transform_and_synthesis_share_registered_voice(tmp_path, monkeypatch, reply_runtime):
    import importlib.util
    import sys
    from hermes_cli import plugins

    rt = reply_runtime
    home = tmp_path / "agent"
    render_config(home, "peter")
    config = yaml.safe_load((home / "config.yaml").read_text())
    config["tts"]["persona"] = {"enabled": True}
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    source = Path(__file__).resolve().parents[3] / "voice-persona" / "__init__.py"
    spec = importlib.util.spec_from_file_location("reply_persona_under_test", source)
    assert spec and spec.loader
    persona = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, persona)
    spec.loader.exec_module(persona)
    seen = []
    monkeypatch.setattr(persona, "_fetch_voice_record", lambda base, voice, *args: seen.append(voice) or {})
    monkeypatch.setattr(persona, "_call_llm_text", lambda *args, **kwargs: "A short reply.")
    monkeypatch.setattr(plugins, "has_hook", lambda name: name == "transform_tts_text")
    monkeypatch.setattr(plugins, "invoke_hook", lambda name, **kwargs: [persona.transform_tts_text(**kwargs)])
    monkeypatch.setenv("VOX_VOICE", "carlin")
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool("A short reply.", str(home / "persona.ogg")))
    assert result["success"] is True, result
    assert seen == ["peter"]
    assert [r["voice"] for r in rt.requests] == ["peter"]


def test_known_gap_cleared_fallback_drifts_between_chunks(tmp_path, reply_runtime):
    """OBSERVATION, not AC: an absent tts.voice has no reply-level snapshot."""
    rt = reply_runtime
    home = tmp_path / "cleared-agent"
    render_config(home, service_voice="carlin", cap=30)
    rt.on_post.side_effect = lambda: render_config(home, service_voice="brule", cap=30)
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool(
            "First sentence is ready. Second sentence is ready.",
            str(home / "cleared.ogg"), transform_text=False))
    assert result["success"] is True and result["chunk_count"] == 2
    assert [r["voice"] for r in rt.requests] == ["carlin", "brule"]


def test_known_gap_legacy_pin_drifts_between_chunks(tmp_path, monkeypatch, reply_runtime):
    """OBSERVATION, not AC: the mutable legacy fallback also changes mid-reply."""
    rt = reply_runtime
    home = tmp_path / "legacy-agent"
    render_config(home, service_voice=None, cap=30)
    monkeypatch.setenv("VOX_VOICE", "carlin")
    rt.on_post.side_effect = lambda: monkeypatch.setenv("VOX_VOICE", "brule")
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool(
            "First sentence is ready. Second sentence is ready.",
            str(home / "legacy.ogg"), transform_text=False))
    assert result["success"] is True and result["chunk_count"] == 2
    assert [r["voice"] for r in rt.requests] == ["carlin", "brule"]


def test_known_gap_cleared_persona_and_synthesis_diverge(tmp_path, monkeypatch, reply_runtime):
    """OBSERVATION, not AC: fallback can change between hook and provider."""
    import importlib.util
    import sys
    from hermes_cli import plugins

    rt = reply_runtime
    home = tmp_path / "persona-agent"
    render_config(home, service_voice="carlin")
    config = yaml.safe_load((home / "config.yaml").read_text())
    config["tts"]["persona"] = {"enabled": True}
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    source = Path(__file__).resolve().parents[3] / "voice-persona" / "__init__.py"
    spec = importlib.util.spec_from_file_location("reply_persona_gap_under_test", source)
    assert spec and spec.loader
    persona = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, persona)
    spec.loader.exec_module(persona)
    seen = []
    monkeypatch.setattr(persona, "_fetch_voice_record", lambda base, voice, *args: seen.append(voice) or {})

    def rewrite(*args, **kwargs):
        render_config(home, service_voice="brule")
        return "A short reply."

    monkeypatch.setattr(persona, "_call_llm_text", rewrite)
    monkeypatch.setattr(plugins, "has_hook", lambda name: name == "transform_tts_text")
    monkeypatch.setattr(plugins, "invoke_hook", lambda name, **kwargs: [persona.transform_tts_text(**kwargs)])
    with profile_home(home):
        result = json.loads(rt.tool.text_to_speech_tool("A short reply.", str(home / "persona.ogg")))
    assert result["success"] is True
    assert seen == ["carlin"]
    assert [r["voice"] for r in rt.requests] == ["brule"]


def test_known_gap_http_200_stock_fallback_still_delivers(tmp_path, reply_runtime):
    """OBSERVATION, not AC: success does not guarantee the selected clone."""
    rt = reply_runtime
    home = tmp_path / "stock-fallback-agent"
    render_config(home, "carlin")

    def handle(request):
        if request.url.path == "/synthesize-url":
            return httpx.Response(200, json={"audio_url": "/audio/mock.ogg", "engine": "elevenlabs"})
        return httpx.Response(200, content=_ogg_opus_bytes())

    rt.provider._transport = httpx.MockTransport(handle)
    result = rt.reply(home)
    assert result["success"] is True
    assert rt.delivery.call_count == 1

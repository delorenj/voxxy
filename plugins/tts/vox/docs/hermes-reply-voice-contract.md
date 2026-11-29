# Hermes reply-voice boundary

This document is the local VOXXY-8 evidence pack for the maintained `tts/vox`
provider. It records the real Hermes seams that were read, what is proved with
synthesis and delivery mocked, and what still belongs to separately authorized
Hermes/Holocene/live-runtime work.

Belsky level: **fix the reply voice for every Hermes profile agent with a
registered reply voice, not for one Holocene desk and not for every TTS
vendor.** The same precedence is mirrored in `voice-persona` so the persona
follows the voice that will actually be synthesized.

## Contract

1. The assignment owner renders the selected voice into the responding Hermes
   profile's top-level `tts.voice`.
2. For a registered plugin provider, Hermes passes that scoped value as
   `synthesize(voice=...)` on each TTS invocation.
3. The Vox provider resolves voices in this order:

   ```text
   explicit nonblank voice= argument
   > constructor default_voice (when one was supplied)
   > tts.vox.voice (service/provider default)
   > legacy process VOX_VOICE
   > built-in rick
   ```

4. `voice-persona` uses the same effective voice for its Vox lookup:
   Hermes-supplied voice, then `tts.vox.voice`, then legacy `VOX_VOICE`.
   Explicit profile `tts.persona.file` and `tts.persona.name` still win before
   any voice-derived lookup.
5. The provider does not cache an assignment. The next invocation reads the
   current rendered config through Hermes; an explicit voice already supplied
   to a chunked invocation remains stable for all chunks in that invocation.
6. Holocene remains a consumer of this contract. It must not acquire another
   roster or assignment writer.

`VOX_VOICE` is deliberately demoted from an override to a last-resort legacy
default. That is a compatibility change for installs that relied on one shared
config plus per-process pins; migration is gated below.

## Real Hermes source anchors

Read-only source used for the contract (no Hermes or installed runtime files
were edited):

| Hermes source | Anchor used | SHA-256 at review time |
| --- | --- | --- |
| `hermes_cli/config.py` | `load_config()` at line 1874; cache is keyed on file signature and returns a deepcopy (comments at lines 171-180) | `7bf5972ed652c9d5b100f90c00ade5f31a776eb0764c70cccdf806b3c52af9a4` |
| `tools/tts_tool_plugins.py` | `_plugin_voice_kwargs()` at lines 47-54 returns top-level `tts.voice`; registered plugin dispatch at lines 98-110 calls `plugin_provider.synthesize(..., **kwargs)` | `3f52c347913cfb7720ec78d5e594b45cda804b3aced189adce545d703cd9bce9` |
| `tools/tts_tool_transform.py` | `resolve_configured_voice()` at lines 33-47 uses top-level `tts.voice` first for registered plugins; `apply_tts_text_transform()` at lines 87-99 invokes the hook with that voice | `04426319723cd720621f33d6eb6195d1801f3c8b808a5c2496334522a9072b2a` |
| `tools/tts_tool.py` | `text_to_speech_tool()` at lines 465-501 applies the whole-text transform before chunking; tool registration at lines 697-703 | `80cf1871ebb177dd5ca58146a8ebafd01337aa362934ef1a9cd556e858c0f33f` |
| `gateway/platforms/base_auto_tts.py` | `_profile_scope()` at lines 19-24 re-enters the runner's source-profile scope; `synthesize_auto_tts()` at lines 37-45 runs TTS inside it | `ecae6d1d02fb7db93ed71ed182afe71b69493762668d73f6b69b94c9f2538ee0` |
| `tools/delegate_tool_routes.py` | `delegated_profile_scope()` at lines 122-157 binds a delegated child profile; `child_profile_scope()` at lines 159-163 scopes child work; `_profile_route()` at lines 200-209 loads the child profile config | `af624c6c38175223006f2112699727abdd456750ac1fe6a4923d3a099fbe09af` |
| `tools/tts_tool_speaker.py` | `_synthesize_to_tmp()` at lines 127-136 invokes `text_to_speech_tool(..., transform_text=False)` once per sentence | `820e4a5c47ca67ea4a6b7534a0b5903f4423c1d0f0f55c2b2f4a388de594f709` |

## Mocked proof

The focused suites exercise the real Hermes config loader, TTS registry,
dispatcher, transform hook, gateway auto-TTS function, delegated profile scope,
and maintained Vox provider. Only plugin discovery, network synthesis, audio
delivery, playback, persona voice-record fetch, and the persona LLM call are
mocked. No installed profile, credential, live Vox service, network synthesis,
or audible playback is used.

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 \
PYTHONPATH=/home/delorenj/.hermes/hermes-agent \
VOX_LIVE_TEST=0 \
uv run --no-sync python -m pytest -q \
  plugins/tts/vox/tests plugins/voice-persona/tests \
  --basetemp="$TMPDIR/voxxy-8-expanded"
```

Result: **83 passed, 1 skipped** (the skip is the explicitly live Vox synthesis
test). The tests map to the acceptance criteria as follows:

- **Registered rendered assignment beats legacy process pin:**
  `test_reply_voice_precedence_and_safe_defaults` (provider precedence and
  malformed-value handling), `test_constructor_voice_is_a_default_not_an_override`,
  `test_vox_requested_voice_beats_legacy_pin_for_persona`, and
  `test_vox_persona_fallback_follows_service_voice_before_legacy_pin`.
- **Two distinct profile voices, change and clearing on next reply:**
  `test_two_rendered_profiles_change_and_clear_on_next_reply` proves
  `carlin` and `brule`, a later change to `peter`, clearing to the service
  fallback `house-m1`, then legacy `VOX_VOICE`, then built-in `rick`.
- **Stable in-flight voice:** `test_rendered_voice_is_stable_across_inflight_chunks`
  keeps both chunks on `carlin` even when the rendered config and `VOX_VOICE`
  change between chunk requests; the next reply uses the changed or cleared
  assignment.
- **Real source scope:** `test_auto_tts_reenters_source_scope_but_does_not_carry_responder_identity`
  exercises `synthesize_auto_tts()` with the runner's source-profile scope and
  proves separate parent/child source voices. It also records that a child
  result returned through the parent's source still speaks as the parent.
- **Delegated profile boundary:** `test_child_profile_scope_uses_child_voice_and_restores_parent`
  exercises `child_profile_scope()` with the real Hermes home override and
  proves the child voice inside the scope and parent voice after exit.
- **Safe fallback without substitution:** `test_invalid_assignment_or_unavailable_engine_fails_without_voice_substitution`
  proves Vox 404/503 responses fail the reply without silently replacing the
  assigned voice with a legacy pin and without delivery.
- **Persona and synthesis agree:** `test_persona_transform_and_synthesis_share_registered_voice`
  runs the real Hermes transform dispatch and provider dispatch so the persona
  lookup and synthesis both use the registered `peter` voice while a legacy
  `VOX_VOICE=carlin` pin is present.

## Honest limits / owner seams

These are not hidden by the tests:

1. **Parent-source auto-TTS has no delegated responder identity.** The real
   `synthesize_auto_tts()` receives the parent source and re-enters that
   source's profile scope. If a delegated child's final text is returned
   through the parent's source, Hermes currently has no responder field for
   Vox to honor. A child-profile `delegate_task` route is different: Hermes
   `child_profile_scope()` does bind the child's profile, and the provider then
   uses the child's rendered `tts.voice`. If Holocene needs parent-source
   auto-TTS to speak as the delegated responder, that is a Hermes source-owner
   seam plus assignment-owner input, not a Vox provider fix.
2. **Sentence-level streaming is per invocation.** The real
   `_SyncSentencePipeline._synthesize_to_tmp()` calls `text_to_speech_tool`
   separately for each sentence with `transform_text=False`. A config change
   between sentences is therefore picked up between sentences, and persona
   rewrite is bypassed by design. `test_sentence_fallback_reloads_voice_between_invocations_owner_seam`
   records the current behavior instead of counterfeiting a frozen reply-level
   snapshot. A reply-level streaming snapshot belongs to the Hermes streaming
   owner, separately authorized.
3. **Installed runtime is unchanged.** `/home/delorenj/.hermes/plugins/tts/vox`
   and profile plugin links are outside this local-only checkpoint. Live desks
   keep their current behavior until the migration gate below is authorized.
4. **No board state changed.** VOXXY-8 was already In Progress, triaged, and
   unheld; this checkpoint performs no Plane/board action.

## Separately authorized migration and live-verification gates

Do not perform these from this local-only task:

1. Independent adversarial review of this checkpoint and the Hermes source
   evidence above.
2. Assignment-owner migration: render the intended per-agent voice into each
   responding profile's `tts.voice`; update Holocene's consumer expectations
   (`services/inbox-watcher/test_voice_adapter_entrypoints.py` and roster docs)
   without making Holocene a roster/assignment writer.
3. Retire legacy `VOX_VOICE` process pins only after rendered voices are
   verified, because old installed providers still treat `VOX_VOICE` as an
   override.
4. Deliver the provider/persona source through the normal installed-plugin
   process, then apply the fleet-approved profile/gateway reload path. Do not
   use a raw gateway restart for one profile.
5. Live verification on two distinct agents: initial registered voices, an
   assignment change, an assignment clear, one invalid-assignment failure with
   no voice substitution, and HOLOC-54 consumer evidence.

## Isolation note

`plugins/tts/vox/tests/conftest.py` binds each test to a temporary Hermes home,
points managed/bundled plugin discovery at nonexistent temporary paths, and
removes `VOX_VOICE`, `VOX_URL`, `VOX_API_KEY`, and `VOX_API_KEY_REF` from the
test environment. This prevents installed profiles and local credentials from
becoming test inputs.

# Hermes reply-voice boundary

This document is the local VOXXY-8 evidence pack for the maintained `tts/vox`
provider. It records the real Hermes seams that were read, what is proved with
synthesis and delivery mocked, and what still belongs to separately authorized
Hermes/Holocene/live-runtime work.

Belsky level: **the intended fix covers every Hermes profile agent with a
registered reply voice, not just one Holocene desk or every TTS vendor.** The
candidate provider demotes a legacy pin and mirrors precedence in
`voice-persona`; it does **not** close the reviewed end-to-end behavior at the
Hermes owner boundary. See the [independent review checkpoint](reply-voice-review-checkpoint.md).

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

4. `voice-persona` chooses its Vox lookup voice from: Hermes-supplied voice,
   then `tts.vox.voice`, then legacy `VOX_VOICE`. This matches synthesis when
   those inputs remain unchanged, **not** when a fallback changes during a
   rewrite. Explicit profile `tts.persona.file` and `tts.persona.name` still
   win before any voice-derived lookup.
5. The provider does not cache an assignment. In an ordinary live-profile
   loader, the next invocation sees the newly rendered config. A managed
   worker instead reads its frozen session snapshot (`config.py:2111-2114`),
   so editing the profile does not change its voice. An explicit top-level
   voice already supplied to a chunked invocation remains stable for that
   invocation; without it, provider fallback can change **between chunks**.
6. Holocene remains a consumer of this contract. It must not acquire another
   roster or assignment writer. Parent-source auto-TTS currently lacks the
   delegated responder identity needed to choose a child's registered voice.

`VOX_VOICE` is deliberately demoted from an override to a last-resort legacy
default. That is a compatibility change for installs that relied on one shared
config plus per-process pins; migration is gated below.

## Real Hermes source anchors

Read-only source used for the contract (no Hermes or installed runtime files
were edited):

| Hermes source | Anchor used | SHA-256 at review time |
| --- | --- | --- |
| `hermes_cli/config.py` | `load_config()` at line 1874 normally caches by file signature and returns a deepcopy, **except** `_load_config_impl()` at lines 2111-2114 returns the frozen managed-worker snapshot first | `7bf5972ed652c9d5b100f90c00ade5f31a776eb0764c70cccdf806b3c52af9a4` |
| `tools/tts_tool_plugins.py` | `_plugin_voice_kwargs()` at lines 47-54 returns top-level `tts.voice`; registered plugin dispatch at lines 98-110 calls `plugin_provider.synthesize(..., **kwargs)` | `3f52c347913cfb7720ec78d5e594b45cda804b3aced189adce545d703cd9bce9` |
| `tools/tts_tool_transform.py` | `resolve_configured_voice()` at lines 33-47 uses top-level `tts.voice` first for registered plugins; `apply_tts_text_transform()` at lines 87-99 invokes the hook with that voice | `04426319723cd720621f33d6eb6195d1801f3c8b808a5c2496334522a9072b2a` |
| `tools/tts_tool.py` | `text_to_speech_tool()` at lines 465-501 applies the whole-text transform before chunking; tool registration at lines 697-703 | `80cf1871ebb177dd5ca58146a8ebafd01337aa362934ef1a9cd556e858c0f33f` |
| `gateway/platforms/base_auto_tts.py` | `_profile_scope()` at lines 19-24 re-enters the runner's source-profile scope; `synthesize_auto_tts()` at lines 37-45 runs TTS inside it | `ecae6d1d02fb7db93ed71ed182afe71b69493762668d73f6b69b94c9f2538ee0` |
| `tools/delegate_tool_routes.py` | `delegated_profile_scope()` at lines 122-157 binds a delegated child profile; `child_profile_scope()` at lines 159-163 scopes child work; `_profile_route()` at lines 200-209 loads the child profile config | `af624c6c38175223006f2112699727abdd456750ac1fe6a4923d3a099fbe09af` |
| `tools/tts_tool_speaker.py` | `_synthesize_to_tmp()` at lines 127-136 invokes `text_to_speech_tool(..., transform_text=False)` once per sentence | `820e4a5c47ca67ea4a6b7534a0b5903f4423c1d0f0f55c2b2f4a388de594f709` |
| `agent/safe_worker_policy.py` | `_bind_worker_config()` at lines 45-49 freezes ordinary managed-worker session config; no reset exists in that process | `f0759f0868f402d5aff6007303ad503e3d3d92999ed01693037bc8f07b4a2738` |
| `gateway/session_managed_worker.py` | `_worker_config()` at lines 98-113 supplies the worker's frozen config; only `command_allowlist` is refreshed from the live file | `1f55e685f224561f84020b99b8cadfdd743dd3deea3d2fcbe000e4ea8fadbaba` |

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
  --basetemp="$TMPDIR/voxxy-8-review-final"
```

Result for this **bounded candidate suite**: **87 passed, 1 skipped** (the
skip is the explicitly live Vox synthesis test). Four of the passes are
`test_known_gap_*` observations that assert **currently wrong** behavior;
they are not passing acceptance criteria. The pre-review candidate suite had
83 passed, 1 skipped. These are scoped regressions,
**not acceptance of VOXXY-8**. Independent reviewer `sa-0-9dab9349` returned
`REQUEST_CHANGES` on `f55d12f4` and reproduced open owner-boundary defects;
see [the durable review checkpoint](reply-voice-review-checkpoint.md). The tests
below map only to their stated scope:

- **Registered rendered assignment beats legacy process pin:**
  `test_reply_voice_precedence_and_safe_defaults` (provider precedence and
  malformed-value handling), `test_constructor_voice_is_a_default_not_an_override`,
  `test_vox_requested_voice_beats_legacy_pin_for_persona`, and
  `test_vox_persona_fallback_follows_service_voice_before_legacy_pin`.
- **Ordinary live-profile loader only: two profile voices, change and clearing
  on next invocation:** `test_two_rendered_profiles_change_and_clear_on_next_reply`
  observes `carlin` and `brule`, later `peter`, and clearing to `house-m1`, then
  legacy `VOX_VOICE` and `rick`. It does **not** exercise a managed worker,
  whose config is frozen at session creation.
- **Explicit top-level voice only: stable in-flight chunks:**
  `test_rendered_voice_is_stable_across_inflight_chunks` keeps both chunks on
  `carlin` when rendered config and `VOX_VOICE` change. Without `tts.voice`,
  service/env defaults may drift between chunks; this test does not prove a
  general reply-level snapshot.
- **Real source scope:** `test_auto_tts_reenters_source_scope_but_does_not_carry_responder_identity`
  exercises `synthesize_auto_tts()` with the runner's source-profile scope and
  proves separate parent/child source voices. It also records that a child
  result returned through the parent's source still speaks as the parent.
- **Delegated profile boundary:** `test_child_profile_scope_uses_child_voice_and_restores_parent`
  exercises `child_profile_scope()` with the real Hermes home override and
  proves the child voice inside the scope and parent voice after exit.
- **HTTP error responses only:** `test_invalid_assignment_or_unavailable_engine_fails_without_voice_substitution`
  observes 404/503 refusal without delivery or legacy-pin substitution. It
  does **not** prove safe handling of an HTTP 200 stock-engine fallback.
- **Stable-input persona and synthesis:** `test_persona_transform_and_synthesis_share_registered_voice`
  observes both selecting registered `peter` despite `VOX_VOICE=carlin` while
  inputs stay unchanged. With no top-level voice, a service-default edit during
  rewriting can make the persona use `carlin` and synthesis use `brule`.

## Honest limits / owner seams

These are not hidden by the tests:

1. **F1 / P1: parent-source auto-TTS has no delegated responder identity.**
   The real `synthesize_auto_tts()` receives the parent source and re-enters
   that source's profile scope. If a delegated child's final text is returned
   through the parent's source, Hermes has no responder field for Vox to honor;
   the parent voice is used. A child-profile `delegate_task` route is a
   separate boundary, and managed workers can refuse cross-profile routing
   outright. This is a confirmed blocker, not child reply-voice proof.
2. **F2 / P1: managed-worker config is frozen.** `_bind_worker_config()`
   snapshots the session at worker creation. `load_config()` returns that
   snapshot even after `config.yaml` changes or clears. A new authorized
   worker/session boundary or a Hermes-owned assignment propagation seam is
   needed; the provider cannot read around this policy.
3. **F3 / P2: missing top-level voice is not a reply-level snapshot.**
   Cleared assignments use `tts.vox.voice` or `VOX_VOICE`; edits between chunks
   can produce `[carlin, brule]` in one whole-file reply. If a service fallback
   changes during persona rewriting, the persona can use `carlin` and the
   synthesis `brule`. The 404/503 tests do not cover a successful HTTP 200
   stock-engine fallback, which may still deliver a different voice.
4. **Sentence-level streaming is per invocation.** The real
   `_SyncSentencePipeline._synthesize_to_tmp()` calls `text_to_speech_tool`
   separately for each sentence with `transform_text=False`. A config change
   between sentences can change voice, and persona rewrite is bypassed.
   `test_sentence_fallback_reloads_voice_between_invocations_owner_seam`
   **records a defect**, not an accepted reply-level stability property.
5. **Installed runtime is unchanged.** `/home/delorenj/.hermes/plugins/tts/vox`
   and profile plugin links are outside this local-only checkpoint. Live desks
   keep their current behavior until separately authorized migration.
6. **Review and board:** independent review `sa-0-9dab9349` returned
   `REQUEST_CHANGES` on `f55d12f4`. VOXXY-8 remains held/blocked In Progress,
   not Done. This local checkpoint makes no Plane/board change.

## Separately authorized migration and live-verification gates

Do not perform these from this local-only task. Independent review has already
returned `REQUEST_CHANGES`; **first** establish a Hermes source-owner/routing
binding (none is verified; cross-board creation was refused for lack of one).
With separate authorization, that owner must address F1/F2/F3 using real
entrypoints and mocked synthesis/delivery, then obtain independent re-review.
Only after those gates:

1. Assignment-owner migration: render the intended per-agent voice into each
   responding profile's `tts.voice`; update Holocene's consumer expectations
   (`services/inbox-watcher/test_voice_adapter_entrypoints.py` and roster docs)
   without making Holocene a roster/assignment writer.
2. Retire legacy `VOX_VOICE` process pins only after rendered voices are
   verified, because old installed providers still treat `VOX_VOICE` as an
   override.
3. Deliver the provider/persona source through the normal installed-plugin
   process, then apply the fleet-approved profile/gateway reload path. Do not
   use a raw gateway restart for one profile.
4. Live verification on two distinct agents: initial registered voices, an
   assignment change, an assignment clear, one invalid-assignment failure with
   no voice substitution, and HOLOC-54 consumer evidence.

## Isolation note

`plugins/tts/vox/tests/conftest.py` binds each test to a temporary Hermes home,
points managed/bundled plugin discovery at nonexistent temporary paths, and
removes `VOX_VOICE`, `VOX_URL`, `VOX_API_KEY`, and `VOX_API_KEY_REF` from the
test environment. This prevents installed profiles and local credentials from
becoming test inputs.

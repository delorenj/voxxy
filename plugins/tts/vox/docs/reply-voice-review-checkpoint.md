# VOXXY-8 independent review checkpoint — REQUEST_CHANGES

**Status:** held/blocked In Progress, **not Done**. Independent reviewer
`sa-0-9dab9349` reviewed provider candidate `f55d12f4cf1d46c00855939a10bbd8ea8c86c91f`
and returned `REQUEST_CHANGES`. Keep the candidate local; no push, merge, upload,
installed-plugin delivery, runtime/pin/assignment/service change, or board action
is authorized by this checkpoint. This record does **not** claim end-to-end
acceptance. The immediate generalization target is any Hermes profile agent
with a registered reply voice; the missing behavior is in Hermes's reply
identity/config snapshot boundary, not a Holocene-specific roster patch.

## Confirmed review findings

| Finding | Real entrypoint / reproduction | Observed wrong outcome | Owner boundary |
| --- | --- | --- | --- |
| **F1 P1 — delegated reply loses responder identity** | `gateway/platforms/base_auto_tts.py:synthesize_auto_tts`, invoked through actual `GatewayRunner._async_profile_scope_for_source` using a parent `SessionSource`/`RoutingIdentity` while the child profile is active | Child result is spoken as parent (`carlin`), not child (`brule`); passing `child_profile_scope` alone does not prove a delegated *final* reply. | Hermes gateway reply-source/responder propagation; provider receives only the parent's scoped `tts.voice`. |
| **F2 P1 — managed-worker config is frozen** | `agent/safe_worker_policy.py:45-49` `_bind_worker_config`; `hermes_cli/config.py:2111-2114` returns the snapshot before reading files; `gateway/session_managed_worker.py:98-113` refreshes only `command_allowlist`; `tools/delegate_tool_routes.py:188-197` refuses profile routes under that snapshot | Render `carlin`, then `brule`, then clear: successive real `text_to_speech_tool` invocations still load/send `carlin`, and a cross-profile route raises `DelegationRouteError`. A universal “next invocation reads new config” claim is false. | Hermes managed-worker session/config ownership and assignment propagation; not provider-side policy bypass. |
| **F3 P2 — cleared/fallback voice has no reply snapshot** | Real `text_to_speech_tool` chunks with no top-level `tts.voice`; mock changes `tts.vox.voice` or `VOX_VOICE` after the first POST. Real `voice-persona` transform edits service fallback during rewrite. | A single whole-file reply sends `[carlin, brule]`; a persona lookup uses `carlin` while synthesis sends `brule`. | Hermes TTS invocation-level voice snapshot shared with persona and provider. Do not reintroduce a process pin override. |

Related unsafe success path: mock Vox returns HTTP 200 with `engine=elevenlabs`;
the provider can deliver stock audio even though a registered clone was requested.
The existing 404/503 tests prove only those error responses. Sentence-level
streaming also invokes TTS independently per sentence with
`transform_text=False`, permitting voice changes between sentences and skipping
the persona hook. Neither observation is a passing stability/safe-fallback AC.

## Reproduction assets and commands

Parent-confirmed scratch assets (transient; not relied on for durable ownership):

- `$TMPDIR/voxxy-8-independent-review/test_adversarial_boundaries.py` — seven
  pytest observations, reported **7 passed**, including real gateway scope,
  fallback drift, persona mismatch, malformed assignment, malformed YAML
  last-good behavior, and HTTP 200 stock fallback.
- `$TMPDIR/voxxy-8-independent-review/managed_worker_probe.py` — fresh-process
  snapshot probe, reported **exit 0** with loaded/sent voices
  `carlin, carlin, carlin` after rendered `carlin, brule, null`; cross-profile
  route refused. It binds policy before runtime imports and cannot run safely
  inside a shared pytest process.

After review, these observations were preserved in owned source:
`plugins/tts/vox/tests/test_hermes_reply_voice_contract.py` contains four
`test_known_gap_*` observations (fallback chunks, legacy env chunks, persona
mismatch, HTTP 200 stock fallback). They assert the *currently wrong* outcome
and must never be counted as passing acceptance criteria.
`plugins/tts/vox/tests/managed_worker_observation.py` is the fresh-process
F2 probe. Existing `test_auto_tts_reenters_source_scope_but_does_not_carry_responder_identity`
and `test_sentence_fallback_reloads_voice_between_invocations_owner_seam`
also assert known limitations, not accepted behavior. The parent's scratch F1
probe additionally used actual `GatewayRunner._async_profile_scope_for_source`;
that stronger gateway-runner setup remains in scratch, not in the candidate
pytest suite.

From this worktree (repo `.venv` and Hermes source needed, no network synthesis):

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/delorenj/.hermes/hermes-agent \
  VOX_LIVE_TEST=0 uv run --no-sync python -m pytest -q \
  plugins/tts/vox/tests plugins/voice-persona/tests \
  --basetemp="$TMPDIR/voxxy-8-review-observations"
# 87 passed, 1 skipped (live synthesis disabled); includes FOUR known-gap observations.

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/delorenj/.hermes/hermes-agent \
  VOX_LIVE_TEST=0 .venv/bin/python \
  plugins/tts/vox/tests/managed_worker_observation.py \
  "$TMPDIR/voxxy-8-review-worker-observation"
# exit 0; rendered carlin/brule/null -> loaded and sent carlin/carlin/carlin;
# child_route_refusal=DelegationRouteError.
```

The review scratch run was re-attempted with:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/home/delorenj/.hermes/hermes-agent \
  VOX_LIVE_TEST=0 uv run --no-sync python -m pytest -q -s \
  "$TMPDIR/voxxy-8-independent-review/test_adversarial_boundaries.py" \
  --basetemp="$TMPDIR/voxxy-8-review-rerun"
```

It printed **six passing observation outputs** (chunk fallback, env fallback,
persona mismatch, malformed assignments, last-good YAML, stock fallback), then
hit a Hermes Python relaunch to a venv without `pytest` during the seventh
`GatewayRunner` probe. This retry exited **1**; do not report it as 7 passed.
The parent's earlier 7-passed confirmation remains a separate review result.
The durable local tests and fresh-process F2 probe above both completed.
No credentials, live HTTP, or playback are used in the preserved probes;
voice names and profile/config inputs are temporary fixtures.

## What is proved, and what is not

- **Provider candidate is preserved:** explicit registered `voice=` outranks
  `VOX_VOICE` and `tts.vox.voice`; persona mirrors this ordering when its
  inputs remain stable. These properties are covered by ordinary plugin and
  real-Hermes mocked dispatch tests. No application-code changes were made
  while recording this review.
- **Not proved:** a delegated child's final reply in a parent-source auto-TTS
  path, managed-worker assignment change/clear on next reply, or stable
  persona+audio and fallback chunks/streaming when the assignment is absent.
  HTTP 200 stock fallback can still deliver another voice. Green observation
  tests describe these defects; they do not resolve F1/F2/F3.
- **Read-only source evidence:**
  `/home/delorenj/.hermes/hermes-agent/{gateway/platforms/base_auto_tts.py,
  gateway/run.py,agent/safe_worker_policy.py,hermes_cli/config.py,
  gateway/session_managed_worker.py,tools/delegate_tool_routes.py,
  tools/tts_tool.py,tools/tts_tool_speaker.py}`. See
  [contract anchors](hermes-reply-voice-contract.md#real-hermes-source-anchors)
  for hashes and the narrower provider proof. Holocene consumer evidence is
  `services/inbox-watcher/test_voice_adapter_entrypoints.py`, read-only.

## Executable next action (not authorized in this local-only task)

The **Hermes source owner** must establish an owner/routing binding first (none
has been verified; cross-board creation was refused for lack of a binding or
registry). With explicit separate authorization, that owner should add
reply-level responder identity and an effective voice snapshot across gateway
source routing, managed-worker assignment updates/clears, persona transform,
chunked synthesis and sentence streaming; validate F1/F2/F3 as positive
behavior using real Hermes entrypoints with mocked synthesis/delivery. Decide
and prove a safe policy for HTTP 200 stock fallback separately. Assignment owner
remains the only writer of rendered `tts.voice`; Holocene remains a consumer.
Then obtain independent re-review, update HOLOC-54 with exact source evidence,
and only after separate approval coordinate installed-plugin migration, process
pin retirement, live two-agent verification, and fleet-approved reloads.
Until that is owned and proved, leave VOXXY-8 held/blocked In Progress.

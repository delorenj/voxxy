# voxxy — universal TTS service

A small FastAPI + FastMCP front-end that unifies multiple local TTS engines
(`voxcpm`, `vibevoice`) plus ElevenLabs as an automatic remote fallback, with
a postgres-backed voice profile store and a disk-backed OGG/Opus URL cache.
One logical service, every delivery surface:

- **OpenClaw / Hermes / Claude Code** via MCP (`vox:speak_url` → Telegram sendVoice, `vox:speak` for inline bytes)
- **Anything else** via HTTP `POST /synthesize` (WAV bytes) or `POST /synthesize-url` (OGG/Opus URL)

Engines live in their own containers so their dep trees (voxcpm vs
transformers+VibeVoice) don't collide and VRAM allocation is per-engine. Core
is CPU-only — no GPU libraries in the transport image.

See [`docs/specs/engine-decoupling.md`](./docs/specs/engine-decoupling.md) for
architectural depth.

## Architecture

```mermaid
flowchart LR
    Client -->|HTTP / MCP| Core[voxxy-core<br/>CPU]
    Core -->|POST /v1/synthesize| VoxCPM[voxxy-engine-voxcpm<br/>GPU]
    Core -->|POST /v1/synthesize| VibeVoice[voxxy-engine-vibevoice<br/>GPU]
    Core -.->|HTTPS fallback| ElevenLabs[(ElevenLabs API)]
    Core --> Postgres[(postgres<br/>voices)]
    Core --> Cache[(audio-cache<br/>OGG/Opus)]
```

ASCII fallback (same topology):

```
           HTTP/MCP
 Client ─────────────▶ voxxy-core (CPU)
                         │  ├─ POST /v1/synthesize ─▶ voxxy-engine-voxcpm (GPU)
                         │  ├─ POST /v1/synthesize ─▶ voxxy-engine-vibevoice (GPU)
                         │  └─ HTTPS ─ ─ ─ ─ ─ ─ ─ ▶ ElevenLabs API (remote fallback)
                         ├─▶ postgres (voices)
                         └─▶ audio-cache (OGG/Opus, TTL-swept)
```

The orchestrator tries engines in `VOX_ENGINES` order, first success wins.
ElevenLabs is always appended last when `ELEVENLABS_API_KEY` is set. Every
response carries an `engine` field (and `X-Vox-Engine` header on
`/synthesize-url`) so callers can see which engine served the request.

## Layout

```
.
├── app/                    voxxy-core (CPU-only transport + routing)
│   ├── main.py             FastAPI + MCP mount + lifespan
│   ├── engines.py          RemoteEngineClient + orchestrator + ElevenLabs
│   ├── engine_contract.py  pydantic models shared with engines
│   ├── audio.py            WAV → OGG/Opus transcode via ffmpeg
│   ├── cache.py            short-lived disk cache for /audio/<id>.ogg
│   └── voices.py           asyncpg repo + Voice dataclass
├── engines/
│   ├── voxcpm/             voxcpm engine container (GPU)
│   └── vibevoice/          vibevoice engine container (GPU)
├── voices/                 reference WAVs (bind-mounted; core ships them inline to engines)
├── audio-cache/            OGG blobs served at /audio/<id>.ogg (TTL'd, gitignored)
├── scripts/                shell CLIs (vox-speak, verify-engine-contract)
├── migrations/             numbered SQL migrations applied against host postgres
├── init.sql                fresh-install schema for host postgres db `vox`
├── Dockerfile              core image (python:3.12-slim, ffmpeg, no CUDA)
├── compose.yml             voxxy-core (Traefik-facing)
├── compose.engines.yml     overlay: voxxy-engine-voxcpm + voxxy-engine-vibevoice
├── mise.toml               mise task definitions (thin aliases over voxxy CLI)
├── .env.example
└── docs/specs/             architecture + protocol docs
```

## Prereqs

- Host postgres with db `vox`, user `$DEFAULT_USERNAME` (schema applied via `init.sql` + `mise run migrate`).
- Docker nvidia runtime for engine containers. `docker run --rm --gpus all nvidia/cuda:12.4.1-base nvidia-smi` should work.
- Traefik stack running on the `proxy` docker network (standard setup here).
- Model weights cached in `~/.cache/huggingface` — bind-mounted into both engine containers so rebuilds don't re-download.

## Quick start

`voxxy` is the primary operator surface. It wraps `docker compose` + `op run`
so DeLoSecrets secrets never land plaintext on disk, and it persists per-project
state (current engine order, last change) in `.voxxy.state.json`.

```bash
# Bootstrap once per workstation (prereq check, config, shell completions)
voxxy daemon install --completions

# Bring up the full stack (voxcpm primary, vibevoice secondary, elevenlabs fallback)
voxxy daemon start
voxxy health

# Speak something
voxxy speak "hello world"

# List available voices
voxxy voice list

# Clone a voice from an audio clip (interactive)
voxxy voice add /path/to/clip.wav
```

Mise task equivalents (`mise run up`, `mise run health`, `mise run smoke`, …)
remain supported as thin aliases that call `voxxy` internally. `scripts/vox-speak`
is preserved as a compat shim for existing ssh pipelines — it `exec`s into
`voxxy speak` with the same flag surface.

If `voxxy` isn't available (minimal machine, CI, debugging), raw compose still
works: populate `.env` from `.env.example` and run

```bash
docker compose -f compose.yml -f compose.engines.yml up -d --build
```

Healthcheck either way: `curl https://vox.delo.sh/healthz` or `voxxy health`.

## CLI reference

Full command tree (grouped by sub-app). See `voxxy --help` / `voxxy <group> --help`
for flags + descriptions.

```
voxxy daemon start [--core-only]     bring up stack (restores persisted engine order)
voxxy daemon stop                    stop all containers
voxxy daemon restart                 recreate voxxy-core after app/ edits
voxxy daemon reset                   destructive: stop + wipe audio-cache (voices preserved)
voxxy daemon status                  container + engine health table
voxxy daemon install [--completions] bootstrap: prereqs, config, shell completions

voxxy engine list                    ready state, VRAM, capabilities per engine
voxxy engine use <name>              make <name> primary; persists + recreates core
voxxy engine enable <name>           append to chain if absent
voxxy engine disable <name>          drop from chain
voxxy engine logs <name>             docker logs -f voxxy-engine-<name>

voxxy voice list                     all voices with tags, duration, ref paths
voxxy voice info <name>              full detail for one voice
voxxy voice add <path> [flags]       preprocess + prompt + upload (interactive)
voxxy voice delete <name> [--yes]    remove voice (prompts unless --yes)

voxxy speak [TEXT] [flags]           synthesize; reads stdin if TEXT omitted
                                     flags: --voice, --url, --via <host>, --raw,
                                            --play, --out <file>, --engine <name>,
                                            --sink <name>, --no-sink

voxxy listen [flags]                 become a sink: play what other hosts send here
                                     flags: --key, --url, --player, --print-only, --once
voxxy sink status [KEY]              how many machines are listening on a sink

voxxy join '<link>' [--replace]      this computer gets its own scoped client key (one-time link)
voxxy clients invite <name> -v <voice>... [--daily-chars N]   operator: make a join link
voxxy clients list | revoke <name>   operator: see or stop client keys

voxxy health                         /healthz formatted; exit code reflects status
voxxy logs <service>                 docker logs -f {core|voxcpm|vibevoice}
voxxy version                        CLI + server version
```

All list/info/status/health commands accept `--json` for machine consumption.

## Public API surface

All of these are served by `voxxy-core`. Agents/clients never talk to engines
directly.

| Endpoint | What it does |
|----------|--------------|
| `POST /synthesize` | Raw WAV bytes inline. Use when an agent needs to process bytes (splice, analyze, loop). Routes through the engine chain. |
| `POST /synthesize-url` | Runs the engine chain, transcodes WAV → OGG/Opus, returns `{audio_url, engine, duration_s, bytes}`. Telegram/Discord/HA-ready. |
| `POST /v1/audio/speech` | **OpenAI-compatible** speech: `{model, input, voice, response_format wav\|mp3\|opus\|flac\|aac\|pcm, speed}` in, raw audio out. See [OpenAI-compatible speech](#openai-compatible-speech). |
| `GET /v1/models` | OpenAI model list (`vox-local`, `vox`), for clients that probe it. |
| `GET /voices` | List voice profiles. |
| `POST /voices` | Upload a reference clip; auto-trimmed, stored under `VOX_VOICES_DIR`, `vibevoice_ref_path` auto-populated. |
| `GET /audio/<id>.ogg` | Fetch a cached synthesis blob. Hex-only ids (path-traversal guarded); TTL-swept. |
| `GET /healthz` | Per-engine availability + overall status (`overall=false` → 503). |
| `GET /sink/<key>` | `{key, listeners}` — how many machines are listening on this sink. |
| `POST /sink/<key>/play` | Push an already-synthesized `{audio_url}` to a sink's listeners. Returns `{delivered}`. |
| `POST /sink/<key>/say` | Synthesize *and* push, in one call. Same body as `/synthesize`. |
| `GET /sink/<key>/events` | SSE stream a listener subscribes to. Held open; heartbeats every 20s. |
| `GET /mcp/` | FastMCP streamable HTTP endpoint (trailing slash required). Tools: `vox:speak`, `vox:speak_url`, `vox:speak_sink`, `vox:list_voices`. |


## OpenAI-compatible speech

`POST https://vox.delo.sh/v1/audio/speech` speaks OpenAI's text-to-speech API, so any OpenAI-TTS client can use
vox as its voice by pointing its base URL at `https://vox.delo.sh/v1`: the earshot-relay (`EARSHOT_RELAY_TTS_URL`),
Open WebUI, Home Assistant's OpenAI TTS, the OpenAI SDKs.

```bash
curl -fsS https://vox.delo.sh/v1/audio/speech -H "Authorization: Bearer $VOX_API_KEY" \
  -H 'content-type: application/json' -o hello.opus \
  -d '{"model":"vox-local","input":"Hello from vox.","voice":"rick","response_format":"opus"}'
```

| Field | Notes |
|-------|-------|
| `input` | Required, up to 4096 characters (OpenAI's limit). |
| `voice` | A vox voice name (`GET /voices`), or `{"id": "<name>"}`. OpenAI's stock names (`alloy`, `nova`, ...) and unknown names use the default voice (`VOX_DEFAULT_VOICE`, `rick`); the response says so in `X-Vox-Voice-Fallback`. `X-Vox-Voice` is the voice used. |
| `response_format` | `wav`, `mp3` (default, as OpenAI), `opus` (Ogg/Opus), `flac`, `aac`, `pcm` (raw s16le, 24 kHz, mono). Content-Type matches. |
| `speed` | 0.25-4.0, applied with ffmpeg `atempo`. |
| `model` | `vox-local` refuses the ElevenLabs fallback (below). Any other value (`vox`, `tts-1`, ...) allows it. Other OpenAI fields (`instructions`, `stream_format`) are ignored. |

**Which engine served** is in `X-Vox-Engine`. vox falls back to ElevenLabs, a stranger's voice, when the GPU engines
are down. To refuse that, send `"model": "vox-local"` (or any `vox-local-*`) or the header `X-Vox-Require-Local: 1`
(for clients that cannot change the model): the request then fails with `503` and `X-Vox-Error: engines_unavailable`
instead of answering in another voice. Use it for anything that must sound like your voice.

Errors use OpenAI's envelope: `{"error": {"message", "type", "param", "code"}}`; a bad request is `400`.

**Voice catalog.** `GET /v1/audio/voices` lists the voices a client may pick, in the shape esperanto's
`openai-compatible` TTS provider reads: `{"voices": [{"id", "name", "gender", "language_code", "description",
"persona", "tags"}]}`. `id` is the vox voice name to send as `voice`; `gender` comes from the `male`/`female`
tags; voices the consent gate would refuse are left out. Open Notebook uses it to validate podcast speakers
and its podcast cast installer (`integrations/open-notebook/`) uses `persona` to cast speakers.
Auth is the same as every other data-plane route: when `VOX_API_KEY` is set, send it as `Authorization: Bearer <key>`
(what OpenAI clients do) or `X-API-Key`. The relay sends its `EARSHOT_RELAY_TTS_API_KEY` as that Bearer token.
Synthesis runs about 21 characters per second, so give a client's timeout room (`EARSHOT_RELAY_TTS_TIMEOUT_S`).

Earshot relay settings for vox: `EARSHOT_RELAY_TTS_URL=https://vox.delo.sh/v1`, `EARSHOT_RELAY_TTS_MODEL=vox-local`,
`EARSHOT_RELAY_TTS_VOICE=<a vox voice>`, `EARSHOT_RELAY_TTS_API_KEY` (only if `VOX_API_KEY` is set),
`EARSHOT_RELAY_TTS_FORMAT=mp3` (or `wav`).

### Securing `vox.delo.sh` with `VOX_API_KEY`

Set `VOX_API_KEY` on `voxxy-core` to require auth for the useful data plane:

- `POST /synthesize`
- `POST /synthesize-url`
- `POST /v1/audio/speech`, `GET /v1/models`
- `/voices*`
- `/mcp*`

These stay public on purpose:

- `GET /healthz` — docker/Traefik monitoring
- `GET /audio/<id>.ogg` — anonymous fetch for `speak_url` consumers
- `GET /install.sh`
- `GET /bin/vox-speak`

Clients can send either header shape; Voxxy accepts both:

```bash
-H "X-API-Key: $VOX_API_KEY"
# or send the same value as a Bearer token
```

### Client keys: a scoped key per person, by one-time link

The root `VOX_API_KEY` can do everything, so it never leaves DeLoNET. Someone outside it gets a **client key**
instead: it can speak only the voices it was invited with, within a daily character budget, on the local engines
only (never ElevenLabs), and it can list just those voices. It cannot add, change or delete voices, use MCP, sinks or
any operator route. Every other request with it is a `403 client_key_scope`.

```bash
# operator (VOX_OPERATOR_KEY or VOX_OPERATOR_KEY_REF): one link, works once, 7 days
voxxy clients invite pete -v house-f1 -v house-m1 --daily-chars 20000
# → https://vox.delo.sh/join#<code>

# on their computer
voxxy join 'https://vox.delo.sh/join#<code>'
voxxy speak "hello"
```

`voxxy join` spends the code (`POST /clients/join`, the only response that ever carries the key), keeps the key in the
login Keychain on a Mac (`keychain:io.automaticai.voxxy/<host>`) or a 0600 file elsewhere (`file:~/.config/voxxy/key-<host>`),
and writes only that reference to `config.toml`. The server stores the key's sha256, never the key. Re-inviting changes a
client's voices and budget and voids an unused link; `voxxy clients revoke <name>` stops the key at once. Tables:
`migrations/005_clients.sql`.

### HTTP examples

```bash
# Optional for secured deployments:
export VOX_API_KEY="replace-me"

# Synthesize for delivery — returns JSON with an OGG/Opus URL
curl -X POST https://vox.delo.sh/synthesize-url \
  -H "X-API-Key: $VOX_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"text":"System online","voice":"rick"}'
# → {"audio_url":"https://vox.delo.sh/audio/<uuid>.ogg",
#    "engine":"voxcpm","duration_s":1.9,"bytes":7640,"format":"ogg_opus"}

# Raw WAV bytes
curl -X POST https://vox.delo.sh/synthesize \
  -H "X-API-Key: $VOX_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"text":"Hello world","voice":"rick"}' \
  -o /tmp/out.wav

# Upload a new voice (auto-trimmed; both voxcpm + vibevoice ref paths populate)
curl -X POST https://vox.delo.sh/voices \
  -H "X-API-Key: $VOX_API_KEY" \
  -F name=alice -F display_name="Alice" \
  -F tags="female,english" \
  -F audio=@/path/to/alice.ogg

# Health — reports each engine and the overall roll-up
curl https://vox.delo.sh/healthz
# → {"status":"ok","overall":true,
#    "engines":[{"name":"voxcpm","ready":true,"vram_used_gb":4.8,...},
#               {"name":"vibevoice","ready":true,"vram_used_gb":7.4,...},
#               {"name":"elevenlabs","available":true}]}
```

### Per-request reference audio, fail-closed routing, voice source

`POST /synthesize` (and `/synthesize-url`, `/sink/<key>/say`) take extra optional
fields. None of them changes a request that does not send them.

| Field | Meaning |
|---|---|
| `reference_audio_b64` | The speaker's own voice: base64 of a **mono integer-PCM WAV**, at most **2 MiB** decoded, **0.5-15 s**, 8-48 kHz. Overrides `voice` (the named voice is not even looked up). Held in memory only: never stored, never logged. |
| `reference_sample_rate` | Optional. Must equal the WAV header's rate when sent. |
| `prompt_text` | Exact transcript of the clip (at most 2000 chars). Switches VoxCPM to continuation cloning, the quality lever. Only with a clip. |
| `require_reference` | `true` = never fall back to a stock voice: if no engine can clone the clip the request fails (503). Needs a clip. |
| `engines` | Allowlist of engine names, e.g. `["voxcpm"]`. Nothing else is tried; if none can serve, 503. |
| `language` | Language of `text` (`es`, `en-US`, ...). Engines that cannot speak it are skipped. VibeVoice is English/Chinese only; VoxCPM2 speaks 30 languages incl. Spanish. |
| `seed` | Sampler seed (0 to 2^31-1). Same seed and inputs give the same audio on the same engine build. |

```bash
B64=$(base64 -w0 clip.wav)   # mono PCM WAV, <= 15 s
curl -sS -D- -X POST https://vox.delo.sh/synthesize \
  -H 'content-type: application/json' \
  -d "{\"text\":\"Hola, buenos dias.\",\"language\":\"es\",
       \"reference_audio_b64\":\"$B64\",\"prompt_text\":\"what the clip says\",
       \"require_reference\":true,\"engines\":[\"voxcpm\"]}" -o out.wav
# HTTP/2 200
# x-vox-engine: voxcpm
# x-vox-voice-source: reference
```

**`X-Vox-Voice-Source`** is on every successful synthesis (`/synthesize`,
`/synthesize-url`; `voice_source` in the JSON bodies and the MCP `speak` result):

- `reference`: the per-request clip was cloned.
- `registered`: a registered voice's reference was cloned (a `/voices` entry).
- `stock`: no clone. An engine's default voice, or ElevenLabs (which never clones).

A reference request without `require_reference` may degrade to a stock engine
(ElevenLabs); the clip and transcript are not sent to it, and the header says `stock`.
VibeVoice never receives a per-request clip and is skipped for Spanish.

**Errors** (a body of `{"detail": ...}`; request text and audio are never echoed):

| Status | `X-Vox-Error` | When |
|---|---|---|
| 422 | (none) | Malformed or contradictory body (`require_reference` without a clip, ...) |
| 422 | `invalid_reference` | The clip is unusable (not base64, not WAV, not mono PCM, too long, too big, rate mismatch). Raised before any engine is called, so `require_reference` with a bad clip is an error, never a fallback. |
| 400 | | An engine rejected the input; no fallback was tried |
| 404 | | Unknown `voice` |
| 503 | `no_eligible_engine` | No configured engine satisfies `engines` / `language` / `require_reference` |
| 503 | `engines_unavailable` | A restricted request (`require_reference` or `engines`) found every eligible engine down or failing |
| 500 | | An unrestricted request where every engine failed (legacy) |

Limits are `VOX_REQUEST_REF_MAX_BYTES` / `_MAX_SECONDS` / `_MIN_SECONDS`; which
engines may clone a per-request clip is `VOX_REFERENCE_ENGINES` (default `voxcpm`);
per-engine languages are `VOX_ENGINE_LANGUAGES` (e.g. `vibevoice=en,zh;voxcpm=*`).

**House voices** (`house-f1`, `house-f2`, `house-m1`, `house-m2`) are synthetic,
non-real-person voices tagged `house` and `clinical_ok`; see
[`house-voices/README.md`](house-voices/README.md) for how they were made and how
to regenerate them identically.

### CLI (`voxxy speak`)

A one-shot synthesis verb for interactive use and SSH playback. Reads text
from args or stdin, plays through the local audio sink by default, or emits
raw WAV on stdout so it can be piped across an SSH link. `scripts/vox-speak`
remains as a compat shim that `exec`s into `voxxy speak`, so existing ssh
pipelines keep working unchanged.

```bash
# Install on any workstation — the CLI ships as a uv tool:
uv tool install /home/delorenj/code/voxxy/cli
# Or after cloning: `voxxy daemon install --completions` to bootstrap.

# Local playback (default voice: rick)
voxxy speak "systems nominal"
voxxy speak --voice morgan "it's morgan"
echo "from stdin" | voxxy speak

# Save to a file (WAV via --raw, OGG/Opus via --out)
voxxy speak --raw "archive me" > out.wav
voxxy speak --out /tmp/archive.ogg "archive me"

# Remote synth, local speakers — explicit SSH pipeline
ssh big-chungus voxxy speak --raw "deploy finished" | paplay

# Same thing, built into the tool
voxxy speak --via big-chungus "deploy finished"
VOX_REMOTE_HOST=big-chungus voxxy speak "deploy finished"

# The vox-speak shim is preserved verbatim for legacy callers:
vox-speak --raw "legacy pipeline still works" | paplay

# Already SSH'd into the host? Don't forward a sound server — use a sink.
# See "Sinks" below. (Forwarded PulseAudio on port 4713 is still auto-detected
# if you have it, and the tool prints setup hints rather than a raw paplay error.)
```

In via-mode the text payload travels over SSH's stdin (not the command line),
so arbitrary strings survive without shell-quoting gymnastics. The voice and
any explicit `--url` flag are shell-escaped and forwarded; `VOX_URL`/`VOX_VOICE`
env vars on the *local* box do not leak to the remote.

Env overrides: `VOX_VOICE` (default voice), `VOX_URL` (service base URL,
defaults to `https://vox.delo.sh`), `VOX_API_KEY` (optional auth for secured
deployments), `VOX_PLAYER` (default `paplay`),
`VOX_SINK` (sink to route playback to — the one to set in a remote shell's
`~/.zshenv`),
`VOX_REMOTE_HOST` (SSH host for via-mode), `VOX_REMOTE_BIN` (remote binary,
defaults to `voxxy` — the remote's non-interactive `PATH` must include it;
put `path=(~/.local/bin $path)` in `~/.zshenv` on the remote, not `~/.zshrc`,
or set `VOX_REMOTE_BIN` to an absolute path), `VOXXY_HOME` (project-root
override for project discovery when operating outside the repo).

### Sinks — hear it where you are, not where the process is

A process on the stack host has no speakers anyone is sitting in front of. An
ssh session, a zellij pane, a Hermes systemd unit, a cron job — `paplay` there
plays into an empty room. A **sink** is a named destination *you* own, so audio
egress follows the human instead of the process.

```bash
# On the machine you're actually at (laptop, desktop):
voxxy listen --key delo-macbook

# Anywhere else — ssh session, zellij pane, agent, cron job:
export VOX_SINK=delo-macbook        # put this in ~/.zshenv on the remote
voxxy speak "deploy finished"       # → comes out of your laptop

# One-off without touching the environment:
voxxy speak --sink delo-macbook "deploy finished"
voxxy speak --no-sink "..."         # force this machine's speakers

# Any HTTP caller can reach your ears — no CLI needed:
curl -X POST https://vox.delo.sh/sink/delo-macbook/say \
  -H 'content-type: application/json' \
  -d '{"text":"the build is green"}'

voxxy sink status delo-macbook      # {"key":"delo-macbook","listeners":1}
```

**Why a server relay rather than an ssh reverse tunnel.** A tunnel (`ssh -R
4713:...` with PulseAudio, or any port-forwarded local sink) dies with the ssh
connection — but a zellij session *outlives* it, so the moment you reconnect,
that pane's `PULSE_SERVER` points at a port that no longer goes anywhere. A sink
key is a **stable identity**: set it once, and it stays correct across
reconnects, reboots, and network changes. It also works from hosts that have no
ssh path back to you at all, which is what makes it usable from an agent.

**How it flows.** `voxxy listen` holds an SSE connection to
`GET /sink/<key>/events`. A caller publishes an `audio_url`, and the listener
fetches the OGG/Opus itself over the same public `/audio/<id>.ogg` route
Telegram uses. Only a small JSON envelope crosses the relay.

**Behavior worth knowing:**

- `speak` probes listener count *before* synthesizing, so a sink with nobody on
  it costs one cheap request and then falls back to local playback. The text is
  synthesized exactly once either way.
- `--raw` and `--out` produce bytes for the caller, so they ignore sinks entirely.
- Multiple listeners on one key all receive every utterance (laptop *and* desktop).
- The listener reconnects with backoff through drops, sleeps, and redeploys. It
  only gives up on a wrong API key or a malformed sink name.
- Sink state is in-memory and not persisted. If nobody is listening, a message is
  *worthless*, not pending — nothing is queued for later.
- **ffmpeg is required on the listening machine.** The relay ships OGG/Opus and
  CoreAudio can't decode it, so `voxxy listen` transcodes to WAV before handing
  it to `afplay`/`paplay` (macOS: `brew install ffmpeg`).

> **Set `VOX_API_KEY` if you expose this publicly.** Without it, anyone who
> guesses your sink name can make your laptop talk. Long random sink keys help,
> but the API key is the actual control. See
> [Securing `vox.delo.sh`](#securing-voxdelosh-with-vox_api_key).

**Run it at login** so the machine is always a sink:

```bash
# macOS
cp scripts/com.delo.voxxy-listen.plist ~/Library/LaunchAgents/   # edit VOX_SINK first
launchctl load -w ~/Library/LaunchAgents/com.delo.voxxy-listen.plist

# Linux (user unit — a system unit can't reach your audio session)
cp scripts/voxxy-listen.service ~/.config/systemd/user/          # edit VOX_SINK first
systemctl --user daemon-reload && systemctl --user enable --now voxxy-listen
```

### Automation wrapper (`voxxy-http-tts`)

The rich Python Hermes plugin is the nicest Voxxy integration, but sometimes you
just want a dead-simple command that reads text and writes a file. `voxxy-http-tts`
ships alongside `voxxy` for that job.

Install it with the same tool install:

```bash
uv tool install /home/delorenj/code/voxxy/cli
```

Examples:

```bash
# WAV direct from /synthesize
VOX_URL=https://vox.delo.sh VOX_API_KEY=${VOX_API_KEY:-replace-me} \
  voxxy-http-tts --text "systems nominal" --out /tmp/vox.wav --json

# Telegram/browser-ready OGG via /synthesize-url
VOX_URL=https://vox.delo.sh VOX_API_KEY=${VOX_API_KEY:-replace-me} \
  voxxy-http-tts --text-file ./prompt.txt --voice rick --out /tmp/vox.ogg --format ogg --json

# MP3 transcode for generic automation surfaces
printf '%s' "deploy finished" | VOX_URL=https://vox.delo.sh VOX_API_KEY=${VOX_API_KEY:-replace-me} \
  voxxy-http-tts --out /tmp/deploy.mp3 --format mp3 --json
```

Where it helps:

- Hermes `tts.providers.<name>` command-provider mode
- n8n Execute Command nodes
- Claude / Claude Code / shell workflows that want a local audio artifact

See `plugins/tts/voxxy/templates/config.command-provider.example.yaml` for the
Hermes command-provider template that uses this wrapper.

### Telegram voice note (via Bot API)

```bash
# 1. Synthesize to a fetchable URL
url=$(curl -fsS -X POST https://vox.delo.sh/synthesize-url \
       -H "X-API-Key: $VOX_API_KEY" \
       -H 'content-type: application/json' \
       -d '{"text":"Deployment finished","voice":"rick"}' \
      | jq -r .audio_url)

# 2. Hand the URL to Telegram; their servers fetch it
curl -X POST "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendVoice" \
     -d "chat_id=${TG_CHAT_ID}" -d "voice=${url}"
```

Within OpenClaw agents, use the MCP tool:

```
1. vox:speak_url(text="...", voice?="rick")  →  {audio_url, engine, ...}
2. openclaw message send --channel telegram --target <chat_id>
                         --media <audio_url> --as-voice
```

### MCP (Hermes / OpenClaw / Claude Code)

```bash
# Register the server once. IMPORTANT: trailing slash on the URL.
# Without it, FastAPI 307-redirects to /mcp/ and HTTPX drops the POST body.
hermes mcp add vox --url https://vox.delo.sh/mcp/

hermes mcp list
hermes tools list | grep vox
# Tools: vox:speak, vox:speak_url, vox:list_voices
```

If `/mcp/` is protected, configure your MCP client to send the same API key on
requests (for example via a fixed header auth setting). The exact flag shape can
vary by client/version, so check `hermes mcp add --help` or the client's auth
settings rather than assuming an exported `VOX_API_KEY` is consumed automatically.

## Engine swap

Engine selection is fully env-driven — no code changes required. The CLI is
the preferred way to reorder:

```bash
voxxy engine use vibevoice    # make vibevoice primary; persists + recreates core
voxxy engine disable voxcpm   # drop voxcpm (save ~5 GB VRAM)
voxxy engine enable voxcpm    # bring it back
voxxy engine list             # see the current chain + readiness
```

State is persisted at `.voxxy.state.json` (gitignored) so `voxxy daemon start`
restores the last-chosen order on boot.

Under the hood, the CLI is setting `VOX_ENGINES` on `voxxy-core` — an ordered,
comma-separated list of `name=url` pairs. You can still set it directly in
`compose.yml` or the shell if you prefer:

```bash
# Default: voxcpm primary, vibevoice secondary, ElevenLabs terminal fallback
VOX_ENGINES=voxcpm=http://voxxy-engine-voxcpm:8000,vibevoice=http://voxxy-engine-vibevoice:8000

# Make vibevoice primary
VOX_ENGINES=vibevoice=http://voxxy-engine-vibevoice:8000,voxcpm=http://voxxy-engine-voxcpm:8000

# ElevenLabs-only (remote fallback, no GPU required)
VOX_ENGINES=
```

After editing the env directly, `voxxy daemon restart` picks up the new
ordering. ElevenLabs is always appended last when `ELEVENLABS_API_KEY` is set
and disappears silently otherwise. Dropping a local engine from `VOX_ENGINES`
is the same as not running its sidecar — no route, no check.

To add a third engine: implement the two handlers in §"Development" below,
drop the image into `compose.engines.yml`, and append it to `VOX_ENGINES`.
No core changes.

## Environment knobs

### Core (`voxxy-core`)

| Var | Default | Notes |
|-----|---------|-------|
| `VOX_DATABASE_URL`            | required | postgres DSN |
| `VOX_ENGINES`                 | `voxcpm=...,vibevoice=...` | ordered list of `name=url` pairs |
| `VOX_VOICES_DIR`              | `/data/voices` | reference WAVs (read and shipped inline) |
| `VOX_AUDIO_CACHE_DIR`         | `/data/audio-cache` | OGG blob cache |
| `VOX_AUDIO_TTL_SECONDS`       | `3600` | audio cache lifetime |
| `VOX_AUDIO_SWEEP_INTERVAL`    | `300` | cache sweep frequency |
| `VOX_PUBLIC_BASE_URL`         | unset | if set, `speak_url` returns URLs rooted here |
| `VOX_API_KEY`                 | unset | when set, protects synth/voices/MCP while leaving health/install/audio fetch public |
| `ELEVENLABS_API_KEY`          | unset | enables ElevenLabs terminal fallback |
| `ELEVENLABS_DEFAULT_VOICE`    | Adam | used when a voice has no per-voice mapping |
| `ELEVENLABS_MODEL_ID`         | `eleven_turbo_v2_5` | ElevenLabs model tier |
| `ELEVENLABS_OUTPUT_FORMAT`    | `pcm_24000` | any `mp3_*` value skips the WAV wrap |

### CLI (`voxxy`)

| Var | Default | Notes |
|-----|---------|-------|
| `VOX_VOICE`        | `rick` | default voice for `voxxy speak` |
| `VOX_URL`          | `https://vox.delo.sh` | service base URL the CLI talks to |
| `VOX_API_KEY`      | unset | optional auth shared by `voxxy`, `vox-speak`, and `voxxy-http-tts` |
| `VOX_REMOTE_HOST`  | unset | SSH host for `voxxy speak --via` |
| `VOX_REMOTE_BIN`   | `voxxy` | remote binary name/path in via-mode |
| `VOX_PLAYER`       | `paplay` | local audio player for `voxxy speak --play` |
| `VOXXY_HOME`       | unset | project-root override; falls back to `~/.config/voxxy/config.toml` then walk-up |

### Per-engine (see each `engines/<name>/README.md`)

| Engine | Key knobs |
|--------|-----------|
| `voxcpm` | `VOX_REF_AUDIO_MAX_SECONDS` (30), `VOX_OPTIMIZE`, `VOX_MAX_LEN`, `PYTORCH_CUDA_ALLOC_CONF` |
| `vibevoice` | `VOX_REF_AUDIO_MAX_SECONDS` (10), `VOX_VIBEVOICE_ATTN` (`sdpa`), `PYTORCH_CUDA_ALLOC_CONF` |

## Development

### Local Python iteration (core only)

```bash
uv sync                               # resolves deps from uv.lock
uv run uvicorn app.main:app --reload  # core runs fine without any GPU
# Point it at a local fake engine for loopback testing:
VOX_ENGINES=fake=http://localhost:18001 uv run uvicorn app.main:app --reload
```

Core is CPU-only and has no `torch` dependency. Engines are separate Python
projects under `engines/<name>/` with their own `pyproject.toml` and `uv.lock`
— iterate on them independently the same way.

### Rebuild individual services

Image rebuilds stay on `mise` (thin alias over `docker compose build`) rather
than `voxxy`, since `voxxy daemon start` re-uses existing images:

```bash
mise run build:core      # fast; just python-slim + ffmpeg + app/
mise run build:voxcpm    # CUDA base + voxcpm wheels
mise run build:vibevoice # CUDA base + transformers + VibeVoice
```

The HF cache is bind-mounted from the host at `~/.cache/huggingface` so model
weights survive rebuilds. Don't convert this to a named volume.

### Adding a new engine

1. Create `engines/<name>/` with a `pyproject.toml`, `Dockerfile`, and an
   `engine/main.py` implementing:
   - `POST /v1/synthesize` — see `app/engine_contract.py` for the pydantic models.
   - `GET /healthz` — return `EngineHealth` (ready, model_loaded, VRAM, capabilities).
2. Add a service block to `compose.engines.yml` (copy an existing one, swap the
   build path and container name).
3. Append it to `VOX_ENGINES` on the core service env. That's it — no core
   code changes required.

### Known trade-offs

- **HTTP is sync.** A generation blocks the worker for a few seconds. For
  fan-out, wrap in Bloodbank so requests buffer and workers scale.
- **Reference audio travels inline (base64).** Engines are stateless — they
  never share a volume with core. Cost: ~100 KB overhead per request for a
  3 s reference clip. Acceptable against 2 s inference.
- **Embedded watermark in VibeVoice output.** Every sample produced by
  `voxxy-engine-vibevoice` carries both an audible and an imperceptible
  watermark baked into the model — this is a responsible-AI measure from the
  upstream authors and cannot be disabled. See
  [`engines/vibevoice/README.md`](./engines/vibevoice/README.md) and the
  [VibeVoice paper (arxiv:2508.19205)](https://arxiv.org/abs/2508.19205).

## When things go wrong

### Any engine

- **MCP tool invisible to Hermes/OpenClaw** → verify trailing slash on the registered URL (`/mcp/` not `/mcp`); FastAPI 307-redirects and HTTPX drops the POST body. Then `hermes mcp test vox`.
- **Telegram `sendVoice` fails with the returned URL** → always pass the `speak_url` result (OGG/Opus), never the `speak` / `/synthesize` result (WAV). Telegram voice notes require OGG.
- **`/audio/<id>.ogg` returns 404 shortly after synthesis** → cache TTL expired (`VOX_AUDIO_TTL_SECONDS`), or the id had non-hex chars (path-traversal guard). `docker exec vox ls -la /data/audio-cache/`.
- **All engines show unavailable in `/healthz`** → compose network issue or engines weren't started. `voxxy daemon status` (or `docker ps | grep voxxy`) should show core + any engines in `VOX_ENGINES`.

### voxcpm-specific

- **`libcudnn` missing / model fails to load** → nvidia runtime isn't the default; `docker info | grep -i runtime` must show `nvidia` before `compose up`.
- **OOM during synthesis** → almost always oversized reference audio. Check `docker logs voxxy-engine-voxcpm` for `[MEM ...]` / `synthesis peak VRAM` lines. `VOX_REF_AUDIO_MAX_SECONDS` is the knob (default 30s).
- **VRAM contention with ollama on the same 3090** → set `OLLAMA_KEEP_ALIVE=0` on the ollama side; voxcpm holds ~5 GB permanently.

### vibevoice-specific

- **Container fails to load with `flash_attn` ImportError** → `VOX_VIBEVOICE_ATTN=sdpa` is the default in `compose.engines.yml`. Flash-attn requires a CUDA-toolkit build step that isn't in the image. Rebuild with flash-attn pinned if you want it; otherwise stay on `sdpa`.
- **"Text must start with a speaker label" or similar processor error** → shouldn't happen: the engine wrapper auto-promotes plain text to `Speaker 1: <text>` before calling the processor. If you see this, check `docker logs voxxy-engine-vibevoice` for the exact request shape that bypassed the wrapper.
- **Quality drop on long reference clips** → VibeVoice is trained on short references; quality degrades past ~10 s. `VOX_REF_AUDIO_MAX_SECONDS=10` on the engine auto-trims. Raise only if you know what you're doing.
- **Output has a faint high-frequency tone you can't remove** → the embedded watermark, working as designed. Not removable.

### ElevenLabs fallback

- **Fallback engine never engages** → `ELEVENLABS_API_KEY` unset in the core container env. `GET /healthz` reports per-engine availability; use it to confirm before debugging further.
- **Fallback engages but wrong voice** → `voices.elevenlabs_voice_id` is NULL for the requested voice. Defaults to `ELEVENLABS_DEFAULT_VOICE`. Set per-voice mappings via direct SQL or an upcoming admin endpoint.

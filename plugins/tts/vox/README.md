# Vox Hermes TTS provider

A formal Hermes directory plugin for the self-hosted **Vox** HTTP service. It
registers the provider name **`vox`**, matching the fleet's existing
`tts.provider: vox` configuration, so Hermes resolves it through the TTS
registry rather than falling through to Edge.

## Behavior

- reads `tts.vox.base_url` (default `https://vox.delo.sh`)
- resolves the voice as the nonblank voice Hermes passes (scoped `tts.voice`) →
  constructor default (if supplied) → `tts.vox.voice` → legacy `VOX_VOICE` → `rick`
- lists Vox voices from `GET /voices`
- checks usable engine health via `GET /healthz`, without raising on failure
- calls `POST /synthesize-url` for `ogg`/`opus`, downloads the returned
  OGG/Opus URL to a **local** `.ogg` file, and advertises
  `voice_compatible=True`
- calls `POST /synthesize` for WAV and uses `ffmpeg` only for explicit MP3 or
  FLAC requests; errors are surfaced as clean provider exceptions

`/synthesize-url` is intentionally used for voice delivery because Vox owns
its Telegram-compatible codec settings (48 kHz mono Opus in OGG). Hermes then
keeps the local OGG artifact as a native voice bubble.

## Install

```bash
mkdir -p ~/.hermes/plugins/tts
ln -s /absolute/path/to/voxxy/plugins/tts/vox ~/.hermes/plugins/tts/vox
hermes plugins enable tts/vox
```

Use this configuration (also in `templates/config.example.yaml`):

```yaml
plugins:
  enabled: [tts/vox]
tts:
  provider: vox
  voice: rick
  output_format: ogg
  vox:
    base_url: https://vox.delo.sh
    voice: rick
    max_text_length: 500
    timeout: 120
```

**Long replies need `max_text_length`.** A plugin provider has no built-in cap,
so Hermes falls back to 4,000 characters per request. VoxCPM reads about 20
characters a second, so any reply over ~1,250 characters used to outlive the
request timeout, and no voice note was sent at all. With `max_text_length: 500`, Hermes
splits the reply on sentences, synthesizes each chunk (~25 s), and joins the
audio. `timeout` is the seconds one request may take (default 120); the plugin
reads it per request.

For a protected deployment, put the secret in `VOX_API_KEY` (or
`tts.vox.api_key`), or a DeLoSecrets reference in `VOX_API_KEY_REF` (or
`tts.vox.api_key_ref`); it is sent as Bearer and `X-API-Key` authentication. A
failed reference read is retried on the next request, never cached.

## Registered reply voices and legacy `VOX_VOICE`

The assignment owner renders the selected voice into the responding Hermes
profile's **`tts.voice`**. Hermes passes that scoped value as `synthesize(voice=...)`;
Vox honors it over every default, including a stale process-wide `VOX_VOICE`.
`tts.vox.voice` is a provider fallback, not a second assignment store. Blank or
non-string voice values are treated as absent.

A changed or cleared rendered `tts.voice` can be read on the next TTS
invocation **only when Hermes loads live profile config**. Hermes managed workers
bind a frozen session config: later edits do not take effect until an authorized
new session/worker boundary. Clearing selects the next available default
(`tts.vox.voice`, then `VOX_VOICE`, then `rick`); it does not mean "mute".

An explicit voice supplied for one in-flight whole-file invocation stays selected
for its chunks. With no top-level voice, fallback is re-resolved per chunk: a
change to `tts.vox.voice` or `VOX_VOICE` can switch voices within one reply. The
persona transform can also select one fallback voice and synthesis another if
that default changes during rewriting. Sentence streaming starts a separate
TTS invocation for each sentence and has no reply-level voice snapshot. A
child's result delivered through a parent-source auto-TTS path uses the parent
profile because that path carries no delegated responder identity. These are
**open Hermes owner seams**, not accepted end-to-end reply-voice behavior.

**Compatibility change:** an old `VOX_VOICE` pin no longer overrides either
`tts.voice` or `tts.vox.voice`. It works only when both are absent. Existing
shared-config installations must migrate their intended per-agent choices via
the canonical assignment owner before removing legacy pins. This source change
does not edit any assignment, profile, systemd unit or installed plugin.

See [the Hermes reply-voice boundary](docs/hermes-reply-voice-contract.md) for
actual source anchors, mocked entrypoint proof, delegated-responder limitations,
and the separately authorized migration/live-verification gates. Holocene is a
consumer, not another roster or assignment writer.

## Canonical-name migration

The initial untracked skeleton used `plugins/tts/voxxy`, provider `voxxy`, and
`VOX_URL`. It was never a shipped provider and does **not** match the existing
fleet configuration. This implementation deliberately makes both the plugin
key and provider id canonical **`vox`**:

- install path/key: `plugins/tts/vox` / `tts/vox`
- configured provider: `tts.provider: vox`
- service config: `tts.vox.*`

The implementation temporarily reads `tts.voxxy.*` only as a runtime bridge
for a local user who copied the early skeleton. It does not register `voxxy`;
change that configuration to `vox` and enable `tts/vox`. This avoids a second
registry name that could silently fall through to Edge.

Hermes supports a two-segment category layout for user plugins. Install this
plugin at `~/.hermes/plugins/tts/vox`, which registers the `tts/vox` key.

Do not define `tts.providers.vox` as a command provider: Hermes intentionally
makes a same-name command provider override the plugin.

## Isolated smoke check

```bash
HOME_DIR=$(mktemp -d)
mkdir -p "$HOME_DIR/plugins/tts"
ln -s /absolute/path/to/voxxy/plugins/tts/vox "$HOME_DIR/plugins/tts/vox"
printf '%s\n' 'plugins:' '  enabled: [tts/vox]' 'tts:' '  provider: vox' '  voice: rick' '  output_format: ogg' '  vox:' '    base_url: https://vox.delo.sh' > "$HOME_DIR/config.yaml"
HERMES_HOME="$HOME_DIR" HERMES_PLUGINS_DEBUG=1 hermes plugins list
```

Then run `text_to_speech` through Hermes or the isolated test in this plugin.
A healthy live synthesis creates a local file beginning with `OggS` and
containing `OpusHead`.

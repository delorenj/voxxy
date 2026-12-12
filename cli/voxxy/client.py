"""HTTP client wrapper over the voxxy-core public API.

Design notes:
- Response models are defined here (not imported from app/) because the CLI's
  contract is the *public HTTP wire format*, not the server's internal pydantic
  models. This decoupling means server-internal refactors that preserve the HTTP
  shape do not require CLI changes, and vice versa.
- All methods are synchronous. The CLI is a single-threaded command runner; async
  would add overhead and complexity for zero benefit. httpx.Client (not AsyncClient)
  is used throughout.
- SynthUrlResponse carries the X-Vox-Engine response header as an attribute.
  Rather than returning a tuple (which loses the pydantic benefits), we extend
  the model with an extra field that the model_validator populates after the JSON
  is parsed. This keeps call sites clean: `resp.engine` vs `resp, engine = ...`.
- VoxUnreachable is raised on ConnectError/TransportError so callers can
  distinguish "server is down" from "server returned an error" without catching
  httpx internals.
- Timeout defaults to 30s. Synthesis can take ~5-15s on the GPU; 30s leaves
  headroom for cold starts while not hanging indefinitely.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterator, Optional

import httpx
from pydantic import BaseModel, Field

_USE_ENV = object()
_REF_CACHE: dict[str, str | None] = {}


def _read_file_ref(ref: str) -> str | None:
    """``file:<path>`` is the whole file; ``file:<path>#NAME`` is NAME's value in a dotenv file.

    The self-hosted install points the CLI at the stack's own ``.env`` this way, so the
    key lives in one file the installer wrote with mode 600, never in config.toml.
    """
    target, _, name = ref[len("file:"):].partition("#")
    try:
        text = Path(target).expanduser().read_text()
    except OSError:
        return None
    if not name:
        return text.strip() or None
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip().removeprefix("export ").strip() == name:
            return value.strip().strip("'\"") or None
    return None


def is_key_ref(ref: str) -> bool:
    """A reference the CLI can resolve: ``op://...`` (a secret manager), ``file:<path>[#NAME]``, or
    ``keychain:<service>/<account>`` (the macOS login Keychain, where ``voxxy join`` keeps a client key)."""
    return ref.startswith(("op://", "file:", "keychain:"))


def _resolve_ref(ref: str) -> str | None:
    """Resolve a key reference once per process (``op read``, or a local file); a failed read is None."""
    if ref.startswith("file:"):
        return _read_file_ref(ref)
    if ref.startswith("keychain:"):
        if ref not in _REF_CACHE:
            from voxxy.keystore import keychain_read

            _REF_CACHE[ref] = keychain_read(ref)
        return _REF_CACHE[ref]
    if ref not in _REF_CACHE:
        import subprocess

        try:
            done = subprocess.run(["op", "read", "--no-newline", ref], capture_output=True,
                                  text=True, timeout=20, stdin=subprocess.DEVNULL)
            value = done.stdout.strip() if done.returncode == 0 else ""
            _REF_CACHE[ref] = value or None
        except (OSError, subprocess.TimeoutExpired):
            _REF_CACHE[ref] = None
    return _REF_CACHE[ref]


def env_api_key(environ: Optional[dict] = None) -> str | None:
    """The caller's Voxxy key: $VOX_API_KEY, else $VOX_API_KEY_REF, else config `api_key_ref` (op read).

    A ref (op://<vault>/...) is what services and host config carry, so no
    key is ever written to a file. Read once per process; a failed read is None
    (the server then answers 401 and the caller names VOX_API_KEY).
    """
    env = os.environ if environ is None else environ
    direct = (env.get("VOX_API_KEY") or "").strip()
    if direct:
        return direct
    ref = (env.get("VOX_API_KEY_REF") or "").strip()
    if not ref and environ is None:
        # Last, this host's config.toml `api_key_ref` (what `heyma setup` writes).
        try:
            from voxxy.config import load_config

            ref = (load_config().api_key_ref or "").strip()
        except Exception:  # noqa: BLE001 - an unreadable config means "no key", never a crash
            ref = ""
    return _resolve_ref(ref) if ref else None


def env_operator_key(environ: Optional[dict] = None) -> str | None:
    """The operator key for the consent review routes: $VOX_OPERATOR_KEY, else $VOX_OPERATOR_KEY_REF (op read).

    Same shape as ``env_api_key`` but with no config-file fallback: the operator key lives only where the
    operator keeps it. None means not set; the server then answers 503 or 403 and the command says which.
    """
    env = os.environ if environ is None else environ
    direct = (env.get("VOX_OPERATOR_KEY") or "").strip()
    if direct:
        return direct
    ref = (env.get("VOX_OPERATOR_KEY_REF") or "").strip()
    return _resolve_ref(ref) if ref else None


# ---------- typed exceptions ----------

class VoxError(Exception):
    """Base exception for all voxxy client errors."""


class VoxNotFound(VoxError):
    """Raised for HTTP 404 responses."""


class VoxValidationError(VoxError):
    """Raised for HTTP 4xx responses that are not 404."""


class VoxUnauthorized(VoxValidationError):
    """Raised for HTTP 401 responses."""


class VoxServerError(VoxError):
    """Raised for HTTP 5xx responses."""


class VoxUnreachable(VoxError):
    """Raised when the server cannot be reached (connection refused, DNS failure, etc.)."""


# ---------- response models (mirrors the public HTTP API, not server internals) ----------

class EngineInfo(BaseModel):
    """One entry in the /healthz engines[] array."""

    name: str
    ready: bool


class HealthResponse(BaseModel):
    """Full /healthz response body."""

    status: str
    engines: list[EngineInfo]


class VoiceOut(BaseModel):
    """Mirror of the VoiceOut shape returned by GET /voices and POST /voices.

    Fields match app/main.py's VoiceOut exactly. Keeping them in sync is a
    convention enforced by code review, not a build-time check. If the server
    adds a field, old CLI versions will silently ignore it (pydantic v2 default).
    """

    name: str
    display_name: str
    duration_s: float
    tags: list[str] = Field(default_factory=list)
    prompt_text: Optional[str] = None
    elevenlabs_voice_id: Optional[str] = None
    vibevoice_ref_path: Optional[str] = None
    vibevoice_speaker_tag: Optional[str] = None
    # Voxxy-level persona association. None = unset (consumers fall back to
    # persona frontmatter ``voices:``), "none" = explicitly no persona, else a
    # persona id. Older servers omit the field entirely; None covers that too.
    persona: Optional[str] = None


class ConsentReview(BaseModel):
    """One consent record, as GET /consent/reviews returns it (the operator's review queue)."""

    id: str
    voice: str
    principal: str
    sentence: str
    code: str
    transcript: Optional[str] = None
    phrase_score: Optional[float] = None
    code_ok: Optional[bool] = None
    speaker_score_reference: Optional[float] = None
    speaker_score_account: Optional[float] = None
    decision: str
    reason: Optional[str] = None
    has_reference_audio: bool = False
    created_at: str
    reviewed_at: Optional[str] = None
    reviewer: Optional[str] = None
    review_note: Optional[str] = None


class SinkStatusResponse(BaseModel):
    """Response from GET /sink/{key} — how many machines are listening."""

    key: str
    listeners: int


class SinkPlayResult(BaseModel):
    """Response from POST /sink/{key}/play and /sink/{key}/say.

    ``delivered == 0`` is a normal outcome, not an error: it means no machine
    was listening on that sink, and the caller should play the audio itself.
    """

    key: str
    delivered: int
    audio_url: Optional[str] = None


class SynthUrlResponse(BaseModel):
    """Response from POST /synthesize-url, extended with the X-Vox-Engine header.

    The ``vox_engine`` attribute is populated by VoxClient.synthesize_url after
    parsing the JSON body. It is NOT part of the JSON body itself; it comes from
    the X-Vox-Engine response header. Using a model field (vs a tuple return)
    keeps the calling code clean.
    """

    audio_url: str
    engine: str
    duration_s: Optional[float] = None
    bytes: int
    format: str = "ogg_opus"
    # Populated from the X-Vox-Engine response header after JSON parse.
    vox_engine_header: Optional[str] = None


# ---------- client ----------

class VoxClient:
    """Thin synchronous wrapper over the voxxy-core HTTP API.

    Instantiate once per command invocation; do not share across threads.
    The underlying httpx.Client is closed implicitly when the object is
    garbage-collected, or explicitly via the context manager protocol.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 120.0,
        api_key: str | None | object = _USE_ENV,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        resolved_api_key = self._resolve_api_key(api_key)
        self._auth_headers = self._build_auth_headers(resolved_api_key)
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers=self._auth_headers,
            transport=transport,
        )

    @staticmethod
    def _resolve_api_key(api_key: str | None | object) -> str | None:
        raw = env_api_key() if api_key is _USE_ENV else api_key
        if raw is None:
            return None
        cleaned = str(raw).strip()
        return cleaned or None

    @staticmethod
    def _build_auth_headers(api_key: str | None) -> dict[str, str]:
        if not api_key:
            return {}
        return {
            "Authorization": f"Bearer {api_key}",
            "X-API-Key": api_key,
        }

    def __enter__(self) -> "VoxClient":
        return self

    def __exit__(self, *_) -> None:
        self._client.close()

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Execute a request and raise typed exceptions on failure."""
        try:
            resp = self._client.request(method, path, **kwargs)
        except httpx.ConnectError as exc:
            raise VoxUnreachable(f"Could not connect to voxxy server: {exc}") from exc
        except httpx.TransportError as exc:
            raise VoxUnreachable(f"Transport error talking to voxxy server: {exc}") from exc

        if resp.status_code == 404:
            raise VoxNotFound(f"Not found: {method} {path} → 404")
        if resp.status_code == 401:
            raise VoxUnauthorized(f"Unauthorized: {method} {path} → 401")
        if 400 <= resp.status_code < 500:
            body = resp.text[:200]
            raise VoxValidationError(
                f"Client error: {method} {path} → {resp.status_code}: {body}"
            )
        if resp.status_code >= 500:
            body = resp.text[:200]
            raise VoxServerError(
                f"Server error: {method} {path} → {resp.status_code}: {body}"
            )

        return resp

    def list_consent_reviews(self, status: str = "review") -> list[ConsentReview]:
        """GET /consent/reviews: consent records waiting for a person (operator key)."""
        resp = self._request("GET", "/consent/reviews", params={"status": status})
        return [ConsentReview.model_validate(r) for r in resp.json()]

    def resolve_consent_review(self, record_id: str, decision: str, note: str | None = None) -> ConsentReview:
        """POST /consent/reviews/{id}: ``approve`` or ``reject`` a queued own-voice recording (operator key)."""
        payload: dict = {"decision": decision}
        if note:
            payload["note"] = note
        resp = self._request("POST", f"/consent/reviews/{record_id}", json=payload)
        return ConsentReview.model_validate(resp.json())

    def consent_review_audio(self, record_id: str, which: str = "consent") -> bytes:
        """GET /consent/reviews/{id}/audio: the recording behind a record (``consent`` or ``reference``)."""
        return self._request("GET", f"/consent/reviews/{record_id}/audio", params={"which": which}).content

    def invite_client(self, name: str, voices: list[str], daily_chars: int) -> dict:
        """POST /clients/{name}/invite: a single-use join link for one client (operator key)."""
        return self._request("POST", f"/clients/{name}/invite",
                             json={"voices": voices, "daily_chars": daily_chars}).json()

    def list_clients(self) -> list[dict]:
        """GET /clients: every client, its voices, budget and whether it joined; never a key (operator key)."""
        return self._request("GET", "/clients").json()

    def revoke_client(self, name: str) -> dict:
        """DELETE /clients/{name}: the client's key stops working now (operator key)."""
        return self._request("DELETE", f"/clients/{name}").json()

    def join_client(self, code: str) -> dict:
        """POST /clients/join: spend a join code; the one response that ever carries the client's key (no key)."""
        return self._request("POST", "/clients/join", json={"code": code}).json()

    def license_status(self) -> dict:
        """GET /license: the self-hosted license state, reason, id and dates (API key)."""
        return self._request("GET", "/license").json()

    def set_license(self, key: str) -> dict:
        """POST /license: check and store a VS1 license key; an invalid key raises VoxValidationError (422)."""
        return self._request("POST", "/license", json={"key": key}).json()

    def healthz(self) -> HealthResponse:
        """GET /healthz — returns overall status + per-engine readiness."""
        resp = self._request("GET", "/healthz")
        return HealthResponse.model_validate(resp.json())

    def list_voices(self) -> list[VoiceOut]:
        """GET /voices — returns all saved voice profiles."""
        resp = self._request("GET", "/voices")
        return [VoiceOut.model_validate(v) for v in resp.json()]

    def get_voice(self, name: str) -> VoiceOut:
        """GET /voices/{name} — returns one voice profile.

        Raises VoxNotFound if the voice does not exist.
        """
        resp = self._request("GET", f"/voices/{name}")
        return VoiceOut.model_validate(resp.json())

    def create_voice(
        self,
        name: str,
        display_name: str,
        audio_path: Path,
        *,
        tags: Optional[list[str]] = None,
        prompt_text: Optional[str] = None,
    ) -> VoiceOut:
        """POST /voices — create or replace a voice profile.

        Sends the audio as a multipart form upload. The server does its own
        trimming and downmixing; the CLI preprocesses first (via audio.py) so
        the upload is already clean and the server's work is trivial.
        """
        form_data: dict = {
            "name": name,
            "display_name": display_name,
        }
        if tags:
            form_data["tags"] = ",".join(tags)
        if prompt_text:
            form_data["prompt_text"] = prompt_text

        with open(audio_path, "rb") as fh:
            files = {"audio": (audio_path.name, fh, "audio/wav")}
            resp = self._request("POST", "/voices", data=form_data, files=files)

        return VoiceOut.model_validate(resp.json())

    def set_voice_persona(self, name: str, persona: Optional[str]) -> VoiceOut:
        """PUT /voices/{name}/persona — associate a persona with a voice.

        ``persona`` is a persona id, ``"none"`` (explicitly no persona) or None
        (clear the association). Raises VoxNotFound for an unknown voice and
        VoxValidationError for a malformed slug (422).
        """
        resp = self._request("PUT", f"/voices/{name}/persona", json={"persona": persona})
        return VoiceOut.model_validate(resp.json())

    def delete_voice(self, name: str) -> None:
        """DELETE /voices/{name}.

        Raises VoxNotFound if the voice does not exist.
        """
        self._request("DELETE", f"/voices/{name}")

    def synthesize_url(
        self,
        text: str,
        voice: Optional[str] = None,
        *,
        cfg: float = 2.0,
        steps: int = 10,
    ) -> SynthUrlResponse:
        """POST /synthesize-url — synthesize, transcode to OGG, return a URL.

        The returned SynthUrlResponse includes the X-Vox-Engine response header
        value in the ``vox_engine_header`` field so callers can log which engine
        served the request.
        """
        payload: dict = {"text": text, "cfg": cfg, "steps": steps}
        if voice:
            payload["voice"] = voice

        resp = self._request("POST", "/synthesize-url", json=payload)
        result = SynthUrlResponse.model_validate(resp.json())
        result.vox_engine_header = resp.headers.get("x-vox-engine")
        return result

    def synthesize_wav(
        self,
        text: str,
        voice: Optional[str] = None,
        *,
        cfg: float = 2.0,
        steps: int = 10,
    ) -> bytes:
        """POST /synthesize — returns raw WAV bytes.

        Used by ``voxxy speak --raw``. Bypasses the audio cache and OGG
        transcoding path; bytes are returned inline and never stored on the server.
        """
        payload: dict = {"text": text, "cfg": cfg, "steps": steps}
        if voice:
            payload["voice"] = voice

        resp = self._request("POST", "/synthesize", json=payload)
        return resp.content

    def fetch_audio(self, url: str) -> bytes:
        """GET an audio URL and return the raw bytes.

        Used after synthesize_url to download the OGG blob. Audio cache URLs are
        intentionally public so third parties (Telegram, browsers, Home
        Assistant) can fetch them without credentials. Use a fresh request here
        rather than the authenticated client so a cross-host ``audio_url`` can
        never receive our VOX_API_KEY headers by accident.
        """
        try:
            resp = httpx.get(url, timeout=self._client.timeout)
        except httpx.ConnectError as exc:
            raise VoxUnreachable(f"Could not fetch audio from {url}: {exc}") from exc
        except httpx.TransportError as exc:
            raise VoxUnreachable(f"Transport error fetching {url}: {exc}") from exc

        if resp.status_code == 404:
            raise VoxNotFound(f"Audio not found at {url} (cache may have expired)")
        if resp.status_code == 401:
            raise VoxUnauthorized(f"Unauthorized fetching audio at {url}")
        if resp.status_code >= 400:
            raise VoxServerError(f"Error fetching audio: {resp.status_code}")

        return resp.content

    # ---------- sink relay ----------

    def sink_status(self, key: str) -> SinkStatusResponse:
        """GET /sink/{key} — how many listeners the sink currently has.

        Cheap enough to call before every synthesis, which is how `speak` avoids
        synthesizing twice: it learns which path to take *before* committing to
        raw-WAV-for-local or OGG-to-cache-for-remote.
        """
        resp = self._request("GET", f"/sink/{key}")
        return SinkStatusResponse.model_validate(resp.json())

    def sink_play(
        self,
        key: str,
        audio_url: str,
        *,
        text: Optional[str] = None,
        voice: Optional[str] = None,
        engine: Optional[str] = None,
        duration_s: Optional[float] = None,
    ) -> SinkPlayResult:
        """POST /sink/{key}/play — push an already-synthesized URL to a sink."""
        payload: dict = {"audio_url": audio_url}
        if text is not None:
            payload["text"] = text
        if voice is not None:
            payload["voice"] = voice
        if engine is not None:
            payload["engine"] = engine
        if duration_s is not None:
            payload["duration_s"] = duration_s

        resp = self._request("POST", f"/sink/{key}/play", json=payload)
        return SinkPlayResult.model_validate(resp.json())

    def sink_say(
        self,
        key: str,
        text: str,
        voice: Optional[str] = None,
        *,
        cfg: float = 2.0,
        steps: int = 10,
    ) -> SinkPlayResult:
        """POST /sink/{key}/say — synthesize and push to a sink in one call."""
        payload: dict = {"text": text, "cfg": cfg, "steps": steps}
        if voice:
            payload["voice"] = voice

        resp = self._request("POST", f"/sink/{key}/say", json=payload)
        return SinkPlayResult.model_validate(resp.json())

    def stream_sink_events(self, key: str) -> Iterator[dict]:
        """GET /sink/{key}/events — yield decoded SSE events until disconnect.

        Yields ``{"event": <name>, "data": <parsed json>}``. The read timeout is
        disabled for the life of the stream: an idle sink is the normal state,
        and the server's heartbeat comments are what prove the connection is
        still alive. Comment frames are consumed here, never surfaced.

        Reconnect policy is the caller's business — this generator simply ends
        when the stream does.
        """
        # connect/write/pool keep their bounds so a dead server still fails fast;
        # only the read timeout goes away, because waiting is the point.
        timeout = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}

        try:
            with self._client.stream(
                "GET", f"/sink/{key}/events", timeout=timeout, headers=headers
            ) as resp:
                if resp.status_code == 401:
                    raise VoxUnauthorized(f"Unauthorized subscribing to sink '{key}'")
                if resp.status_code >= 400:
                    resp.read()
                    raise VoxServerError(
                        f"sink subscribe failed: {resp.status_code}: {resp.text[:200]}"
                    )

                event = "message"
                data_lines: list[str] = []
                for line in resp.iter_lines():
                    line = line.rstrip("\r")
                    if line.startswith(":"):
                        continue  # heartbeat comment
                    if line == "":
                        if data_lines:
                            raw = "\n".join(data_lines)
                            data_lines = []
                            name, event = event, "message"
                            try:
                                yield {"event": name, "data": json.loads(raw)}
                            except json.JSONDecodeError:
                                yield {"event": name, "data": {"raw": raw}}
                        continue
                    if line.startswith("event:"):
                        event = line[len("event:"):].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[len("data:"):].lstrip())
        except httpx.ConnectError as exc:
            raise VoxUnreachable(f"Could not connect to sink stream: {exc}") from exc
        except httpx.TransportError as exc:
            raise VoxUnreachable(f"Sink stream dropped: {exc}") from exc

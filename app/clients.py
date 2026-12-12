"""Client keys: a scoped key for one outside listener (a Genesis client's Mac, a customer's script).

A client key is not the root key (``VOX_API_KEY``). It can only speak, in the voices named on it, up to a daily
character budget, on the local engines (never the paid ElevenLabs fallback), and list those voices. It cannot upload,
design, clone, delete, review consent, use sinks or MCP, or send a reference clip.

The operator (``VOX_OPERATOR_KEY``) invites a client by name with its voices and budget and gets a single-use link
``https://<vox>/join#<code>`` (7 days; a new invite voids the previous unused one). ``voxxy join <link>`` spends the code
at ``POST /clients/join``, which mints the key at that moment and returns it once. Only the key's sha256 is stored, so
nobody, the operator included, ever sees it. A new join replaces the client's previous key; revoking clears it.

Production state is Postgres (migrations/005_clients.sql); ``MemoryClientStore`` is the tests' and the fallback's.
The daily budget and the join-failure limit are counted in this process (a restart forgives them).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
CODE = re.compile(r"[A-Za-z0-9_-]{20,64}")
KEY_PREFIX = "vxc_"
INVITE_TTL_SECONDS = 7 * 86400
MAX_VOICES = 20
DAILY_CHARS = (1_000, 1_000_000)
JOIN_FAILURES_PER_HOUR = 30
BODY_MAX = 256 * 1024
TEXT_MAX = 4096
LOCAL_ENGINES = ["voxcpm", "vibevoice"]  # a client key never reaches the paid ElevenLabs fallback
CACHE_SECONDS = 30.0

# (method, path) a client key may call; everything else is 403 client_key_scope.
ROUTES = {("POST", "/synthesize"), ("POST", "/synthesize-url"), ("POST", "/v1/audio/speech"),
          ("GET", "/voices"), ("GET", "/v1/audio/voices"), ("GET", "/v1/models")}
SYNTH_FIELDS = {"text", "voice", "cfg", "steps", "normalize", "denoise", "language"}
SPEECH_FIELDS = {"model", "input", "voice", "response_format", "speed", "instructions", "stream_format"}


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass
class Client:
    name: str
    voices: list[str]
    daily_chars: int
    key_sha256: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    joined_at: Optional[float] = None
    revoked_at: Optional[float] = None

    def view(self) -> dict:
        """What the operator sees: never a key or its hash."""
        return {"name": self.name, "voices": list(self.voices), "daily_chars": self.daily_chars,
                "joined": self.key_sha256 is not None and self.revoked_at is None,
                "joined_at": _iso(self.joined_at), "revoked_at": _iso(self.revoked_at)}


def _iso(t: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat() if t else None


class Refused(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail

    def response(self) -> JSONResponse:
        return JSONResponse({"detail": self.detail, "code": self.code}, status_code=self.status,
                            headers={"X-Vox-Error": self.code})


# ---------------------------------------------------------------- stores


class MemoryClientStore:
    def __init__(self) -> None:
        self.clients: dict[str, Client] = {}
        self.invites: dict[str, tuple[str, float, Optional[float]]] = {}  # code_sha256 -> (name, expires, used)
        self._lock = asyncio.Lock()

    async def invite(self, name: str, voices: list[str], daily_chars: int, code_sha256: str, expires_at: float) -> Client:
        async with self._lock:
            c = self.clients.get(name)
            if c is None:
                c = self.clients[name] = Client(name, list(voices), daily_chars)
            else:
                c.voices, c.daily_chars = list(voices), daily_chars
            for k, (n, _, used) in list(self.invites.items()):
                if n == name and used is None:
                    del self.invites[k]
            self.invites[code_sha256] = (name, expires_at, None)
            return c

    async def redeem(self, code_sha256: str, key_sha256: str, now: float) -> Optional[Client]:
        async with self._lock:
            found = self.invites.get(code_sha256)
            if found is None or found[2] is not None or found[1] <= now or found[0] not in self.clients:
                return None
            self.invites[code_sha256] = (found[0], found[1], now)
            c = self.clients[found[0]]
            c.key_sha256, c.joined_at, c.revoked_at = key_sha256, now, None
            return c

    async def by_key(self, key_sha256: str) -> Optional[Client]:
        for c in self.clients.values():
            if c.key_sha256 == key_sha256 and c.revoked_at is None:
                return c
        return None

    async def list(self) -> list[Client]:
        return sorted(self.clients.values(), key=lambda c: c.name)

    async def revoke(self, name: str, now: float) -> bool:
        async with self._lock:
            c = self.clients.get(name)
            if c is None:
                return False
            c.key_sha256, c.revoked_at = None, now
            for k, (n, _, used) in list(self.invites.items()):
                if n == name and used is None:
                    del self.invites[k]
            return True


class PgClientStore:
    """migrations/005_clients.sql: vox_clients (one row per client) and vox_client_invites (one row per link)."""

    def __init__(self, pool) -> None:
        self.pool = pool

    @staticmethod
    def _row(r) -> Client:
        return Client(r["name"], list(r["voices"]), r["daily_chars"], r["key_sha256"], r["created_at"].timestamp(),
                      r["joined_at"].timestamp() if r["joined_at"] else None,
                      r["revoked_at"].timestamp() if r["revoked_at"] else None)

    async def invite(self, name, voices, daily_chars, code_sha256, expires_at) -> Client:
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "INSERT INTO vox_clients (name, voices, daily_chars) VALUES ($1, $2, $3) "
                "ON CONFLICT (name) DO UPDATE SET voices = EXCLUDED.voices, daily_chars = EXCLUDED.daily_chars "
                "RETURNING *", name, list(voices), daily_chars)
            await conn.execute("DELETE FROM vox_client_invites WHERE name = $1 AND used_at IS NULL", name)
            await conn.execute("INSERT INTO vox_client_invites (code_sha256, name, expires_at) VALUES ($1, $2, $3)",
                               code_sha256, name, datetime.fromtimestamp(expires_at, tz=timezone.utc))
            return self._row(row)

    async def redeem(self, code_sha256, key_sha256, now) -> Optional[Client]:
        at = datetime.fromtimestamp(now, tz=timezone.utc)
        async with self.pool.acquire() as conn, conn.transaction():
            name = await conn.fetchval(
                "UPDATE vox_client_invites SET used_at = $2 WHERE code_sha256 = $1 AND used_at IS NULL "
                "AND expires_at > $2 RETURNING name", code_sha256, at)
            if name is None:
                return None
            row = await conn.fetchrow(
                "UPDATE vox_clients SET key_sha256 = $2, joined_at = $3, revoked_at = NULL WHERE name = $1 RETURNING *",
                name, key_sha256, at)
            return self._row(row) if row else None

    async def by_key(self, key_sha256) -> Optional[Client]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM vox_clients WHERE key_sha256 = $1 AND revoked_at IS NULL", key_sha256)
        return self._row(row) if row else None

    async def list(self) -> list[Client]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM vox_clients ORDER BY name")
        return [self._row(r) for r in rows]

    async def revoke(self, name, now) -> bool:
        at = datetime.fromtimestamp(now, tz=timezone.utc)
        async with self.pool.acquire() as conn, conn.transaction():
            done = await conn.execute(
                "UPDATE vox_clients SET key_sha256 = NULL, revoked_at = $2 WHERE name = $1", name, at)
            await conn.execute("DELETE FROM vox_client_invites WHERE name = $1 AND used_at IS NULL", name)
        return done.endswith(" 1")


# ---------------------------------------------------------------- the one place client keys are decided


class Clients:
    def __init__(self, store, clock=time.time) -> None:
        self.store, self.clock = store, clock
        self._cache: dict[str, tuple[float, Optional[Client]]] = {}
        self._spent: dict[tuple[str, str], int] = {}
        self._join_failures: list[float] = []

    def forget_cache(self) -> None:
        self._cache.clear()

    async def lookup(self, key: str) -> Optional[Client]:
        if not key.startswith(KEY_PREFIX) or len(key) > 128:
            return None
        digest, now = sha256(key), time.monotonic()
        hit = self._cache.get(digest)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
        client = await self.store.by_key(digest)
        if len(self._cache) > 1000:
            self._cache.clear()
        self._cache[digest] = (now, client)
        return client

    async def invite(self, name: str, voices: list[str], daily_chars: int) -> tuple[Client, str]:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Refused(422, "invalid_name", "a client name is lowercase letters, digits and hyphens")
        if (not isinstance(voices, list) or not 1 <= len(voices) <= MAX_VOICES or len(set(voices)) != len(voices)
                or not all(isinstance(v, str) and 0 < len(v) <= 80 for v in voices)):
            raise Refused(422, "invalid_voices", f"name 1 to {MAX_VOICES} different voices")
        if type(daily_chars) is not int or not DAILY_CHARS[0] <= daily_chars <= DAILY_CHARS[1]:
            raise Refused(422, "invalid_daily_chars", f"daily_chars is {DAILY_CHARS[0]} to {DAILY_CHARS[1]}")
        code = secrets.token_urlsafe(24)
        client = await self.store.invite(name, voices, daily_chars, sha256(code), self.clock() + INVITE_TTL_SECONDS)
        self.forget_cache()
        return client, code

    async def join(self, code) -> tuple[Client, str]:
        now = self.clock()
        self._join_failures = [t for t in self._join_failures if now - t < 3600]
        if len(self._join_failures) >= JOIN_FAILURES_PER_HOUR:
            raise Refused(429, "join_rate_limited", "too many tries; wait an hour")
        if not isinstance(code, str) or not CODE.fullmatch(code):
            self._join_failures.append(now)
            raise Refused(404, "invalid_or_used_code", "this link is used or expired; ask for a new one")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        client = await self.store.redeem(sha256(code), sha256(key), now)
        if client is None:
            self._join_failures.append(now)
            raise Refused(404, "invalid_or_used_code", "this link is used or expired; ask for a new one")
        self.forget_cache()
        return client, key

    async def revoke(self, name: str) -> bool:
        done = await self.store.revoke(name, self.clock())
        self.forget_cache()
        return done

    def spend(self, client: Client, chars: int) -> None:
        day = datetime.fromtimestamp(self.clock(), tz=timezone.utc).strftime("%Y-%m-%d")
        used = self._spent.get((client.name, day), 0)
        if used + chars > client.daily_chars:
            raise Refused(429, "client_daily_budget", f"this key's daily budget ({client.daily_chars} characters) is used up")
        if len(self._spent) > 10_000:
            self._spent = {k: v for k, v in self._spent.items() if k[1] == day}
        self._spent[(client.name, day)] = used + chars

    def check(self, client: Client, path: str, body: object) -> tuple[dict, int]:
        """The body a client key may send to a speaking route, rewritten to the local engines, and its size in
        characters. Anything else is refused before the route runs."""
        if not isinstance(body, dict):
            raise Refused(422, "invalid_body", "the body is a JSON object")
        allowed, text_field = (SPEECH_FIELDS, "input") if path == "/v1/audio/speech" else (SYNTH_FIELDS, "text")
        extra = set(body) - allowed
        if extra:
            raise Refused(403, "client_key_field", f"this key cannot send: {', '.join(sorted(extra))}")
        voice = body.get("voice")
        if not isinstance(voice, str) or voice not in client.voices:
            raise Refused(403, "client_key_voice", "this key speaks only in: " + ", ".join(client.voices))
        text = body.get(text_field)
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
            raise Refused(422, "invalid_text", f"{text_field} is 1 to {TEXT_MAX} characters")
        if path != "/v1/audio/speech":
            body = {**body, "engines": list(LOCAL_ENGINES)}
        return body, len(text)

    async def admit(self, client: Client, scope: Scope, receive: Receive, send: Send, app: ASGIApp) -> None:
        method, path = str(scope.get("method", "GET")).upper(), str(scope.get("path", "/"))
        path = path if path == "/" else path.rstrip("/")
        try:
            if (method, path) not in ROUTES:
                raise Refused(403, "client_key_scope", "this key can only speak and list its voices")
            scope.setdefault("state", {})["vox_client"] = {"name": client.name, "voices": list(client.voices)}
            if method != "POST":
                await app(scope, receive, send)
                return
            raw = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                raw.extend(message.get("body", b""))
                if len(raw) > BODY_MAX:
                    raise Refused(413, "body_too_large", "the body is too large")
                if not message.get("more_body"):
                    break
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                raise Refused(422, "invalid_body", "the body is a JSON object") from None
            body, chars = self.check(client, path, body)
            self.spend(client, chars)
        except Refused as refused:
            await refused.response()(scope, receive, send)
            return
        payload = json.dumps(body).encode()
        headers = [(k, v) for k, v in scope.get("headers", []) if k.lower() not in (b"content-length", b"x-vox-require-local")]
        headers += [(b"content-length", str(len(payload)).encode()), (b"x-vox-require-local", b"1")]
        sent = False

        async def replay() -> dict:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": payload, "more_body": False}

        await app({**scope, "headers": headers}, replay, send)


_current: Optional[Clients] = None


def install(clients: Optional[Clients]) -> None:
    """The process's client-key registry (set at startup; None switches client keys off)."""
    global _current
    _current = clients


def current() -> Optional[Clients]:
    return _current


def allowed_voices(request) -> Optional[set[str]]:
    """The voice names a client-key request may see, or None for every other caller."""
    state = request.scope.get("state") or {}
    client = state.get("vox_client")
    return set(client["voices"]) if client else None

"""``voxxy join`` and ``voxxy clients``: scoped client keys.

The operator (``VOX_OPERATOR_KEY``) runs ``voxxy clients invite NAME --voice ...`` and sends the person the link it
prints, ``https://<vox>/join#<code>``. On their computer, ``voxxy join '<link>'`` spends the code once, keeps the key the
server mints (the login Keychain on a Mac, a 0600 file elsewhere) and points config.toml at it. That key can only speak
the invited voices, within a daily character budget, on the local engines; it cannot list, add or change voices.
"""

from __future__ import annotations

import json as _json
import re
from urllib.parse import urlsplit

import typer
from rich.console import Console
from rich.table import Table

from voxxy.client import (
    VoxClient,
    VoxError,
    VoxNotFound,
    VoxUnreachable,
    VoxValidationError,
)
from voxxy.commands.consent import _call, _client
from voxxy.config import load_config, save_config

console = Console()
CODE = re.compile(r"[A-Za-z0-9_-]{20,64}")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class BadLink(ValueError):
    pass


def register(clients_app: typer.Typer) -> None:
    clients_app.command("invite")(invite)
    clients_app.command("list")(list_)
    clients_app.command("revoke")(revoke)


def register_join(app: typer.Typer) -> None:
    app.command("join")(join)


def join_parts(link: str) -> tuple[str, str]:
    """``https://HOST[/prefix]/join#CODE`` -> (base URL, code). http only for this computer; never a query string."""
    parts = urlsplit((link or "").strip())
    local = parts.hostname in LOCAL_HOSTS
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise BadLink("not a join link: it must start with https://")
    if not parts.netloc or parts.query or not parts.path.endswith("/join"):
        raise BadLink("not a join link: expected https://<host>/join#<code>")
    if not CODE.fullmatch(parts.fragment):
        raise BadLink("not a join link: the part after # is missing or cut off; copy the whole address")
    base = f"{parts.scheme}://{parts.netloc}{parts.path[:-len('/join')]}".rstrip("/")
    return base, parts.fragment


def _die(message: str, code: int) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=code)


def join(
    link: str = typer.Argument(..., help="The join link you were sent, in quotes: 'https://<host>/join#<code>'."),
    replace: bool = typer.Option(False, "--replace", help="Replace the Voxxy key this computer already has."),
) -> None:
    """Join a Voxxy server with a one-time link: this computer gets its own key, kept in the login Keychain on a Mac."""
    from voxxy import keystore

    try:
        base, code = join_parts(link)
    except BadLink as exc:
        _die(str(exc), 2)
    cfg = load_config()
    if cfg.api_key_ref and not replace:  # checked before the code is spent: a refusal here costs nothing
        _die(f"this computer already has a Voxxy key ({cfg.api_key_ref}); run again with --replace to swap it.", 5)
    try:
        grant = VoxClient(base, api_key=None, timeout=30).join_client(code)
    except VoxUnreachable as exc:
        _die(f"could not reach {base}: {exc}", 3)
    except VoxNotFound:
        _die("this link is used or expired; ask for a new one.", 4)
    except VoxValidationError as exc:
        _die("too many tries from here; wait an hour and try again." if "→ 429" in str(exc) else str(exc), 5)
    except VoxError as exc:
        _die(str(exc), 1)
    key, voices = grant.get("key") or "", [v for v in grant.get("voices") or [] if isinstance(v, str)]
    if not key.startswith("vxc_") or not voices:
        _die("the server's answer did not carry a client key; nothing was saved.", 1)
    host = urlsplit(base).netloc
    try:
        ref = keystore.save_key(host, key)
    except keystore.KeyStoreError as exc:
        _die(f"{exc}. The link is spent; ask for a new one.", 1)
    cfg.default_url = base
    cfg.api_key_ref = ref
    if cfg.default_voice not in voices:
        cfg.default_voice = voices[0]
    save_config(cfg)
    where = "your login Keychain" if ref.startswith("keychain:") else ref[len("file:"):]
    console.print(f"[green]joined[/green] {base} as {grant.get('name')}. The key is in {where}.")
    console.print(f"Voices: {', '.join(voices)} (default {cfg.default_voice}); "
                  f"{grant.get('daily_chars')} characters a day.")
    console.print("Try it: [bold]voxxy speak 'hello there'[/bold]")


def invite(
    name: str = typer.Argument(..., help="Client name: lowercase letters, digits and dashes."),
    voice: list[str] = typer.Option(..., "--voice", "-v", help="A voice this client may speak (repeat)."),
    daily_chars: int = typer.Option(20_000, "--daily-chars", help="Characters a day this client may speak."),
    as_json: bool = typer.Option(False, "-j", "--json", help="Dump raw JSON."),
) -> None:
    """Make a single-use join link for a client (operator key). Re-inviting changes its voices and budget."""
    client = _client()
    out = _call(lambda: client.invite_client(name, voice, daily_chars))
    if as_json:
        typer.echo(_json.dumps(out, indent=2))
        return
    days = int(out.get("expires_in", 0)) // 86400
    console.print(f"[green]invited[/green] {out['name']}: {', '.join(out['voices'])}, {out['daily_chars']} chars/day.")
    console.print(f"Send them this link (works once, {days} days):")
    typer.echo(out["link"])
    console.print(f"[dim]They run: voxxy join '{out['link'].split('#')[0]}#…'[/dim]")


def list_(as_json: bool = typer.Option(False, "-j", "--json", help="Dump raw JSON.")) -> None:
    """Every client: voices, daily budget, joined or not (operator key)."""
    items = _call(lambda: _client().list_clients())
    if as_json:
        typer.echo(_json.dumps(items, indent=2))
        return
    if not items:
        console.print("[dim]no clients[/dim]")
        return
    table = Table(title=f"Voxxy clients ({len(items)})")
    for col in ("name", "voices", "chars/day", "state"):
        table.add_column(col, style="cyan" if col == "name" else None)
    for c in items:
        state = ("revoked" if c.get("revoked_at") else "joined" if c.get("joined") else "invited")
        table.add_row(c["name"], ", ".join(c.get("voices") or []), str(c.get("daily_chars")), state)
    console.print(table)


def revoke(name: str = typer.Argument(..., help="Client name.")) -> None:
    """Stop a client's key now and void its unused link (operator key)."""
    _call(lambda: _client().revoke_client(name))
    console.print(f"[green]revoked[/green] {name}: its key no longer works.")


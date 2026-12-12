"""Top-level Typer app wiring.

Subcommand groups (`daemon`, `engine`, `voice`, `persona`) are mounted as sub-apps.
Leaf commands live under :mod:`voxxy.commands` and register themselves
onto either the root or the right sub-app via a ``register`` entrypoint.
Kept thin here so cold-start cost stays low for shell completions.
"""

from __future__ import annotations

import sys

import typer

from voxxy import _bundle
from voxxy.commands import clients as clients_commands
from voxxy.commands import consent as consent_commands
from voxxy.commands import daemon as daemon_commands
from voxxy.commands import engine as engine_commands
from voxxy.commands import license as license_commands
from voxxy.commands import listen as listen_commands
from voxxy.commands import setup as setup_commands
from voxxy.commands import speak as speak_commands
from voxxy.commands import util as util_commands
from voxxy.commands import voice as voice_commands

app = typer.Typer(
    name="voxxy",
    help="Unified CLI for vox-tts. See 'voxxy <command> --help' for details.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

daemon_app = typer.Typer(help="Stack lifecycle: start, stop, status, install.")
engine_app = typer.Typer(help="Engine control: list, use, enable, disable, logs.")
voice_app = typer.Typer(help=(
    "Voice management: list, info, add, candidates, clone, isolate, delete, persona." if _bundle.FLEET
    else "Voice management: list, info, add, candidates, isolate, delete."
))
sink_app = typer.Typer(help="Sink relay: route audio to the machine you're at.")
consent_app = typer.Typer(help="Consent review queue (operator key): reviews, approve, reject, audio.")
license_app = typer.Typer(help="Self-hosted license key: show, import.")
clients_app = typer.Typer(help="Scoped client keys (operator key): invite, list, revoke.")

app.add_typer(daemon_app, name="daemon")
app.add_typer(engine_app, name="engine")
app.add_typer(voice_app, name="voice")
app.add_typer(sink_app, name="sink")
app.add_typer(consent_app, name="consent")
app.add_typer(license_app, name="license")
app.add_typer(clients_app, name="clients")


@app.callback()
def _root(
    ctx: typer.Context,
    debug: bool = typer.Option(
        False,
        "-d", "--debug",
        help="Raise exceptions instead of handling them gracefully.",
        is_eager=False,
    ),
    quiet: bool = typer.Option(
        False,
        "-q", "--quiet",
        help="Suppress non-data output (errors still go to stderr).",
        is_eager=False,
    ),
) -> None:
    """Global options that apply to every subcommand."""
    ctx.ensure_object(dict)
    ctx.obj["debug"] = debug
    ctx.obj["quiet"] = quiet


# Top-level leaves (health, logs, version, speak, listen).
util_commands.register(app)
speak_commands.register(app)
listen_commands.register(app)
setup_commands.register(app)
clients_commands.register_join(app)

# Engine, voice, and daemon commands.
engine_commands.register(engine_app)
voice_commands.register(voice_app)
consent_commands.register(consent_app)
clients_commands.register(clients_app)
license_commands.register(license_app)
listen_commands.register_sink(sink_app)
daemon_commands.register(daemon_app)

# Fleet-only commands. The self-hosted bundle ships without these modules (pricing doc N11).
if _bundle.FLEET:
    from voxxy.commands import persona as persona_commands

    persona_app = typer.Typer(help="Voice personas: list, show, dry-run rewrites, generate.")
    app.add_typer(persona_app, name="persona")
    persona_commands.register(persona_app)


def main() -> None:
    """Entrypoint used by ``[project.scripts] voxxy``."""
    from voxxy.errors import (
        ProjectNotFound,
        VoxUnreachable,
        FfmpegMissing,
        DockerError,
        EXIT_NOT_FOUND,
        EXIT_UNREACHABLE,
        EXIT_GENERIC,
    )

    try:
        app()
    except SystemExit:
        # typer.Exit and SystemExit are intentional control-flow signals;
        # always propagate them. typer.Exit is a subclass of SystemExit.
        raise
    except ProjectNotFound as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        sys.exit(EXIT_NOT_FOUND)
    except VoxUnreachable as exc:
        typer.secho(f"vox service unreachable: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(EXIT_UNREACHABLE)
    except FfmpegMissing as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        sys.exit(EXIT_GENERIC)
    except DockerError as exc:
        typer.secho(f"docker: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(EXIT_GENERIC)
    except Exception as exc:
        typer.secho(f"unexpected error: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(EXIT_GENERIC)


if __name__ == "__main__":
    main()

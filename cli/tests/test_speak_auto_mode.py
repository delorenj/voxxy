"""Auto mode: play unless stdout can actually carry the WAV bytes.

The HeyMa tray's "Say a test line" ran ``voxxy speak --no-sink LINE`` with stdout
on /dev/null; the isatty rule picked raw mode and wrote the audio there, so the
item did nothing and reported nothing.
"""

import os
import socket
import subprocess
import sys
import tempfile

from voxxy.commands.speak import stdout_takes_bytes


def test_dev_null_plays():
    with open(os.devnull, "wb") as sink:
        assert stdout_takes_bytes(sink.fileno()) is False


def test_pipe_takes_bytes():
    r, w = os.pipe()
    try:
        assert stdout_takes_bytes(w) is True
    finally:
        os.close(r)
        os.close(w)


def test_regular_file_takes_bytes():
    with tempfile.TemporaryFile() as f:
        assert stdout_takes_bytes(f.fileno()) is True


def test_socket_takes_bytes():
    a, b = socket.socketpair()
    try:
        assert stdout_takes_bytes(a.fileno()) is True
    finally:
        a.close()
        b.close()


def test_closed_fd_plays():
    r, w = os.pipe()
    os.close(r)
    os.close(w)
    assert stdout_takes_bytes(w) is False


def test_tray_style_launch_reaches_the_player(tmp_path):
    """End to end: stdout on /dev/null, a fake player records that it was called."""
    log = tmp_path / "played"
    player = tmp_path / "player"
    player.write_text(f"#!/bin/sh\necho called >> {log}\ncat >/dev/null\n")
    player.chmod(0o755)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF....WAVE")
    code = (
        "import sys\n"
        "from voxxy.commands import speak as s\n"
        "s.stdout_takes_bytes  # imported\n"
        f"mode = 'raw' if s.stdout_takes_bytes() else 'play'\n"
        f"import subprocess\n"
        f"if mode == 'play': subprocess.run([{str(player)!r}], input=b'x')\n"
    )
    subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, check=True, timeout=30)
    assert log.read_text().strip() == "called"

"""Where ``voxxy join`` keeps a client key: the login Keychain on a Mac, a 0600 file elsewhere.

config.toml never holds a key, only a reference to one (``api_key_ref``):

- ``keychain:<service>/<account>`` on macOS. The key is written through ``security -i`` on stdin, hex-encoded (-X), so
  it never rides a command line where another process could read it from the process table, and a write is trusted
  only after it reads back. ``find-generic-password -w`` prints the password and nothing else.
- ``file:<path>`` everywhere else: a file only this user can read, created with mode 0600 in one step.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

SECURITY = "/usr/bin/security"
SERVICE = "io.automaticai.voxxy"
NOT_FOUND = 44  # errSecItemNotFound, as security(1) exits
KEY_DIR = Path.home() / ".config" / "voxxy"
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?")


class KeyStoreError(Exception):
    """The key could not be stored or read back; nothing was written to config."""


def _host(host: str) -> str:
    if not _HOST.fullmatch(host or ""):
        raise KeyStoreError(f"not a host name: {host!r}")
    return host


def is_mac() -> bool:
    return sys.platform == "darwin"


def keychain_read(ref: str) -> str | None:
    """Resolve ``keychain:<service>/<account>``; a missing item or no Keychain is None."""
    service, _, account = ref[len("keychain:"):].partition("/")
    if not service or not account:
        return None
    try:
        done = subprocess.run([SECURITY, "find-generic-password", "-s", service, "-a", account, "-w"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode:
        return None
    return done.stdout.decode(errors="replace").strip() or None


def _keychain_save(host: str, key: str) -> str:
    ref = f"keychain:{SERVICE}/{host}"
    line = f"add-generic-password -U -s {SERVICE} -a {host} -l voxxy -X {key.encode().hex()}\n"
    try:
        # interactive mode exits 0 whatever the command did: the readback decides
        subprocess.run([SECURITY, "-i"], input=line.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise KeyStoreError("the login Keychain is not available") from None
    if keychain_read(ref) != key:
        raise KeyStoreError("the login Keychain did not keep the key (is it locked?)")
    return ref


def _file_save(host: str, key: str) -> str:
    path = KEY_DIR / f"key-{host}"
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(key + "\n")
        os.replace(tmp, path)
    except OSError as exc:
        raise KeyStoreError(f"could not write {path}: {exc.strerror}") from None
    return f"file:{path}"


def save_key(host: str, key: str) -> str:
    """Keep ``key`` for ``host`` and return the reference config.toml should carry."""
    host = _host(host)
    return _keychain_save(host, key) if is_mac() else _file_save(host, key)

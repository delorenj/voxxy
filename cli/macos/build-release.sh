#!/usr/bin/env bash
# Build the macOS release of the Voxxy CLI for Homebrew: ONE tarball holding an architecture-specific wheelhouse
# (arm64/ and x86_64/) for Homebrew's python@3.13. The CLI wheel is the self-hosted edition, built by
# scripts/bundle/build.py from bundle/selfhost/manifest.toml, so it passes the same bundle check (no fleet voices,
# personas or clone flow). The formula (delorenj/homebrew-tap Formula/voxxy.rb) installs only these wheels into a
# private venv; `brew install` never reaches PyPI. Built on Linux: pip downloads the macOS wheels by platform tag.
#
#   cli/macos/build-release.sh [--output DIR]     -> DIR/voxxy-cli_<version>_macos.tar.gz and its .sha256
# Publish: gh release create v<version> --repo delorenj/voxxy-cli-releases <tarball>, then bump the formula.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="$REPO/dist"
if [ "${1:-}" = "--output" ]; then OUT="$2"; fi
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/cli/pyproject.toml" | head -1)"
[ -n "$VERSION" ] || { echo "cannot read the CLI version" >&2; exit 1; }
grep -q "^__version__ = \"$VERSION\"" "$REPO/cli/voxxy/__init__.py" || {
  echo "cli/pyproject.toml says $VERSION but voxxy/__init__.py disagrees" >&2; exit 1; }
NAME="voxxy-cli_${VERSION}_macos"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
PYBIN="${PYTHON:-python3}"

mkdir -p "$STAGE/$NAME/arm64" "$STAGE/$NAME/x86_64" "$OUT"
set +e
"$PYBIN" "$REPO/scripts/bundle/build.py" "$REPO/bundle/selfhost/manifest.toml" --out "$STAGE/bundle" >"$STAGE/build.log" 2>&1
rc=$?
set -e
if [ "$rc" -ne 0 ] && [ "$rc" -ne 2 ]; then cat "$STAGE/build.log" >&2; echo "bundle build/check failed ($rc)" >&2; exit 1; fi
WHEEL="$(ls "$STAGE"/bundle/*/cli/voxxy-"$VERSION"-*.whl)"
"$PYBIN" - "$WHEEL" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
src = z.read("voxxy/_bundle.py").decode()
assert "EDITION = 'self'" in src or 'EDITION = "self"' in src, "the wheel is not the self-hosted edition"
for gone in ("voxxy/commands/persona.py", "voxxy/commands/voice_clone.py", "voxxy/clone.py"):
    assert gone not in z.namelist(), gone
assert "voxxy/commands/clients.py" in z.namelist() and "voxxy/keystore.py" in z.namelist()
PY

download() {  # arch platform
  echo "==> wheels for $1 ($2)"
  "$PYBIN" -m pip download --disable-pip-version-check --only-binary=:all: --platform "$2" --implementation cp \
    --python-version 3.13 --abi cp313 --dest "$STAGE/$NAME/$1" --index-url https://pypi.org/simple "$WHEEL" >/dev/null
}
download arm64 macosx_11_0_arm64
download x86_64 macosx_11_0_x86_64

for arch in arm64 x86_64; do
  "$PYBIN" - "$STAGE/$NAME/$arch" "$VERSION" <<'PY'
import pathlib, sys
wheels = list(pathlib.Path(sys.argv[1]).glob("*.whl"))
have = {p.name.split("-")[0].lower() for p in wheels}
need = {"voxxy", "typer", "rich", "httpx", "pydantic", "pydantic_core", "tomli_w", "questionary", "pyyaml"}
missing = sorted(need - have)
assert not missing, f"{sys.argv[1]} is missing {missing}"
assert any(p.name.startswith(f"voxxy-{sys.argv[2]}-") for p in wheels), "no voxxy wheel at this version"
PY
done
echo "$VERSION" > "$STAGE/$NAME/VERSION"
tar -C "$STAGE" --sort=name --owner=0 --group=0 --numeric-owner --mtime='2026-01-01 00:00Z' -czf "$OUT/$NAME.tar.gz" "$NAME"
(cd "$OUT" && sha256sum "$NAME.tar.gz" | tee "$NAME.tar.gz.sha256")

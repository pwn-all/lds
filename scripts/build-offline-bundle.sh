#!/usr/bin/env bash
# Build an offline installation bundle: wheels for LDS and every dependency, the built web UI inside the
# LDS wheel, install.sh, systemd units and the helper config example.
#   scripts/build-offline-bundle.sh [OUT_DIR]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/dist}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
PY="${PYTHON:-python3}"
VERSION=$("$PY" -c "import tomllib;print(tomllib.load(open('$ROOT/pyproject.toml','rb'))['project']['version'])")
PYTAG=$("$PY" -c "import sys;print(f'cp{sys.version_info[0]}{sys.version_info[1]}')")
NAME="lds-$VERSION-offline-linux-x86_64-$PYTAG"
STAGE="$OUT/$NAME"
rm -rf "$STAGE" && mkdir -p "$STAGE/wheelhouse"

(cd "$ROOT/frontend" && npm ci --silent && npm run build)
"$PY" -m pip wheel --no-deps -w "$STAGE/wheelhouse" "$ROOT"
LDS_WHEEL="$(find "$STAGE/wheelhouse" -maxdepth 1 -name 'local_device_studio-*.whl' -print -quit)"
"$PY" -m pip download -d "$STAGE/wheelhouse" --only-binary=:all: "$LDS_WHEEL[tls,wasm,keyring]"
(cd "$STAGE/wheelhouse" && sha256sum ./*.whl > SHA256SUMS)

mkdir -p "$STAGE/sdk"
"$PY" -m pip wheel --no-deps -w "$STAGE/sdk" "$ROOT/sdk/python"
"$ROOT/frontend/node_modules/.bin/tsc" -p "$ROOT/sdk/node"
(cd "$ROOT/sdk/node" && npm pack --silent --pack-destination "$STAGE/sdk")
tar -C "$ROOT/sdk" --exclude=target -czf "$STAGE/sdk/lds-client-rust-$VERSION.tar.gz" rust
(cd "$STAGE/sdk" && sha256sum ./* > SHA256SUMS)

cp -r "$ROOT/packaging/systemd" "$ROOT/packaging/apparmor" "$ROOT/packaging/helper.toml.example" "$STAGE/"
cp "$ROOT/packaging/install.sh" "$STAGE/install.sh"
cp "$ROOT/README.md" "$ROOT/docs/INSTALL.md" "$ROOT/SECURITY.md" "$STAGE/"
tar -C "$OUT" -czf "$OUT/$NAME.tar.gz" "$NAME"
sha256sum "$OUT/$NAME.tar.gz" > "$OUT/$NAME.tar.gz.sha256"
echo "$OUT/$NAME.tar.gz"

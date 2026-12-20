#!/usr/bin/env bash
# Offline install of Local Device Studio from this bundle (no network access needed).
#   ./install.sh [PREFIX]          default PREFIX: ~/.local/share/lds-venv (as the user who will run LDS)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${1:-$HOME/.local/share/lds-venv}"
PY="${PYTHON:-python3}"
if [ "$(id -u)" = "0" ]; then
  echo "Run install.sh as the user who will run LDS (the server refuses to run as root)." >&2
  exit 1
fi
(cd "$HERE/wheelhouse" && sha256sum -c --quiet SHA256SUMS)
"$PY" -m venv "$PREFIX"
"$PREFIX/bin/pip" install --no-index --find-links "$HERE/wheelhouse" --quiet 'local-device-studio[tls]'
mkdir -p "$HOME/.config/systemd/user"
cp "$HERE/systemd/lds.service" "$HOME/.config/systemd/user/lds.service"
sed -i "s#%h/.local/share/lds-venv#$PREFIX#" "$HOME/.config/systemd/user/lds.service"
"$PREFIX/bin/lds" doctor || true
cat <<MSG

Installed into $PREFIX.
  Start now:           $PREFIX/bin/lds serve        (prints the first-run setup link)
  Start with systemd:  systemctl --user enable --now lds
Optional, as root, for OS isolation (network namespaces, WireGuard, OpenVPN) and v4l2loopback cameras:
  install -D -m 644 $HERE/helper.toml.example /etc/lds/helper.toml   # then set allowed_uids=[$(id -u)]
                                                                      # and runtime_python=$PREFIX/bin/python
  python3 -m venv /opt/lds/venv && /opt/lds/venv/bin/pip install --no-index --find-links $HERE/wheelhouse local-device-studio
  mkdir -p /etc/netns /etc/wireguard
  install -m 644 $HERE/systemd/lds-helper.service /etc/systemd/system/ && systemctl enable --now lds-helper
MSG

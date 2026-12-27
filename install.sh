#!/usr/bin/env bash
# Installs kickr-trainer on Debian/Ubuntu: system packages, a virtualenv,
# a `kickr-trainer` command in ~/.local/bin and a desktop menu entry.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"

if command -v apt-get >/dev/null; then
    PY=$(python3 -c 'import sys; print(f"python{sys.version_info.major}.{sys.version_info.minor}")')
    missing=()
    for p in "${PY}-venv" bluez libxcb-cursor0 libegl1; do
        dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
    done
    if ((${#missing[@]})); then
        sudo apt-get install -y "${missing[@]}"
    fi
fi
systemctl is-active --quiet bluetooth || sudo systemctl enable --now bluetooth || true

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[test]"

mkdir -p ~/.local/bin ~/.local/share/applications
ln -sf "$HERE/.venv/bin/kickr-trainer" ~/.local/bin/kickr-trainer
cat > ~/.local/share/applications/kickr-trainer.desktop <<DESK
[Desktop Entry]
Type=Application
Name=KICKR Trainer
Comment=Adaptive heart-rate trainer
Exec=$HERE/.venv/bin/kickr-trainer
Terminal=false
Categories=Sports;Utility;
DESK

.venv/bin/python -m pytest -q tests
echo
echo "Installed. Run:  kickr-trainer        (real devices)"
echo "           or:   kickr-trainer --sim --speed 10   (simulator, 10x speed)"

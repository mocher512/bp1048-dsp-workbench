#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

echo "[1/3] Tworzenie środowiska Python venv i instalacja hidapi..."
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "[2/3] Instalacja reguły udev (dostęp do USB HID bez sudo)..."
sudo cp "$DIR/linux/99-arylic-dsp.rules" /etc/udev/rules.d/99-arylic-dsp.rules
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "[3/3] Gotowe! Uruchom program poleceniem:"
echo "  $DIR/.venv/bin/python $DIR/run.py"

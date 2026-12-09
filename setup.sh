#!/usr/bin/env bash
# Run on the Pi once: creates the Python venv and the user service (no sudo needed).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

python3 -m venv --system-site-packages .venv
.venv/bin/pip install -q -r requirements.txt

if [ ! -f floorheat.env ]; then
  cp floorheat.env.example floorheat.env
  chmod 600 floorheat.env
  echo "Created $DIR/floorheat.env. Fill it in, then run this script again."
  exit 0
fi
chmod 600 floorheat.env
mkdir -p data

mkdir -p ~/.config/systemd/user
sed "s#@DIR@#$DIR#g" floorheat.service > ~/.config/systemd/user/floorheat.service
systemctl --user daemon-reload
systemctl --user enable --now floorheat
systemctl --user restart floorheat
echo "floorheat running on port 8080 of this Pi"

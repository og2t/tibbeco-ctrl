#!/usr/bin/env bash
# Run on the Mac: copies the app to the Pi (~/tibbeco-ctrl) and restarts the service.
set -euo pipefail

# The Pi's ssh host comes from $PI or a local, untracked .pi-host file.
PI="${PI:-$(cat "$(dirname "$0")/.pi-host" 2>/dev/null || true)}"
[ -n "$PI" ] || { echo "Set PI=<ssh host of your Pi> or put it in .pi-host" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"

# Refuse to ship a script that doesn't parse.
if command -v node >/dev/null; then node --check "$HERE/app/static/app.js"; fi
python3 -m py_compile "$HERE"/app/*.py

date '+%Y-%m-%d %H:%M' > "$HERE/app/BUILD"
rsync -a --exclude data/ --exclude .venv/ --exclude __pycache__/ --exclude tibbeco.env \
  --exclude deploy.sh --exclude tests/ --exclude docs/ --exclude .git/ --exclude .pi-host \
  --exclude Dockerfile --exclude compose.yaml --exclude .dockerignore --exclude .gitignore "$HERE/" "$PI:tibbeco-ctrl/"
ssh "$PI" 'cd ~/tibbeco-ctrl && if [ -e ~/.config/systemd/user/tibbeco.service ]; then
  .venv/bin/pip install -q -r requirements.txt && systemctl --user restart tibbeco && echo "tibbeco restarted."
else
  echo "Copied to ~/tibbeco-ctrl. First time? On the Pi run: bash ~/tibbeco-ctrl/setup.sh"
fi'

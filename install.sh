#!/usr/bin/env bash
# Installs or updates the Recipe Box server. Run from this folder:  sudo ./install.sh
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then echo "Run with sudo: sudo ./install.sh"; exit 1; fi
command -v python3 >/dev/null || { echo "python3 is missing: sudo apt install python3"; exit 1; }

PORT_DEFAULT=8790
# HTTPS port on your Tailscale address. The seed planner uses 8443; 8445 keeps them apart.
HTTPS_PORT=${HTTPS_PORT:-8445}

# Pillow: recipe photos from websites (often WebP or PNG) become JPEG, and receipt photos are cleaned up.
# Tesseract reads receipts; zbar reads barcodes on item photos. Skip with SKIP_READERS=1.
NEED=""
python3 -c 'import PIL' 2>/dev/null || NEED="$NEED python3-pil"
if [ "${SKIP_READERS:-0}" != "1" ]; then
  command -v tesseract >/dev/null || NEED="$NEED tesseract-ocr tesseract-ocr-eng"
  command -v zbarimg >/dev/null || NEED="$NEED zbar-tools"
fi
if [ -n "$NEED" ]; then
  echo "Installing:$NEED"
  apt-get update -qq >/dev/null; apt-get install -y $NEED >/dev/null || echo "Could not install some of:$NEED"
fi

id recipebox >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin recipebox

mkdir -p /opt/recipe-box/public /var/lib/recipe-box
cp server.py recipeparse.py groceries.py nextcloud.py indexer.py pantry.py /opt/recipe-box/
cp -r public/. /opt/recipe-box/public/
chown -R root:root /opt/recipe-box
chown recipebox:recipebox /var/lib/recipe-box
chmod 750 /var/lib/recipe-box

if [ ! -f /etc/recipe-box.env ]; then
  cat > /etc/recipe-box.env <<ENV
PORT=$PORT_DEFAULT

# Nextcloud: lets the app index a recipes folder and keep your Tasks.org grocery list in sync.
# Use an app password: Nextcloud > Settings > Security > Devices & sessions > Create new app password.
NEXTCLOUD_URL=
NEXTCLOUD_USER=
NEXTCLOUD_PASSWORD=
# 1 = accept a self-signed Nextcloud certificate (only for a Nextcloud on your own network)
NEXTCLOUD_INSECURE=0

# Optional: a different CalDAV server for the grocery list (for example Tasks.org's own cloud sync).
CALDAV_URL=
CALDAV_USER=
CALDAV_PASSWORD=
ENV
  chmod 600 /etc/recipe-box.env
fi
if ! grep -q '^VISION_MODEL=' /etc/recipe-box.env; then
  cat >> /etc/recipe-box.env <<ENV

# Pantry: receipts are read with Tesseract on this server. For better receipt reading (store
# abbreviations, crumpled paper), add a local vision model (needs Ollama: https://ollama.com),
# e.g. VISION_MODEL=qwen2.5vl:7b — the same model the seed planner can use — or an Anthropic API key.
VISION_MODEL=
OLLAMA_URL=http://127.0.0.1:11434
ANTHROPIC_API_KEY=
CLAUDE_MODEL=claude-sonnet-5-5
ENV
fi
PORT=$(grep -E '^PORT=' /etc/recipe-box.env | cut -d= -f2)
PORT=${PORT:-$PORT_DEFAULT}

if command -v ss >/dev/null && ss -ltnp 2>/dev/null | grep -q "127.0.0.1:$PORT " && ! ss -ltnp 2>/dev/null | grep "127.0.0.1:$PORT " | grep -q python3; then
  echo "Port $PORT is already used by another program. Set a different PORT= in /etc/recipe-box.env and run this again."; exit 1
fi

cp recipe-box.service /etc/systemd/system/recipe-box.service
systemctl daemon-reload
systemctl enable recipe-box >/dev/null
systemctl restart recipe-box
for i in 1 2 3 4 5; do curl -fsS "http://127.0.0.1:$PORT/api/state" >/dev/null 2>&1 && break; sleep 1; done
if ! curl -fsS "http://127.0.0.1:$PORT/api/state" >/dev/null; then
  echo "The server did not start. See: journalctl -u recipe-box -n 30"; exit 1
fi

if command -v tailscale >/dev/null; then
  if tailscale serve status 2>/dev/null | grep -q ":$HTTPS_PORT" && ! tailscale serve status 2>/dev/null | grep -A3 ":$HTTPS_PORT" | grep -q "127.0.0.1:$PORT"; then
    echo "Tailscale already serves something else on port $HTTPS_PORT. Run again with another port, e.g.:  sudo HTTPS_PORT=8446 ./install.sh"; exit 1
  fi
  tailscale serve --bg --https="$HTTPS_PORT" "$PORT"
  NAME=$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)
  echo
  echo "Recipe Box is running."
  [ -n "$NAME" ] && echo "Open on your phone and PC:  https://$NAME$([ "$HTTPS_PORT" = 443 ] || echo ":$HTTPS_PORT")" || echo "Run 'tailscale serve status' to see the address."
else
  echo "Server running on 127.0.0.1:$PORT, but Tailscale isn't installed, so other devices can't reach it yet."
fi
echo "Database: /var/lib/recipe-box/recipes.db   Photos: /var/lib/recipe-box/photos/"
VM=$(grep '^VISION_MODEL=' /etc/recipe-box.env | cut -d= -f2)
echo "Receipt reading: $(command -v tesseract >/dev/null && echo 'Tesseract ready' || echo 'Tesseract missing')${VM:+, plus vision model $VM}.  Barcodes: $(command -v zbarimg >/dev/null && echo ready || echo 'zbar missing')"
if grep -q '^NEXTCLOUD_PASSWORD=.\+' /etc/recipe-box.env; then
  echo "Nextcloud: details found. Test the grocery list connection with:"
  echo "  sudo bash -c 'set -a; . /etc/recipe-box.env; RECIPE_DB=/tmp/rb-test.db python3 /opt/recipe-box/server.py --lists'"
else
  echo "Nextcloud: not set up yet. To index a recipes folder and sync the grocery list with Tasks.org,"
  echo "  sudo nano /etc/recipe-box.env    then    sudo systemctl restart recipe-box"
fi

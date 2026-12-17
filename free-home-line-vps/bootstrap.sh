#!/usr/bin/env bash
# free-home-line on VPS — one-time bootstrap, idempotent.
# Run as root on the VPS:  bash bootstrap.sh
# Installs to /opt/free-home-line, isolated from chan-monitor (/opt/chan-monitor).
# Secrets: URnetwork API key is prompted here on the VPS terminal and stored
# only in /opt/free-home-line/scripts/creds.json (chmod 600). Never commit it.
set -euo pipefail

APP=/opt/free-home-line
UPSTREAM=https://github.com/Jonnyhlkw/free-home-line
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" = "0" ] || { echo "run as root"; exit 1; }
command -v git >/dev/null || { apt-get update && apt-get install -y git; }
command -v python3 >/dev/null || { apt-get update && apt-get install -y python3; }
command -v curl >/dev/null || { apt-get update && apt-get install -y curl; }

if [ -d "$APP/.git" ]; then
  echo "== updating $APP =="
  git -C "$APP" pull --ff-only || echo "pull skipped (local patch present is fine)"
else
  echo "== cloning upstream to $APP =="
  git clone --depth 1 "$UPSTREAM" "$APP"
fi

echo "== applying curl api() patch =="
python3 "$HERE/patch_screen.py" "$APP/scripts/screen.py"

echo "== setup (sing-box) =="
(cd "$APP" && bash setup.sh)

CREDS="$APP/scripts/creds.json"
if [ -f "$CREDS" ]; then
  echo "creds.json already exists, keeping it"
else
  echo
  echo "Paste your URnetwork API key (urn_...). Input is hidden."
  echo "Get it from ur.io -> account -> API keys, or reuse the existing key."
  read -rsp "UR API key: " UR_KEY; echo
  [ -n "$UR_KEY" ] || { echo "empty key, abort"; exit 1; }
  UR_KEY="$UR_KEY" python3 - <<'PY'
import json, os
path = "/opt/free-home-line/scripts/creds.json"
with open(path, "w") as f:
    json.dump({"urn_key": os.environ["UR_KEY"], "network_name": "main"}, f, indent=2)
os.chmod(path, 0o600)
print("creds.json written (600)")
PY
  unset UR_KEY
fi

echo "== installing systemd units =="
cat > /etc/systemd/system/fhl-screen.service <<'UNIT'
[Unit]
Description=free-home-line US residential screening (enum+screen+finalize)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=/opt/free-home-line/scripts
Environment=SINGBOX_BIN=/opt/free-home-line/bin/sing-box
ExecStart=/bin/bash -c "python3 screen.py enum && python3 screen.py screen && python3 screen.py finalize"
TimeoutStartSec=infinity
Nice=10
CPUQuota=50%
MemoryMax=512M

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/fhl-patrol.service <<'UNIT'
[Unit]
Description=free-home-line exit health patrol
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=/opt/free-home-line/scripts
Environment=SINGBOX_BIN=/opt/free-home-line/bin/sing-box
ExecStart=/usr/bin/python3 health.py
TimeoutStartSec=2h
Nice=10
CPUQuota=50%
MemoryMax=512M
UNIT

cat > /etc/systemd/system/fhl-patrol.timer <<'UNIT'
[Unit]
Description=Run free-home-line patrol every 30 minutes

[Timer]
OnBootSec=10min
OnUnitActiveSec=30min
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now fhl-patrol.timer

if systemctl is-active --quiet fhl-screen.service; then
  echo "screening already running"
else
  echo "== starting screening in background (enum -> screen -> finalize) =="
  systemctl start --no-block fhl-screen.service
fi

echo
echo "Done. Screening runs in background; it can take a while"
echo "(up to 90 candidates, plus a 10-minute stability wait in finalize)."
echo "Watch progress:  journalctl -fu fhl-screen"
echo "Check status:    bash $HERE/status.sh"
echo "Patrol timer:    systemctl list-timers fhl-patrol.timer"

#!/usr/bin/env bash
# free-home-line status on VPS. Prints no credentials.
set -uo pipefail
APP=/opt/free-home-line

echo "== services =="
systemctl --no-pager --lines=0 status fhl-screen.service fhl-patrol.timer 2>/dev/null | grep -E "●|Active:" || true
systemctl list-timers --no-pager fhl-patrol.timer 2>/dev/null | head -4

echo
echo "== last screening log lines =="
tail -5 "$APP/scripts/screen-log.jsonl" 2>/dev/null || echo "no log yet"

echo
echo "== winner (if finalized) =="
python3 - <<'PY'
import json, os
p = "/opt/free-home-line/scripts/creds.json"
try:
    w = json.load(open(p)).get("winner")
except Exception as e:
    print("creds unreadable:", e); raise SystemExit
if not w:
    print("no winner yet (screening not finished or no candidate passed)")
else:
    info = w.get("ip_api") or {}
    ipd = w.get("ippure") or {}
    print("exit_ip:", w.get("exit_ip"))
    print("city/isp:", info.get("city"), "/", info.get("isp"))
    print("hosting/proxy:", info.get("hosting"), "/", info.get("proxy"))
    print("ippure fraud/residential:", ipd.get("fraud_score"), "/", ipd.get("is_residential"))
    print("speed:", w.get("speed"))
    print("finalized_at:", w.get("finalized_at"))
PY

echo
echo "== client configs =="
ls -la "$APP/scripts/out/" 2>/dev/null || echo "none yet"

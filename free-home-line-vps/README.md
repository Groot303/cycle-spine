# free-home-line on VPS

Runs Jonnyhlkw/free-home-line (URnetwork residential exit screening + patrol)
on the Alibaba VPS instead of Muse's VM, where non-standard TCP egress is
blocked by the runtime gate.

## Layout / isolation

- App: `/opt/free-home-line` (upstream clone, own directory)
- chan-monitor stays untouched in `/opt/chan-monitor`
- Units: `fhl-screen.service` (one-shot enum+screen+finalize),
  `fhl-patrol.service` + `fhl-patrol.timer` (every 30 min)
- Resource caps: Nice=10, CPUQuota=50%, MemoryMax=512M
- Secret: URnetwork API key only in
  `/opt/free-home-line/scripts/creds.json` (600), prompted on the VPS
  terminal during bootstrap. Never commit creds or `scripts/out/` configs
  (they contain proxy tokens).

## Bootstrap (one time, on the VPS as root)

```bash
cd /opt/chan-monitor && git pull --ff-only && bash free-home-line-vps/bootstrap.sh
```

It clones upstream, applies `patch_screen.py` (curl-based api()),
installs sing-box via upstream `setup.sh`, prompts for the UR API key,
installs systemd units, starts screening in the background and enables
the 30-minute patrol timer.

## Watch / check

```bash
journalctl -fu fhl-screen
bash /opt/chan-monitor/free-home-line-vps/status.sh
```

Screening can take a while: up to 90 candidates, each with proxy
creation throttling and egress tests, plus a 10-minute stability wait
in finalize. Winner + FlClash config land in
`/opt/free-home-line/scripts/out/`; patrol rewrites the config when the
exit drifts or fails over.

## Stage 2 (after first winner)

Relay entry (VLESS-over-WS on this VPS behind Caddy) and multi-country
accounts are deliberately not in bootstrap. Decide after the first US
line's purity/speed/stability data comes back.

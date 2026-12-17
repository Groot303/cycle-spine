#!/usr/bin/env python3
"""Patch free-home-line screen.py api() to use curl instead of urllib.

Reason: urllib large responses were truncated by a forward proxy in the
environment where this was first tested (IncompleteRead). curl returns
complete bodies and behaves the same on a direct VPS connection.
Idempotent: exits cleanly if already patched.
"""
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "screen.py"
src = open(path).read()

if "Local patch" in src:
    print("already patched")
    sys.exit(0)

old = '''def api(path, body=None, token=None, method="POST"):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return {"_http": e.code, **json.loads(e.read().decode())}
        except Exception:
            return {"_http": e.code, "_raw": "unparseable"}'''

new = '''def api(path, body=None, token=None, method="POST"):
    # Local patch: urllib responses can be truncated by forward proxies
    # (IncompleteRead on large payloads); curl returns complete bodies.
    cmd = ["curl", "-s", "-m", "60", "-X", method,
           "-H", "Content-Type: application/json",
           "-w", "\\n%{http_code}"]
    if token:
        cmd += ["-H", "Authorization: Bearer " + token]
    if body is not None:
        cmd += ["-d", json.dumps(body)]
    cmd.append(BASE + path)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
    text, _, code = out.stdout.rpartition("\\n")
    try:
        data = json.loads(text) if text else {}
    except Exception:
        return {"_http": int(code or 0), "_raw": "unparseable"}
    if code and int(code) >= 400:
        return {"_http": int(code), **(data if isinstance(data, dict) else {"data": data})}
    return data'''

assert old in src, "api() block not found; upstream changed, patch manually"
open(path, "w").write(src.replace(old, new))
print("patched", path)

"""Lightweight official Hithink real-time A-share data client.

Features:
- Loads ``HITHINK_FINANCE_API_KEY`` from environment first, then ``~/.config/cycle-spine/hithink.env``.
- Degrades gracefully to ``None`` when no key is configured or when network/API calls fail,
  so offline environments and CI are never broken.
- Never logs or surfaces credential strings.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cn_hithink_data import BASE_URL, load_api_key, strip_code

DEFAULT_TIMEOUT = 8.0
_CACHE_TTL_SECONDS = 300.0
_NEGATIVE_CACHE_TTL_SECONDS = 45.0
_CACHE: dict[str, tuple[float, float, Any]] = {}


def normalize_thscode(code: str) -> str:
    """Normalize a 6-digit or prefixed A-share ticker into Hithink ``XXXXXX.EX`` format."""
    raw = (code or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        ticker, _, exch = raw.partition(".")
        if exch in ("SH", "SZ", "BJ") and len(ticker) == 6 and ticker.isdigit():
            return f"{ticker}.{exch}"
        if ticker in ("SH", "SZ", "BJ") and len(exch) == 6 and exch.isdigit():
            return f"{exch}.{ticker}"
    if raw.startswith(("SH", "SZ", "BJ")) and len(raw) == 8 and raw[2:].isdigit():
        return f"{raw[2:]}.{raw[:2]}"
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 6:
        return raw
    if digits.startswith(("8", "4", "92")):
        return f"{digits}.BJ"
    if digits.startswith(("6", "5")):
        return f"{digits}.SH"
    return f"{digits}.SZ"


def _request_json(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str | None = None,
    env_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Perform a single authenticated GET request to Hithink API; return ``data`` or ``None``."""
    if opener is None and os.environ.get("HITHINK_DISABLE_LIVE", "").strip() in ("1", "true", "yes"):
        return None
    try:
        key = api_key if api_key is not None else load_api_key(env_path)
    except Exception:
        return None
    if not key:
        return None
    query = ""
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean:
            query = "?" + urlencode(clean)
    url = f"{BASE_URL}{path}{query}"
    req = Request(url, headers={"X-api-key": key, "Accept": "application/json"})
    fetch = opener or urlopen
    try:
        with fetch(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("code") != 0:
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def fetch_auction_snapshot(
    codes: list[str] | tuple[str, ...] | str,
    stage: str = "final",
    *,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str | None = None,
    env_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Fetch 09:25 official A-share call auction snapshot (``stage``: ``live`` or ``final``)."""
    if stage not in ("live", "final"):
        raise ValueError("stage must be 'live' or 'final'")
    raw_list = [codes] if isinstance(codes, str) else list(codes)
    normalized: list[str] = []
    seen: set[str] = set()
    for c in raw_list:
        ths = normalize_thscode(c)
        if ths and ths not in seen:
            seen.add(ths)
            normalized.append(ths)
    if not normalized:
        return None

    # API supports up to 100 thscodes per request; batch transparently if more are requested.
    items: list[dict[str, Any]] = []
    meta: dict[str, Any] | None = None
    for i in range(0, len(normalized), 100):
        chunk = normalized[i : i + 100]
        data = _request_json(
            "/api/a-share/auction/snapshot",
            {"thscodes": ",".join(chunk), "stage": stage},
            timeout=timeout,
            api_key=api_key,
            env_path=env_path,
            opener=opener,
        )
        if data is None:
            return None
        if meta is None:
            meta = {
                "timestamp": data.get("timestamp"),
                "auction_phase": data.get("auction_phase", stage),
                "data_status": data.get("data_status"),
            }
        chunk_items = data.get("item")
        if isinstance(chunk_items, list):
            items.extend(chunk_items)

    return {
        **(meta or {"timestamp": None, "auction_phase": stage, "data_status": None}),
        "total": len(items),
        "item": items,
    }


def fetch_abnormal_monitor_list(
    state: str = "current",
    page: int = 1,
    size: int = 30,
    *,
    fetch_all: bool = True,
    max_pages: int = 10,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str | None = None,
    env_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Fetch official severe-abnormal / focus-monitoring stock list."""
    if state not in ("current", "history"):
        raise ValueError("state must be 'current' or 'history'")
    page_size = max(1, min(30, int(size)))
    cur_page = max(1, int(page))
    items: list[dict[str, Any]] = []
    total: int | None = None

    for _ in range(max(1, max_pages)):
        data = _request_json(
            "/api/a-share/special-data/abnormal-monitor-list",
            {"state": state, "page": cur_page, "size": page_size},
            timeout=timeout,
            api_key=api_key,
            env_path=env_path,
            opener=opener,
        )
        if data is None:
            return None
        raw_items = data.get("item")
        if isinstance(raw_items, list):
            for rec in raw_items:
                if not isinstance(rec, dict):
                    continue
                ths = rec.get("thscode") or ""
                mtype = rec.get("monitor_type")
                label = rec.get("monitor_label") or ("严重异动" if mtype in (1, 2) else "重点监控")
                items.append(
                    {
                        "thscode": ths or None,
                        "code": strip_code(ths) if ths else None,
                        "name": rec.get("name"),
                        "start_date_ms": rec.get("start_date_ms"),
                        "end_date_ms": rec.get("end_date_ms"),
                        "monitor_type": mtype,
                        "monitor_label": label,
                    }
                )
        pagination = data.get("pagination") or {}
        if pagination.get("total") is not None:
            total = int(pagination["total"])
        if not fetch_all or not pagination.get("has_next"):
            break
        cur_page += 1

    by_code: dict[str, dict[str, Any]] = {}
    for rec in items:
        code = rec.get("code")
        if not code:
            continue
        # Prefer severe abnormal (type 1/2) if a stock appears in multiple active records.
        existing = by_code.get(code)
        if existing is None or (rec.get("monitor_type") in (1, 2) and existing.get("monitor_type") not in (1, 2)):
            by_code[code] = rec

    return {
        "state": state,
        "total": total if total is not None else len(items),
        "items": items,
        "by_code": by_code,
    }


def fetch_limit_up_statistics(
    date: str | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str | None = None,
    env_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Fetch official seal rate, broken count, and exact consecutive-board promotion stats."""
    params = {"date": date} if date else None
    return _request_json(
        "/api/a-share/special-data/limit-up-statistics",
        params,
        timeout=timeout,
        api_key=api_key,
        env_path=env_path,
        opener=opener,
    )


def fetch_limit_up_ladder(
    *,
    timeout: float = DEFAULT_TIMEOUT,
    api_key: str | None = None,
    env_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Fetch official trailing 30-session consecutive limit-up ladder matrix."""
    return _request_json(
        "/api/a-share/special-data/limit-up-ladder",
        None,
        timeout=timeout,
        api_key=api_key,
        env_path=env_path,
        opener=opener,
    )


def cached_call(
    key: str,
    fn: Callable[[], Any],
    ttl: float = _CACHE_TTL_SECONDS,
    negative_ttl: float = _NEGATIVE_CACHE_TTL_SECONDS,
) -> Any:
    """In-memory TTL cache with short negative caching for failed/``None`` calls."""
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and (now - hit[0]) < hit[1]:
        return hit[2]
    val = fn()
    entry_ttl = ttl if val is not None else max(0.0, negative_ttl)
    if entry_ttl > 0:
        _CACHE[key] = (now, entry_ttl, val)
    return val


def clear_cache() -> None:
    """Clear in-memory response cache (useful for tests)."""
    _CACHE.clear()

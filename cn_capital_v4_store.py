"""Rate-limited, resumable local cache store for Hithink v4 capital behavior & catalyst data.

Datasets persisted to ``~/.cache/cycle-spine-hithink/v4_capital/capital_v4.sqlite``:
1. Official 09:25 call auction opportunities (pages 1-2 per trading day)
2. Historical Dragon-Tiger list (institutional ``org`` + hot-money ``hot_money`` boards)
3. Historical daily top-30 Hithink hot-stock rankings (crowd-congestion contrarian proxy)
4. Official daily limit-up statistics (seal rate, broken boards, exact consecutive-board ladder)
5. Official anomaly analysis & policy/industry catalyst keywords (A_SHARES only)

Security & quota discipline:
- Credentials are read strictly from ``HITHINK_FINANCE_API_KEY`` or ``~/.config/cycle-spine/hithink.env``.
- API keys are never written to SQLite, logs, exceptions, or repository files.
- Concurrency is capped at <= 2 with a global rate limiter (~4.5-5.0 req/s, well under 10 QPS).
- Exponential backoff on 429/4001/5xxx; graceful stop on daily quota exhaustion with full checkpointing.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date as Date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from cn_hithink_client import normalize_thscode
from cn_hithink_data import BASE_URL, CACHE_DIR, load_api_key

V4_CACHE_DIR = CACHE_DIR / "v4_capital"
DEFAULT_DB_PATH = V4_CACHE_DIR / "capital_v4.sqlite"
CST = timezone(timedelta(hours=8))

# Default 1-year study bounds requested by Item 49.
TARGET_START_DATE = "2025-12-18"
TARGET_END_DATE = "2026-12-17"


class QuotaExhaustedError(RuntimeError):
    """Raised when Hithink daily API quota is reached so fetching can stop cleanly."""


class _RateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(self, min_interval: float = 0.20):
        self._min_interval = max(0.0, float(min_interval))
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def acquire(self) -> None:
        if self._min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_ts)
            if wait > 0:
                time.sleep(wait)
            self._last_ts = time.monotonic()


def ts_ms_to_cst_date_time(ts_ms: int | float | None) -> tuple[str | None, str | None]:
    """Convert epoch milliseconds to ``(YYYY-MM-DD, HH:MM:SS)`` in Asia/Shanghai (+08:00)."""
    if ts_ms is None:
        return None, None
    try:
        dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=CST)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return None, None


def parse_anomaly_link(link_url: str | None) -> tuple[str | None, str | None, str | None]:
    """Extract ``(thscode, ticker, link_date)`` from a Hithink anomaly ``link_url``."""
    if not link_url:
        return None, None, None
    parsed = urlparse(link_url)
    qs = parse_qs(parsed.query)
    raw_code = (qs.get("thsHqCode") or [None])[0]
    link_date = (qs.get("date") or [None])[0]
    market_id = (qs.get("marketId") or [None])[0]
    if not raw_code:
        return None, None, link_date
    digits = "".join(ch for ch in str(raw_code) if ch.isdigit())
    if len(digits) != 6:
        return None, None, link_date
    if market_id == "17":
        thscode = f"{digits}.SH"
    elif market_id == "33":
        thscode = f"{digits}.SZ"
    elif market_id in ("151", "48"):
        thscode = f"{digits}.BJ"
    else:
        thscode = normalize_thscode(digits)
    return thscode, digits, link_date


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def init_store(db_path: Path | None = None) -> Path:
    """Initialize SQLite schema for the v4 capital store and return the resolved path."""
    path = db_path or DEFAULT_DB_PATH
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30.0)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA synchronous=NORMAL;")
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fetch_log (
                dataset TEXT NOT NULL,
                key TEXT NOT NULL,
                status TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                row_count INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                PRIMARY KEY (dataset, key)
            );

            CREATE TABLE IF NOT EXISTS auction_opps (
                trade_date TEXT NOT NULL,
                page INTEGER NOT NULL,
                seq INTEGER NOT NULL,
                thscode TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT,
                warn_type TEXT NOT NULL,
                warn_name TEXT,
                warn_timestamp INTEGER NOT NULL DEFAULT 0,
                warn_hhmmss TEXT,
                bid_price REAL,
                bid_change_ratio REAL,
                bid_amount REAL,
                previous_amount REAL,
                bid_volume REAL,
                previous_volume REAL,
                grade TEXT,
                related_block TEXT,
                PRIMARY KEY (trade_date, thscode, warn_type, warn_timestamp)
            );
            CREATE INDEX IF NOT EXISTS idx_auction_date ON auction_opps(trade_date);

            CREATE TABLE IF NOT EXISTS lhb_org (
                trade_date TEXT NOT NULL,
                thscode TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT,
                change_pct REAL,
                net_value REAL,
                net_rate REAL,
                buy_value REAL,
                sell_value REAL,
                org_net_value REAL,
                org_net_rate REAL,
                org_buy_num INTEGER,
                org_sell_num INTEGER,
                hot_money_net_value REAL,
                hot_rank INTEGER,
                range_days INTEGER NOT NULL DEFAULT 1,
                concepts_json TEXT,
                PRIMARY KEY (trade_date, thscode, range_days)
            );
            CREATE INDEX IF NOT EXISTS idx_lhb_org_date ON lhb_org(trade_date);

            CREATE TABLE IF NOT EXISTS lhb_hot (
                trade_date TEXT NOT NULL,
                seat_name TEXT NOT NULL,
                seat_buying REAL,
                thscode TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT,
                change_pct REAL,
                amount REAL,
                net_value REAL,
                net_rate REAL,
                buy_value REAL,
                sell_value REAL,
                hot_money_net_value REAL,
                hot_money_net_rate REAL,
                seat_net_value REAL,
                seat_net_rate REAL,
                hot_rank INTEGER,
                range_days INTEGER NOT NULL DEFAULT 1,
                concepts_json TEXT,
                PRIMARY KEY (trade_date, seat_name, thscode, range_days)
            );
            CREATE INDEX IF NOT EXISTS idx_lhb_hot_date ON lhb_hot(trade_date);

            CREATE TABLE IF NOT EXISTS hot_stocks (
                trade_date TEXT NOT NULL,
                rank INTEGER NOT NULL,
                thscode TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT,
                PRIMARY KEY (trade_date, rank)
            );
            CREATE INDEX IF NOT EXISTS idx_hot_date ON hot_stocks(trade_date);

            CREATE TABLE IF NOT EXISTS limit_up_stats (
                trade_date TEXT PRIMARY KEY,
                seal_rate REAL,
                open_stock_count INTEGER,
                limit_up_stock_count INTEGER,
                touched_limit_up_stock_count INTEGER,
                page_boards_json TEXT,
                exact_boards_json TEXT
            );

            CREATE TABLE IF NOT EXISTS anomaly_events (
                analysis_id TEXT PRIMARY KEY,
                trade_date TEXT NOT NULL,
                thscode TEXT NOT NULL,
                ticker TEXT NOT NULL,
                tag_code TEXT,
                tag_name TEXT,
                keywords_json TEXT NOT NULL,
                create_time INTEGER,
                last_anomaly_time INTEGER,
                first_publish_time INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_anomaly_date ON anomaly_events(trade_date);
            """
        )
        con.commit()
    finally:
        con.close()
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _is_quota_message(code: Any, msg: str) -> bool:
    low = (msg or "").lower()
    if any(tok in low for tok in ("quota", "daily limit", "exceeded", "额度", "上限", "次数用完", "配额")):
        return True
    if code in (4002, 4003, 4029):
        return True
    return False


def _is_retryable_code(code: Any) -> bool:
    if code in (4001, 429):
        return True
    if isinstance(code, int) and 5000 <= code < 6000:
        return True
    return False


class HithinkV4Client:
    """Rate-limited Hithink REST client with exponential backoff & quota guard."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        env_path: Path | None = None,
        min_interval: float = 0.20,
        timeout: float = 20.0,
        max_retries: int = 4,
        opener: Callable[..., Any] | None = None,
    ):
        self._key = api_key if api_key is not None else load_api_key(env_path)
        self._limiter = _RateLimiter(min_interval)
        self._timeout = timeout
        self._max_retries = max(1, int(max_retries))
        self._opener = opener or urlopen
        self._stats_lock = threading.Lock()
        self.request_count = 0
        self.retry_count = 0
        self.quota_hit = False

    def get(self, path: str, params: dict[str, Any] | None = None) -> tuple[int, str, dict[str, Any] | None]:
        """Execute a GET request and return ``(code, message, data)``."""
        if not self._key:
            raise RuntimeError("Missing HITHINK_FINANCE_API_KEY")
        query = ""
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                query = "?" + urlencode(clean)
        url = f"{BASE_URL}{path}{query}"

        last_err = ""
        for attempt in range(self._max_retries):
            self._limiter.acquire()
            req = Request(url, headers={"X-api-key": self._key, "Accept": "application/json"})
            with self._stats_lock:
                self.request_count += 1
            try:
                with self._opener(req, timeout=self._timeout) as resp:
                    status = getattr(resp, "status", 200)
                    raw = resp.read().decode("utf-8")
                if status == 429 or status >= 500:
                    last_err = f"HTTP {status}"
                    if attempt + 1 < self._max_retries:
                        with self._stats_lock:
                            self.retry_count += 1
                        time.sleep(min(16.0, 2.0 ** (attempt + 1)))
                        continue
                    if status == 429:
                        self.quota_hit = True
                        raise QuotaExhaustedError("HTTP 429 rate/quota limit reached")
                    return status, last_err, None
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    return -1, "invalid_json_object", None
                code = payload.get("code", -1)
                msg = str(payload.get("message") or payload.get("msg") or "")
                if code == 0:
                    data = payload.get("data")
                    return 0, msg, data if isinstance(data, dict) else None
                if _is_quota_message(code, msg):
                    self.quota_hit = True
                    raise QuotaExhaustedError(f"API quota reached (code={code})")
                if _is_retryable_code(code):
                    last_err = f"code={code} {msg}"
                    # 5xxx (e.g. 5003 Data source unavailable) may be a single missing upstream date;
                    # retry briefly, then return non-zero without aborting the entire batch.
                    is_server_5xxx = isinstance(code, int) and 5000 <= code < 6000
                    max_try = min(2, self._max_retries) if is_server_5xxx else self._max_retries
                    if attempt + 1 < max_try:
                        with self._stats_lock:
                            self.retry_count += 1
                        time.sleep(min(16.0, 2.0 ** (attempt + 1)))
                        continue
                    if is_server_5xxx:
                        return int(code), msg, None
                    self.quota_hit = True
                    raise QuotaExhaustedError(f"Repeated rate limit (code={code})")
                return int(code) if isinstance(code, int) else -1, msg, None
            except QuotaExhaustedError:
                raise
            except HTTPError as exc:
                status = exc.code
                last_err = f"HTTP {status}"
                if status in (429, 500, 502, 503, 504) and attempt + 1 < self._max_retries:
                    with self._stats_lock:
                        self.retry_count += 1
                    time.sleep(min(16.0, 2.0 ** (attempt + 1)))
                    continue
                if status == 429:
                    self.quota_hit = True
                    raise QuotaExhaustedError("HTTP 429 exhausted") from None
                return status, last_err, None
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_err = f"{type(exc).__name__}"
                if attempt + 1 < self._max_retries:
                    with self._stats_lock:
                        self.retry_count += 1
                    time.sleep(min(12.0, 1.5 * (2 ** attempt)))
                    continue
                return -1, last_err, None
        return -1, last_err or "unknown_error", None


def _now_iso() -> str:
    return datetime.now(tz=CST).isoformat(timespec="seconds")


def _completed_keys(con: sqlite3.Connection, dataset: str) -> set[str]:
    rows = con.execute(
        "SELECT key FROM fetch_log WHERE dataset=? AND status IN ('ok', 'out_of_range')",
        (dataset,),
    ).fetchall()
    return {r[0] for r in rows}


def _record_log(
    con: sqlite3.Connection,
    dataset: str,
    key: str,
    status: str,
    row_count: int = 0,
    error: str | None = None,
) -> None:
    con.execute(
        """
        INSERT INTO fetch_log(dataset, key, status, fetched_at, row_count, error)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(dataset, key) DO UPDATE SET
            status=excluded.status,
            fetched_at=excluded.fetched_at,
            row_count=excluded.row_count,
            error=excluded.error
        """,
        (dataset, key, status, _now_iso(), int(row_count), error),
    )


def _set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute(
        """
        INSERT INTO meta(key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """,
        (key, json.dumps(value, ensure_ascii=False)),
    )


def _insert_auction_rows(con: sqlite3.Connection, trade_date: str, page: int, items: list[dict[str, Any]]) -> int:
    rows = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        ths = normalize_thscode(str(it.get("thscode") or it.get("ticker") or ""))
        if not ths:
            continue
        ticker = str(it.get("ticker") or ths.split(".", 1)[0])
        warn_type = str(it.get("warn_type") or "")
        warn_ts = _safe_int(it.get("warn_timestamp")) or 0
        _, warn_hhmmss = ts_ms_to_cst_date_time(warn_ts if warn_ts > 0 else None)
        rel = it.get("related_block")
        rel_str = json.dumps(rel, ensure_ascii=False) if isinstance(rel, (dict, list)) else (str(rel) if rel else None)
        rows.append(
            (
                trade_date,
                int(page),
                idx,
                ths,
                ticker,
                it.get("name"),
                warn_type,
                it.get("warn_name"),
                warn_ts,
                warn_hhmmss,
                _safe_float(it.get("bid_price")),
                _safe_float(it.get("bid_change_ratio")),
                _safe_float(it.get("bid_amount")),
                _safe_float(it.get("previous_amount")),
                _safe_float(it.get("bid_volume")),
                _safe_float(it.get("previous_volume")),
                str(it.get("grade")) if it.get("grade") is not None else None,
                rel_str,
            )
        )
    if rows:
        con.executemany(
            """
            INSERT OR REPLACE INTO auction_opps (
                trade_date, page, seq, thscode, ticker, name, warn_type, warn_name,
                warn_timestamp, warn_hhmmss, bid_price, bid_change_ratio, bid_amount,
                previous_amount, bid_volume, previous_volume, grade, related_block
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def _insert_lhb_org_rows(con: sqlite3.Connection, trade_date: str, items: list[dict[str, Any]]) -> int:
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ths = normalize_thscode(str(it.get("thscode") or it.get("ticker") or ""))
        if not ths:
            continue
        ticker = str(it.get("ticker") or ths.split(".", 1)[0])
        concepts = [
            c.get("name") for c in (it.get("concept_list") or [])
            if isinstance(c, dict) and c.get("name")
        ]
        rows.append(
            (
                trade_date,
                ths,
                ticker,
                it.get("name"),
                _safe_float(it.get("change")),
                _safe_float(it.get("net_value")),
                _safe_float(it.get("net_rate")),
                _safe_float(it.get("buy_value")),
                _safe_float(it.get("sell_value")),
                _safe_float(it.get("org_net_value")),
                _safe_float(it.get("org_net_rate")),
                _safe_int(it.get("org_buy_num")),
                _safe_int(it.get("org_sell_num")),
                _safe_float(it.get("hot_money_net_value")),
                _safe_int(it.get("hot_rank")),
                _safe_int(it.get("range_days")) or 1,
                json.dumps(concepts, ensure_ascii=False),
            )
        )
    if rows:
        con.executemany(
            """
            INSERT OR REPLACE INTO lhb_org (
                trade_date, thscode, ticker, name, change_pct, net_value, net_rate,
                buy_value, sell_value, org_net_value, org_net_rate, org_buy_num,
                org_sell_num, hot_money_net_value, hot_rank, range_days, concepts_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def _insert_lhb_hot_rows(con: sqlite3.Connection, trade_date: str, hot_items: list[dict[str, Any]]) -> int:
    rows = []
    for seat in hot_items:
        if not isinstance(seat, dict):
            continue
        seat_name = str(seat.get("name") or "unknown")
        seat_buying = _safe_float(seat.get("buying"))
        for it in (seat.get("rows") or []):
            if not isinstance(it, dict):
                continue
            ths = normalize_thscode(str(it.get("thscode") or it.get("ticker") or ""))
            if not ths:
                continue
            ticker = str(it.get("ticker") or ths.split(".", 1)[0])
            concepts = [
                c.get("name") for c in (it.get("concept_list") or [])
                if isinstance(c, dict) and c.get("name")
            ]
            rows.append(
                (
                    trade_date,
                    seat_name,
                    seat_buying,
                    ths,
                    ticker,
                    it.get("name"),
                    _safe_float(it.get("change")),
                    _safe_float(it.get("amount")),
                    _safe_float(it.get("net_value")),
                    _safe_float(it.get("net_rate")),
                    _safe_float(it.get("buy_value")),
                    _safe_float(it.get("sell_value")),
                    _safe_float(it.get("hot_money_net_value")),
                    _safe_float(it.get("hot_money_net_rate")),
                    _safe_float(it.get("hot_money_item_net_value")),
                    _safe_float(it.get("hot_money_item_net_rate")),
                    _safe_int(it.get("hot_rank")),
                    _safe_int(it.get("range_days")) or 1,
                    json.dumps(concepts, ensure_ascii=False),
                )
            )
    if rows:
        con.executemany(
            """
            INSERT OR REPLACE INTO lhb_hot (
                trade_date, seat_name, seat_buying, thscode, ticker, name, change_pct,
                amount, net_value, net_rate, buy_value, sell_value, hot_money_net_value,
                hot_money_net_rate, seat_net_value, seat_net_rate, hot_rank, range_days,
                concepts_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def _insert_hot_stock_rows(con: sqlite3.Connection, trade_date: str, items: list[dict[str, Any]]) -> int:
    rows = []
    for idx, it in enumerate(items, start=1):
        if not isinstance(it, dict):
            continue
        ths = normalize_thscode(str(it.get("thscode") or it.get("ticker") or ""))
        if not ths:
            continue
        ticker = str(it.get("ticker") or ths.split(".", 1)[0])
        rank = _safe_int(it.get("rank")) or idx
        rows.append((trade_date, rank, ths, ticker, it.get("name")))
    if rows:
        con.executemany(
            """
            INSERT OR REPLACE INTO hot_stocks (trade_date, rank, thscode, ticker, name)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def _insert_limit_up_stats(con: sqlite3.Connection, trade_date: str, data: dict[str, Any]) -> int:
    con.execute(
        """
        INSERT OR REPLACE INTO limit_up_stats (
            trade_date, seal_rate, open_stock_count, limit_up_stock_count,
            touched_limit_up_stock_count, page_boards_json, exact_boards_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            trade_date,
            _safe_float(data.get("seal_rate")),
            _safe_int(data.get("open_stock_count")),
            _safe_int(data.get("limit_up_stock_count")),
            _safe_int(data.get("touched_limit_up_stock_count")),
            json.dumps(data.get("page_boards") or [], ensure_ascii=False),
            json.dumps(data.get("exact_boards") or [], ensure_ascii=False),
        ),
    )
    return 1


def _insert_anomaly_rows(con: sqlite3.Connection, items: list[dict[str, Any]]) -> int:
    rows = []
    for it in items:
        if not isinstance(it, dict) or it.get("domain") != "A_SHARES":
            continue
        aid = str(it.get("analysis_id") or "")
        if not aid:
            continue
        thscode, ticker, link_date = parse_anomaly_link(it.get("link_url"))
        if not thscode or not ticker:
            continue
        create_ts = _safe_int(it.get("create_time"))
        last_ts = _safe_int(it.get("last_anomaly_time"))
        pub_ts = _safe_int(it.get("first_publish_time"))
        derived_date, _ = ts_ms_to_cst_date_time(last_ts or create_ts or pub_ts)
        trade_date = link_date or derived_date
        if not trade_date:
            continue
        kws = [str(k).strip() for k in (it.get("key_word_list") or []) if str(k).strip()]
        rows.append(
            (
                aid,
                trade_date,
                thscode,
                ticker,
                it.get("tag_code"),
                it.get("tag_name"),
                json.dumps(kws, ensure_ascii=False),
                create_ts,
                last_ts,
                pub_ts,
            )
        )
    if rows:
        con.executemany(
            """
            INSERT OR REPLACE INTO anomaly_events (
                analysis_id, trade_date, thscode, ticker, tag_code, tag_name,
                keywords_json, create_time, last_anomaly_time, first_publish_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def _make_date_chunks(start_date: str, end_date: str, chunk_days: int = 3) -> list[tuple[str, str]]:
    """Split ``[start_date, end_date]`` into inclusive calendar chunks of ``chunk_days`` days."""
    cur = Date.fromisoformat(start_date)
    end = Date.fromisoformat(end_date)
    step = max(1, int(chunk_days))
    chunks: list[tuple[str, str]] = []
    while cur <= end:
        nxt = min(end, cur + timedelta(days=step - 1))
        chunks.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return chunks


def get_trading_days_from_duckdb(
    start_date: str = TARGET_START_DATE,
    end_date: str = TARGET_END_DATE,
    v3_db_path: Path | None = None,
) -> list[str]:
    """Load trading calendar days in ``[start_date, end_date]`` from existing ``v3_panel.duckdb``."""
    from cn_hithink_data import _import_duckdb

    duckdb = _import_duckdb()
    path = v3_db_path or (CACHE_DIR / "v3_panel.duckdb")
    con = duckdb.connect(str(path), read_only=True)
    try:
        rows = con.execute(
            """
            SELECT day::VARCHAR FROM sentiment
            WHERE day >= CAST(? AS DATE) AND day <= CAST(? AS DATE)
            ORDER BY day
            """,
            [start_date, end_date],
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        con.close()


def fetch_all_v4_datasets(
    trading_days: list[str],
    *,
    db_path: Path | None = None,
    client: HithinkV4Client | None = None,
    auction_pages: int = 2,
    max_workers: int = 2,
    anomaly_chunk_days: int = 3,
    verbose: bool = True,
) -> dict[str, Any]:
    """Incrementally fetch all 5 Hithink v4 datasets in priority order with strict rate limiting."""
    path = init_store(db_path)
    cli = client or HithinkV4Client(min_interval=0.20)
    workers = max(1, min(3, int(max_workers)))
    sorted_days = sorted(set(trading_days))
    if not sorted_days:
        return summarize_store(path)

    con = sqlite3.connect(str(path), timeout=30.0)
    quota_stopped = False
    try:
        # Step 1a: Official available auction opportunity dates
        code, msg, data = cli.get("/api/a-share/special-data/auction-opportunity-dates")
        avail_auc_dates: set[str] | None = None
        if code == 0 and data and isinstance(data.get("dates"), list):
            avail_auc_dates = set(data["dates"])
            _set_meta(con, "auction_opportunity_dates", sorted(avail_auc_dates))
            con.commit()
        if verbose:
            print(f"[v4-store] target trading days: {len(sorted_days)} ({sorted_days[0]}..{sorted_days[-1]}), "
                  f"official auction dates: {len(avail_auc_dates) if avail_auc_dates else 'unknown'}")

        # Step 1b: Official 09:25 call auction opportunities (pages 1..auction_pages)
        done_auc = _completed_keys(con, "auction_opps")
        todo_auc = [
            d for d in sorted_days
            if d not in done_auc and (avail_auc_dates is None or d in avail_auc_dates)
        ]
        # Mark dates outside official auction list cleanly so we don't retry them unnecessarily
        if avail_auc_dates is not None:
            for d in sorted_days:
                if d not in done_auc and d not in avail_auc_dates:
                    _record_log(con, "auction_opps", d, "out_of_range", 0, "not in auction-opportunity-dates")
            con.commit()

        def _fetch_auction_day(day: str) -> tuple[str, int, str, list[tuple[int, list[dict[str, Any]]]]]:
            collected: list[tuple[int, list[dict[str, Any]]]] = []
            for pg in range(1, max(1, auction_pages) + 1):
                c, m, d_obj = cli.get(
                    "/api/a-share/special-data/auction-stock-opportunities",
                    {"date": day, "exclude_st": "true", "size": 20, "page": pg},
                )
                if c != 0:
                    return day, c, m, collected
                items = (d_obj or {}).get("item") or []
                collected.append((pg, items))
                pag = (d_obj or {}).get("pagination") or {}
                if not pag.get("has_next"):
                    break
            return day, 0, "ok", collected

        if todo_auc and not quota_stopped:
            if verbose:
                print(f"[v4-store] 1/5 auction_opps: fetching {len(todo_auc)} days (pages={auction_pages})...")
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_fetch_auction_day, d): d for d in todo_auc}
                done_cnt = 0
                for fut in as_completed(futs):
                    d = futs[fut]
                    try:
                        day, c, m, pages_data = fut.result()
                    except QuotaExhaustedError:
                        quota_stopped = True
                        for pending in futs:
                            pending.cancel()
                        break
                    if c == 0:
                        total_rows = sum(_insert_auction_rows(con, day, pg, items) for pg, items in pages_data)
                        _record_log(con, "auction_opps", day, "ok", total_rows)
                    elif c == 1003:
                        _record_log(con, "auction_opps", day, "out_of_range", 0, m)
                    else:
                        _record_log(con, "auction_opps", day, "error", 0, f"code={c} {m}")
                    done_cnt += 1
                    if done_cnt % 25 == 0:
                        con.commit()
                        if verbose:
                            print(f"  auction_opps: {done_cnt}/{len(todo_auc)} done (reqs={cli.request_count})")
                con.commit()

        # Helper for single-request daily endpoints
        def _run_daily_dataset(
            dataset: str,
            label: str,
            path_url: str,
            params_fn: Callable[[str], dict[str, Any]],
            insert_fn: Callable[[sqlite3.Connection, str, dict[str, Any]], int],
        ) -> None:
            nonlocal quota_stopped
            if quota_stopped:
                return
            done = _completed_keys(con, dataset)
            todo = [d for d in sorted_days if d not in done]
            if not todo:
                if verbose:
                    print(f"[v4-store] {label}: already complete ({len(done)} days cached).")
                return
            if verbose:
                print(f"[v4-store] {label}: fetching {len(todo)} days...")

            def _fetch_one(day: str) -> tuple[str, int, str, dict[str, Any] | None]:
                c, m, d_obj = cli.get(path_url, params_fn(day))
                return day, c, m, d_obj

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_fetch_one, d): d for d in todo}
                done_cnt = 0
                for fut in as_completed(futs):
                    try:
                        day, c, m, d_obj = fut.result()
                    except QuotaExhaustedError:
                        quota_stopped = True
                        for pending in futs:
                            pending.cancel()
                        break
                    if c == 0 and d_obj is not None:
                        rc = insert_fn(con, day, d_obj)
                        _record_log(con, dataset, day, "ok", rc)
                    elif c == 1003:
                        _record_log(con, dataset, day, "out_of_range", 0, m)
                    else:
                        _record_log(con, dataset, day, "error", 0, f"code={c} {m}")
                    done_cnt += 1
                    if done_cnt % 30 == 0:
                        con.commit()
                        if verbose:
                            print(f"  {dataset}: {done_cnt}/{len(todo)} done (reqs={cli.request_count})")
                con.commit()

        # Step 2a & 2b: Dragon-Tiger List (org + hot_money)
        _run_daily_dataset(
            "lhb_org",
            "2a/5 lhb_org",
            "/api/a-share/special-data/dragon-tiger-list",
            lambda d: {"board_type": "org", "date": d},
            lambda c_, day, d_obj: _insert_lhb_org_rows(c_, day, d_obj.get("stock_items") or []),
        )
        _run_daily_dataset(
            "lhb_hot",
            "2b/5 lhb_hot",
            "/api/a-share/special-data/dragon-tiger-list",
            lambda d: {"board_type": "hot_money", "date": d},
            lambda c_, day, d_obj: _insert_lhb_hot_rows(c_, day, d_obj.get("hot_money_items") or []),
        )

        # Step 3: Historical daily hot-stock list Top 30
        _run_daily_dataset(
            "hot_stocks",
            "3/5 hot_stocks",
            "/api/a-share/special-data/hot-stock-list-history",
            lambda d: {"date": d},
            lambda c_, day, d_obj: _insert_hot_stock_rows(c_, day, d_obj.get("item") or []),
        )

        # Step 4: Official limit-up statistics
        _run_daily_dataset(
            "limit_up_stats",
            "4/5 limit_up_stats",
            "/api/a-share/special-data/limit-up-statistics",
            lambda d: {"date": d},
            lambda c_, day, d_obj: _insert_limit_up_stats(c_, day, d_obj),
        )

        # Step 5: Official anomaly analysis in 3-day chunks (auto-splits if was_truncated=True)
        if not quota_stopped:
            done_ano = _completed_keys(con, "anomaly_chunks")
            chunks = _make_date_chunks(sorted_days[0], sorted_days[-1], chunk_days=anomaly_chunk_days)
            todo_chunks = [ch for ch in chunks if f"{ch[0]}..{ch[1]}" not in done_ano]
            if verbose:
                print(f"[v4-store] 5/5 anomaly_events: fetching {len(todo_chunks)}/{len(chunks)} chunks...")

            def _fetch_chunk_recursive(b_date: str, e_date: str) -> tuple[int, str, list[dict[str, Any]]]:
                c, m, d_obj = cli.get(
                    "/api/news/anomaly/analysis",
                    {"begin_date": b_date, "end_date": e_date},
                )
                if c != 0 or d_obj is None:
                    return c, m, []
                items = d_obj.get("items") or []
                if d_obj.get("was_truncated") and b_date < e_date:
                    # Bisect the window to guarantee zero truncation.
                    d1 = Date.fromisoformat(b_date)
                    d2 = Date.fromisoformat(e_date)
                    mid = d1 + timedelta(days=(d2 - d1).days // 2)
                    c1, m1, i1 = _fetch_chunk_recursive(b_date, mid.isoformat())
                    c2, m2, i2 = _fetch_chunk_recursive((mid + timedelta(days=1)).isoformat(), e_date)
                    if c1 == 0 and c2 == 0:
                        return 0, "ok_split", i1 + i2
                    return (c1 or c2), f"{m1};{m2}", i1 + i2
                return 0, "ok", items

            for idx, (b_d, e_d) in enumerate(todo_chunks, start=1):
                key = f"{b_d}..{e_d}"
                try:
                    c, m, items = _fetch_chunk_recursive(b_d, e_d)
                except QuotaExhaustedError:
                    quota_stopped = True
                    break
                if c == 0:
                    rc = _insert_anomaly_rows(con, items)
                    _record_log(con, "anomaly_chunks", key, "ok", rc)
                elif c == 1003:
                    _record_log(con, "anomaly_chunks", key, "out_of_range", 0, m)
                else:
                    _record_log(con, "anomaly_chunks", key, "error", 0, f"code={c} {m}")
                if idx % 15 == 0:
                    con.commit()
                    if verbose:
                        print(f"  anomaly_chunks: {idx}/{len(todo_chunks)} done (reqs={cli.request_count})")
            con.commit()

        _set_meta(
            con,
            "last_fetch_summary",
            {
                "fetched_at": _now_iso(),
                "request_count": cli.request_count,
                "retry_count": cli.retry_count,
                "quota_stopped": quota_stopped or cli.quota_hit,
                "target_days_count": len(sorted_days),
                "target_start": sorted_days[0],
                "target_end": sorted_days[-1],
            },
        )
        con.commit()
    finally:
        con.close()

    return summarize_store(path)


def summarize_store(db_path: Path | None = None) -> dict[str, Any]:
    """Return compact dataset coverage and row-count metadata from the local v4 SQLite store."""
    path = db_path or DEFAULT_DB_PATH
    if not path.is_file():
        return {"exists": False, "datasets": {}}
    con = sqlite3.connect(str(path), timeout=15.0)
    try:
        datasets: dict[str, Any] = {}
        table_specs = (
            ("auction_opps", "auction_opps"),
            ("lhb_org", "lhb_org"),
            ("lhb_hot", "lhb_hot"),
            ("hot_stocks", "hot_stocks"),
            ("limit_up_stats", "limit_up_stats"),
            ("anomaly_events", "anomaly_events"),
        )
        for name, tbl in table_specs:
            row = con.execute(
                f"SELECT COUNT(*), COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date) FROM {tbl}"
            ).fetchone()
            datasets[name] = {
                "rows": int(row[0] or 0),
                "days": int(row[1] or 0),
                "min_date": row[2],
                "max_date": row[3],
            }
        log_rows = con.execute(
            "SELECT dataset, status, COUNT(*) FROM fetch_log GROUP BY dataset, status"
        ).fetchall()
        fetch_status: dict[str, dict[str, int]] = {}
        for ds, st, cnt in log_rows:
            fetch_status.setdefault(ds, {})[st] = int(cnt)
        meta_rows = con.execute("SELECT key, value FROM meta").fetchall()
        meta = {k: json.loads(v) for k, v in meta_rows}
        return {
            "exists": True,
            "datasets": datasets,
            "fetch_status": fetch_status,
            "last_fetch_summary": meta.get("last_fetch_summary"),
        }
    finally:
        con.close()


if __name__ == "__main__":
    days = get_trading_days_from_duckdb(TARGET_START_DATE, TARGET_END_DATE)
    cli = HithinkV4Client(min_interval=0.32)
    summary = fetch_all_v4_datasets(
        days,
        client=cli,
        auction_pages=2,
        max_workers=1,
        anomaly_chunk_days=5,
        verbose=True,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))

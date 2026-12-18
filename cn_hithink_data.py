"""Official Hithink full-market dump cache, Point-in-Time adjustment, and sentiment engine.

Security rules:
- Credentials are read from ``HITHINK_FINANCE_API_KEY`` or ``~/.config/cycle-spine/hithink.env``.
- API keys and presigned download URLs are never written to logs, reports, or repository files.
- Parquet and DuckDB research caches live exclusively under ``~/.cache/cycle-spine-hithink/``.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any
from urllib.request import Request, urlopen

BASE_URL = "https://fuyao.aicubes.cn"
CACHE_DIR = Path.home() / ".cache" / "cycle-spine-hithink"
ENV_PATH = Path.home() / ".config" / "cycle-spine" / "hithink.env"
DATASETS = ("daily-k", "adjustment-factors")
IPO_EXCLUSION_DAYS = 5


def round_cents(value: float) -> float:
    """Round a price to 0.01 RMB using exchange half-up rounding."""
    return float(Decimal(str(round(value, 10))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def strip_code(thscode: str) -> str:
    """Extract the 6-digit ticker from a Hithink code (e.g. ``600519.SH`` -> ``600519``)."""
    return thscode.split(".", 1)[0].strip()


def board_limit_rate(code_or_thscode: str) -> float:
    """Return fixed board price-limit band: Main ±10%, ChiNext/STAR ±20%, BSE ±30%."""
    upper = code_or_thscode.strip().upper()
    code = strip_code(upper)
    if upper.endswith(".BJ") or code.startswith(("8", "4", "92")):
        return 0.30
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    return 0.10


def ex_reference_price(
    prev_close: float,
    dividend: float = 0.0,
    bonus: float = 0.0,
    rights: float = 0.0,
    rights_price: float = 0.0,
) -> tuple[float, float]:
    """Compute Point-in-Time ex-rights/ex-dividend reference price.

    Returns ``(ref_exact, ref_exchange_cents)``. Uses only corporate action events
    effective on or before the current session (zero lookahead).
    """
    denom = 1.0 + float(bonus or 0.0) + float(rights or 0.0)
    if denom <= 0:
        ref = max(0.01, float(prev_close))
    else:
        num = float(prev_close) - float(dividend or 0.0) + float(rights or 0.0) * float(rights_price or 0.0)
        ref = max(0.01, num / denom)
    return ref, round_cents(ref)


def board_price_limits(code_or_thscode: str, reference_price: float) -> tuple[float, float]:
    """Return ``(limit_down, limit_up)`` rounded to 0.01 RMB from the ex-adjusted reference."""
    rate = board_limit_rate(code_or_thscode)
    ref = Decimal(str(round_cents(reference_price)))
    band = Decimal(str(rate))
    down = float((ref * (Decimal("1") - band)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    up = float((ref * (Decimal("1") + band)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return down, up


def classify_sentiment_day(row: dict[str, Any]) -> str:
    """Objective three-tier market sentiment gate using day-T closing stats only (for T+1).

    Returns ``"red"`` (retreat / nuke ban), ``"green"`` (fermentation / main advance),
    or ``"yellow"`` (divergence / ice-point repair).
    """
    lu = int(row.get("limit_up_count") or 0)
    ld = int(row.get("limit_down_count") or 0)
    nuke = int(row.get("nuke_count") or 0)
    max_boards = int(row.get("max_consecutive_boards") or 0)
    prem = row.get("prev_limit_up_premium")
    prem_val = float(prem) if prem is not None else 0.0
    breadth = float(row.get("breadth_above_ma20") or 0.0)
    vol_ratio = float(row.get("volume_ratio") or 1.0)

    if (
        ld >= max(lu, 1)
        or (ld >= 50 and prem_val < 0.0)
        or (nuke >= max(8, lu * 0.20) and prem_val < 0.0)
        or (prem_val < -0.005 and breadth < 0.30)
    ):
        return "red"
    if (
        max_boards >= 4
        and prem_val > 0.005
        and nuke <= max(5, lu * 0.12)
        and breadth >= 0.45
        and vol_ratio >= 0.85
    ):
        return "green"
    return "yellow"


def is_ice_point_day(row: dict[str, Any]) -> bool:
    """True when day-T closing stats show extreme cold/ice-point exhaustion."""
    lu = int(row.get("limit_up_count") or 0)
    ld = int(row.get("limit_down_count") or 0)
    nuke = int(row.get("nuke_count") or 0)
    prem = row.get("prev_limit_up_premium")
    prem_val = float(prem) if prem is not None else 0.0
    breadth = float(row.get("breadth_above_ma20") or 0.0)
    return (
        lu <= 32
        or breadth < 0.25
        or (ld >= 35 and prem_val < 0.0)
        or (nuke >= 10 and prem_val < 0.0)
    )


def load_api_key(env_path: Path | None = None) -> str | None:
    """Load ``HITHINK_FINANCE_API_KEY`` from environment or local env file."""
    env_val = os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()
    if env_val:
        return env_val
    path = env_path or ENV_PATH
    try:
        if path.is_file():
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                key, _, value = line.partition("=")
                if key.strip() == "HITHINK_FINANCE_API_KEY":
                    cleaned = value.strip().strip("\"'")
                    if cleaned:
                        return cleaned
    except OSError:
        return None
    return None


def _validate_parquet(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 12:
        return False
    with path.open("rb") as fh:
        if fh.read(4) != b"PAR1":
            return False
        fh.seek(-4, os.SEEK_END)
        return fh.read(4) == b"PAR1"


def download_market_dump(
    name: str,
    cache_dir: Path | None = None,
    *,
    force: bool = False,
    env_path: Path | None = None,
) -> Path:
    """Download and atomically cache an official Hithink market dump Parquet file."""
    if name not in DATASETS:
        raise ValueError(f"Unsupported dataset: {name}")
    target_dir = cache_dir or CACHE_DIR
    dest = target_dir / f"{name}.parquet"
    if not force and _validate_parquet(dest):
        return dest
    key = load_api_key(env_path)
    if not key:
        raise RuntimeError("Missing HITHINK_FINANCE_API_KEY")
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    req = Request(
        f"{BASE_URL}/api/dump/market-dumps/{name}/download-url",
        headers={"X-api-key": key},
    )
    tmp_path: Path | None = None
    try:
        with urlopen(req, timeout=30) as resp:
            payload = json.load(resp)
        if payload.get("code") not in (0, None) or "data" not in payload:
            raise RuntimeError(f"Market dump API rejected request for {name}")
        presigned = payload["data"].get("presigned_url")
        if not presigned:
            raise RuntimeError(f"Missing download URL for {name}")
        with tempfile.NamedTemporaryFile(dir=target_dir, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            with urlopen(presigned, timeout=180) as data_resp:
                shutil.copyfileobj(data_resp, tmp)
            tmp.flush()
        if not _validate_parquet(tmp_path):
            raise ValueError(f"Invalid Parquet payload for {name}")
        os.chmod(tmp_path, 0o600)
        tmp_path.replace(dest)
        tmp_path = None
        return dest
    except Exception:
        # Never re-raise raw urllib errors that could contain presigned URLs.
        raise RuntimeError(f"Failed to download and verify {name} market dump") from None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def ensure_market_dumps(
    cache_dir: Path | None = None,
    *,
    force: bool = False,
    env_path: Path | None = None,
) -> dict[str, Path]:
    """Ensure both ``daily-k`` and ``adjustment-factors`` Parquet files exist locally."""
    return {
        name: download_market_dump(name, cache_dir=cache_dir, force=force, env_path=env_path)
        for name in DATASETS
    }


def _import_duckdb():
    try:
        import duckdb  # type: ignore
        return duckdb
    except ImportError as exc:
        raise ImportError(
            "duckdb is required to build or query the full-market Parquet panel; "
            "install duckdb in your Python environment."
        ) from exc


def build_fullmarket_db(
    cache_dir: Path | None = None,
    db_path: Path | None = None,
    *,
    start_date: str = "2020-09-01",
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Build Point-in-Time full-market daily panel and sentiment tables in DuckDB.

    All corporate actions are applied strictly Point-in-Time (zero lookahead).
    The first 5 trading sessions of each stock in the dump are excluded from
    limit-up/down counts and stock selection (IPO first-week no-price-limit rule).
    """
    target_dir = cache_dir or CACHE_DIR
    daily_k = target_dir / "daily-k.parquet"
    adj_factors = target_dir / "adjustment-factors.parquet"
    if not _validate_parquet(daily_k) or not _validate_parquet(adj_factors):
        raise FileNotFoundError("Cached Parquet dumps missing; run ensure_market_dumps() first.")
    out_db = db_path or (target_dir / "v3_panel.duckdb")
    duckdb = _import_duckdb()

    if out_db.exists() and not force_rebuild:
        con = duckdb.connect(str(out_db), read_only=True)
        try:
            tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
            if {"panel", "sentiment", "meta"} <= tables:
                meta_row = con.execute("SELECT payload FROM meta LIMIT 1").fetchone()
                if meta_row:
                    return json.loads(meta_row[0])
        finally:
            con.close()

    tmp_db = out_db.with_suffix(".tmp.duckdb")
    tmp_db.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp_db))
    try:
        con.execute(
            f"""
            CREATE TEMP TABLE raw_k AS
            SELECT
                thscode,
                CAST(epoch_ms(date_ms) + INTERVAL 8 HOUR AS DATE) AS day,
                open_price AS o,
                high_price AS h,
                low_price AS l,
                close_price AS c,
                volume AS vol,
                turnover
            FROM read_parquet('{daily_k.as_posix()}')
            WHERE close_price > 0 AND low_price > 0 AND open_price > 0 AND turnover > 0;
            """
        )
        con.execute(
            f"""
            CREATE TEMP TABLE ev_raw AS
            SELECT
                thscode,
                CAST(epoch_ms(ex_date_ms) + INTERVAL 8 HOUR AS DATE) AS ex_day,
                SUM(COALESCE(dividend_per_share, 0.0)) AS div_cash,
                SUM(COALESCE(per_share_bonus, 0.0)) AS bonus,
                SUM(COALESCE(allotment_ratio, 0.0)) AS rights,
                SUM(COALESCE(allotment_ratio, 0.0) * COALESCE(allotment_price, 0.0)) AS subscription
            FROM read_parquet('{adj_factors.as_posix()}')
            GROUP BY 1, 2;
            """
        )
        # Map every corporate action event to the first traded bar on or after ex_day.
        # Restricting ex_day > first traded day ensures pre-history actions never pollute bar 1.
        con.execute(
            """
            CREATE TEMP TABLE first_days AS
            SELECT thscode, MIN(day) AS first_day, MAX(day) AS last_day
            FROM raw_k GROUP BY 1;

            CREATE TEMP TABLE ev_mapped AS
            SELECT
                e.thscode,
                k.day AS eff_day,
                SUM(e.div_cash) AS div_cash,
                SUM(e.bonus) AS bonus,
                SUM(e.rights) AS rights,
                SUM(e.subscription) AS subscription
            FROM ev_raw e
            JOIN first_days f ON e.thscode = f.thscode AND e.ex_day > f.first_day
            ASOF JOIN (SELECT thscode, day FROM raw_k ORDER BY thscode, day) k
              ON e.thscode = k.thscode AND e.ex_day <= k.day
            GROUP BY 1, 2;
            """
        )
        con.execute(
            f"""
            CREATE TABLE panel AS
            WITH ordered AS (
                SELECT
                    k.*,
                    ROW_NUMBER() OVER w AS age,
                    LAG(k.day) OVER w AS prev_day,
                    LAG(k.c) OVER w AS prev_close,
                    LAG(k.turnover) OVER w AS prev_turnover,
                    CASE WHEN LAG(k.day) OVER w IS NULL THEN 0.0 ELSE COALESCE(e.div_cash, 0.0) END AS div_cash,
                    CASE WHEN LAG(k.day) OVER w IS NULL THEN 0.0 ELSE COALESCE(e.bonus, 0.0) END AS bonus,
                    CASE WHEN LAG(k.day) OVER w IS NULL THEN 0.0 ELSE COALESCE(e.rights, 0.0) END AS rights,
                    CASE WHEN LAG(k.day) OVER w IS NULL THEN 0.0 ELSE COALESCE(e.subscription, 0.0) END AS subscription
                FROM raw_k k
                LEFT JOIN ev_mapped e ON k.thscode = e.thscode AND k.day = e.eff_day
                WINDOW w AS (PARTITION BY k.thscode ORDER BY k.day)
            ),
            refs AS (
                SELECT
                    *,
                    CASE
                        WHEN prev_close IS NULL THEN NULL
                        WHEN (1.0 + bonus + rights) <= 0 THEN GREATEST(0.01, prev_close)
                        ELSE GREATEST(0.01, (prev_close - div_cash + subscription) / (1.0 + bonus + rights))
                    END AS ref_exact,
                    CASE
                        WHEN ENDS_WITH(thscode, '.BJ') OR LEFT(thscode, 2) = '92' OR LEFT(thscode, 1) IN ('8', '4') THEN 0.30
                        WHEN LEFT(thscode, 3) IN ('300', '301', '688', '689') THEN 0.20
                        ELSE 0.10
                    END AS band
                FROM ordered
            ),
            adj AS (
                SELECT
                    *,
                    ROUND(CAST(ref_exact AS DECIMAL(18, 8)), 2)::DOUBLE AS ref_px,
                    ROUND(ROUND(CAST(ref_exact AS DECIMAL(18, 8)), 2) * (1 + band), 2)::DOUBLE AS up,
                    ROUND(ROUND(CAST(ref_exact AS DECIMAL(18, 8)), 2) * (1 - band), 2)::DOUBLE AS dn,
                    EXP(
                        SUM(LN(CASE WHEN ref_exact > 0 AND c > 0 THEN c / ref_exact ELSE 1.0 END))
                        OVER (PARTITION BY thscode ORDER BY day)
                    ) AS idx
                FROM refs
            ),
            feat AS (
                SELECT
                    *,
                    age > {IPO_EXCLUSION_DAYS} AND up IS NOT NULL AND c >= up - 0.005 AS board,
                    age > {IPO_EXCLUSION_DAYS} AND up IS NOT NULL AND h >= up - 0.005 AS touched,
                    age > {IPO_EXCLUSION_DAYS} AND dn IS NOT NULL AND c <= dn + 0.005 AS downboard,
                    CASE WHEN age > 20 THEN idx / LAG(idx, 20) OVER w - 1.0 ELSE NULL END AS mom20,
                    CASE WHEN age > 60 THEN idx / LAG(idx, 60) OVER w - 1.0 ELSE NULL END AS mom60,
                    CASE WHEN age > 5 THEN idx / LAG(idx, 5) OVER w - 1.0 ELSE NULL END AS mom5,
                    AVG(idx) OVER (w ROWS BETWEEN 9 PRECEDING AND CURRENT ROW) AS ma10,
                    AVG(idx) OVER (w ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
                    AVG(idx) OVER (w ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS ma60,
                    AVG(turnover) OVER (w ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,
                    AVG(turnover) OVER (w ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS amt5,
                    AVG(vol) OVER (w ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS vol5,
                    MAX(idx) OVER (w ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS high20_prev,
                    MAX(idx) OVER (w ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS high5_idx,
                    MIN(idx) OVER (w ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS low5_idx,
                    CASE WHEN ref_exact > 0 THEN c / ref_exact - 1.0 ELSE 0.0 END AS ret1
                FROM adj
                WINDOW w AS (PARTITION BY thscode ORDER BY day)
            ),
            streaks AS (
                SELECT
                    *,
                    SUM(CASE WHEN board THEN 0 ELSE 1 END) OVER w AS grp,
                    LAG(board) OVER w AS prev_board,
                    LAG(ret1) OVER w AS prev_ret1,
                    MAX(CASE WHEN board THEN 1 ELSE 0 END) OVER (w ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING) AS board_prev5
                FROM feat
                WINDOW w AS (PARTITION BY thscode ORDER BY day)
            ),
            with_streak AS (
                SELECT
                    *,
                    SUM(board::INT) OVER (PARTITION BY thscode, grp ORDER BY day) AS streak,
                    board AND COALESCE(board_prev5, 0) = 0 AS is_first_board
                FROM streaks
            ),
            with_recent_fb AS (
                SELECT
                    *,
                    MAX(CASE WHEN is_first_board THEN 1 ELSE 0 END)
                        OVER (PARTITION BY thscode ORDER BY day ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING) AS recent_first_board
                FROM with_streak
            )
            SELECT
                thscode, day, o, h, l, c, vol, turnover, age, prev_day, prev_close, prev_turnover,
                div_cash, bonus, rights, subscription, ref_exact, ref_px, band, up, dn, idx,
                board, touched, downboard, prev_board, streak, is_first_board,
                COALESCE(recent_first_board, 0) = 1 AS has_recent_first_board,
                mom5, mom20, mom60, ret1, prev_ret1, ma10, ma20, ma60, amt5, amt20, vol5,
                high20_prev, high5_idx, low5_idx,
                PERCENT_RANK() OVER (PARTITION BY day ORDER BY mom20 NULLS FIRST) AS rs20,
                PERCENT_RANK() OVER (PARTITION BY day ORDER BY mom60 NULLS FIRST) AS rs60
            FROM with_recent_fb
            WHERE day >= DATE '{start_date}';
            """
        )
        con.execute(
            """
            CREATE TABLE sentiment AS
            WITH cal AS (
                SELECT day, LAG(day) OVER (ORDER BY day) AS yesterday
                FROM (SELECT DISTINCT day FROM panel)
            ),
            stats AS (
                SELECT
                    p.day,
                    COUNT(*) AS traded_count,
                    COUNT_IF(p.board) AS limit_up_count,
                    COUNT_IF(p.touched) AS touched_limit_up_count,
                    CASE WHEN COUNT_IF(p.touched) > 0
                         THEN 1.0 - COUNT_IF(p.board)::DOUBLE / COUNT_IF(p.touched)
                         ELSE 0.0 END AS broken_rate,
                    COALESCE(MAX(p.streak), 0) AS max_consecutive_boards,
                    COUNT_IF(p.downboard) AS limit_down_count,
                    COUNT_IF(p.prev_board AND p.prev_day = cal.yesterday AND p.ref_exact > 0 AND p.c / p.ref_exact <= 0.93) AS nuke_count,
                    AVG(p.o / p.ref_exact - 1.0) FILTER (WHERE p.prev_board AND p.prev_day = cal.yesterday AND p.ref_exact > 0) AS prev_limit_up_open_premium,
                    AVG(p.c / p.ref_exact - 1.0) FILTER (WHERE p.prev_board AND p.prev_day = cal.yesterday AND p.ref_exact > 0) AS prev_limit_up_premium,
                    SUM(p.turnover) / 1e12 AS market_turnover_trillion,
                    AVG((p.idx > p.ma20)::INT) FILTER (WHERE p.age >= 20) AS breadth_above_ma20,
                    AVG((p.idx > p.ma60)::INT) FILTER (WHERE p.age >= 60) AS breadth_above_ma60
                FROM panel p
                JOIN cal ON p.day = cal.day
                GROUP BY p.day
            )
            SELECT
                *,
                CASE
                    WHEN AVG(market_turnover_trillion) OVER (ORDER BY day ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) > 0
                    THEN market_turnover_trillion / AVG(market_turnover_trillion) OVER (ORDER BY day ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING)
                    ELSE 1.0
                END AS volume_ratio
            FROM stats
            ORDER BY day;
            """
        )
        # Attach objective sentiment lights and ice-point markers via Python classifier for single-source consistency.
        sent_rows = con.execute("SELECT * FROM sentiment ORDER BY day").fetchall()
        cols = [d[0] for d in con.description]
        con.execute("ALTER TABLE sentiment ADD COLUMN light VARCHAR;")
        con.execute("ALTER TABLE sentiment ADD COLUMN is_ice_point BOOLEAN;")
        updates = []
        for raw_row in sent_rows:
            rec = dict(zip(cols, raw_row))
            updates.append((classify_sentiment_day(rec), is_ice_point_day(rec), rec["day"]))
        con.executemany("UPDATE sentiment SET light = ?, is_ice_point = ? WHERE day = ?", updates)

        summary_row = con.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM raw_k),
                (SELECT COUNT(DISTINCT thscode) FROM raw_k),
                (SELECT MIN(day)::VARCHAR FROM raw_k),
                (SELECT MAX(day)::VARCHAR FROM raw_k),
                (SELECT MIN(last_day)::VARCHAR FROM first_days),
                (SELECT COUNT(*) FROM panel),
                (SELECT COUNT(*) FROM sentiment WHERE day >= DATE '2021-01-01')
            """
        ).fetchone()
        meta = {
            "source": "同花顺官方 Market Dumps（daily-k + adjustment-factors）",
            "raw_rows": int(summary_row[0]),
            "unique_stocks": int(summary_row[1]),
            "raw_min_day": summary_row[2],
            "raw_max_day": summary_row[3],
            "min_stock_last_day": summary_row[4],
            "panel_rows": int(summary_row[5]),
            "sentiment_days_2021_2026": int(summary_row[6]),
            "ipo_exclusion_days": IPO_EXCLUSION_DAYS,
            "db_path": str(out_db),
            "caveats": {
                "price_limit_band": "2021-2026 涨跌停按固定板块比例近似（主板 ±10%、300/301/688/689 ±20%、北交所 8/4/92 ±30%），每只股票首次出现在 Parquet 后的前 5 个交易日（新股首周无涨跌幅）自动排除出选股与涨停统计；ST 股依靠高成交额阈值自然过滤，极少数高成交 ST 可能残留。",
                "survivorship": "官方 daily-k.parquet 覆盖 5,582 只当前在市 A 股（min(last_day)="
                + str(summary_row[4])
                + "），不含历史上已退市标的，因此仍存在一定幸存者偏差（高流动性/强动量过滤可在一定程度上缓解，但并非零幸存者偏差）。",
                "point_in_time_adjustment": "所有均线、动量、相对强度与跨除权日净值均基于 adjustment-factors 严格按除权日 Point-in-Time 向前累乘（零未来信息泄露）；撮合、涨跌停价、成交额与 100 股手数严格使用原始未复权价。",
            },
        }
        con.execute("CREATE TABLE meta (payload VARCHAR);")
        con.execute("INSERT INTO meta VALUES (?)", [json.dumps(meta, ensure_ascii=False)])
    finally:
        con.close()
    tmp_db.replace(out_db)
    return meta


def load_sentiment_series(
    db_path: Path | None = None,
    start_date: str = "2021-01-01",
    end_date: str = "2026-12-31",
) -> list[dict[str, Any]]:
    """Read daily full-market sentiment rows from the local DuckDB cache."""
    duckdb = _import_duckdb()
    path = db_path or (CACHE_DIR / "v3_panel.duckdb")
    con = duckdb.connect(str(path), read_only=True)
    try:
        rows = con.execute(
            """
            SELECT day::VARCHAR AS day, traded_count, limit_up_count, touched_limit_up_count,
                   broken_rate, max_consecutive_boards, limit_down_count, nuke_count,
                   prev_limit_up_open_premium, prev_limit_up_premium,
                   market_turnover_trillion, volume_ratio, breadth_above_ma20,
                   breadth_above_ma60, light, is_ice_point
            FROM sentiment
            WHERE day BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
            ORDER BY day
            """,
            [start_date, end_date],
        ).fetchall()
        cols = [d[0] for d in con.description]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()


if __name__ == "__main__":
    ensure_market_dumps()
    info = build_fullmarket_db(force_rebuild=True)
    print(json.dumps(info, ensure_ascii=False, indent=2))

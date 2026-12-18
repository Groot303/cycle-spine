"""Offline deterministic unit tests for Hithink v3 full-market data, lab, client, and plan integration."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cn_execution_plan as exec_plan
import cn_hithink_client as client
import cn_hithink_data as hdata
from cn_research import CNResearch
import cn_stock_v3_lab as v3lab


class _FakeHTTPResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class HithinkDataTests(unittest.TestCase):
    def test_board_limits_and_ex_reference(self):
        self.assertEqual(hdata.board_limit_rate("600519.SH"), 0.10)
        self.assertEqual(hdata.board_limit_rate("000001.SZ"), 0.10)
        self.assertEqual(hdata.board_limit_rate("300750.SZ"), 0.20)
        self.assertEqual(hdata.board_limit_rate("688001.SH"), 0.20)
        self.assertEqual(hdata.board_limit_rate("689009.SH"), 0.20)
        self.assertEqual(hdata.board_limit_rate("920001.BJ"), 0.30)
        self.assertEqual(hdata.board_limit_rate("430001"), 0.30)

        self.assertEqual(hdata.board_price_limits("600000.SH", 10.0), (9.0, 11.0))
        self.assertEqual(hdata.board_price_limits("300001.SZ", 10.0), (8.0, 12.0))
        self.assertEqual(hdata.board_price_limits("920001.BJ", 10.0), (7.0, 13.0))

        # Cash dividend + 10-for-10 bonus: (21.0 - 1.0) / 2.0 = 10.0
        exact, rounded = hdata.ex_reference_price(21.0, dividend=1.0, bonus=1.0)
        self.assertAlmostEqual(exact, 10.0)
        self.assertEqual(rounded, 10.0)

        # Rights issue: (11.0 + 0.5 * 5.0) / 1.5 = 9.0
        exact_r, rounded_r = hdata.ex_reference_price(11.0, rights=0.5, rights_price=5.0)
        self.assertAlmostEqual(exact_r, 9.0)
        self.assertEqual(rounded_r, 9.0)

    def test_sentiment_classifier_and_ice_point(self):
        green = dict(
            limit_up_count=75, limit_down_count=5, nuke_count=3,
            max_consecutive_boards=6, prev_limit_up_premium=0.025,
            breadth_above_ma20=0.62, volume_ratio=1.1,
        )
        red = dict(
            limit_up_count=18, limit_down_count=45, nuke_count=12,
            max_consecutive_boards=3, prev_limit_up_premium=-0.02,
            breadth_above_ma20=0.22, volume_ratio=0.8,
        )
        yellow = dict(
            limit_up_count=45, limit_down_count=12, nuke_count=4,
            max_consecutive_boards=3, prev_limit_up_premium=0.008,
            breadth_above_ma20=0.42, volume_ratio=0.95,
        )
        self.assertEqual(hdata.classify_sentiment_day(green), "green")
        self.assertEqual(hdata.classify_sentiment_day(red), "red")
        self.assertEqual(hdata.classify_sentiment_day(yellow), "yellow")
        self.assertFalse(hdata.is_ice_point_day(green))
        self.assertTrue(hdata.is_ice_point_day(red))

    def test_api_key_precedence_and_cache_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "hithink.env"
            env_file.write_text('HITHINK_FINANCE_API_KEY="file_secret_key"\n', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(hdata.load_api_key(env_file), "file_secret_key")
                self.assertIsNone(hdata.load_api_key(Path(tmp) / "missing.env"))
            with patch.dict(os.environ, {"HITHINK_FINANCE_API_KEY": "env_secret_key"}, clear=True):
                self.assertEqual(hdata.load_api_key(env_file), "env_secret_key")

            # Valid cached Parquet is reused offline without touching the network.
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir()
            cached = cache_dir / "daily-k.parquet"
            cached.write_bytes(b"PAR1xxxxPAR1")
            with patch("cn_hithink_data.urlopen", side_effect=AssertionError("should not fetch")):
                self.assertEqual(hdata.download_market_dump("daily-k", cache_dir=cache_dir), cached)

            with self.assertRaises(ValueError):
                hdata.download_market_dump("unknown-dataset", cache_dir=cache_dir)


class StockV3LabTests(unittest.TestCase):
    def test_anti_cheating_one_word_and_fast_board(self):
        self.assertEqual(
            v3lab.reject_one_word_or_fast_board({"o": 11.0, "l": 11.0, "up": 11.0}),
            "UNFILLED_ONE_WORD",
        )
        self.assertEqual(
            v3lab.reject_one_word_or_fast_board({"o": 10.6, "l": 10.58, "up": 11.0}),
            "UNFILLED_FAST_BOARD",
        )
        self.assertIsNone(
            v3lab.reject_one_word_or_fast_board({"o": 10.3, "l": 10.1, "up": 11.0})
        )

    def test_point_in_time_ex_date_equity_continuity(self):
        pos = {
            "shares": 1000,
            "entry_price": 20.0,
            "mark": 21.0,
            "peak": 21.0,
            "cost": 20010.0,
            "stop": 18.8,
            "take_profit": None,
        }
        # 1 RMB cash dividend + 10-for-10 bonus: ref_exact = (21 - 1) / 2 = 10.0
        bar = {"prev_close": 21.0, "div_cash": 1.0, "bonus": 1.0, "rights": 0.0, "ref_exact": 10.0}
        pre_equity = pos["shares"] * 21.0
        cash_delta = v3lab.apply_ex_date_to_position(pos, bar)
        post_equity = pos["shares"] * bar["ref_exact"] + cash_delta
        self.assertEqual(pos["shares"], 2000)
        self.assertAlmostEqual(cash_delta, 1000.0)
        self.assertAlmostEqual(pre_equity, post_equity, places=2)
        self.assertAlmostEqual(pos["stop"], 18.8 * (10.0 / 21.0), places=2)

    def test_t_plus_one_limit_down_and_pessimistic_stop(self):
        days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        bars = {
            "2025-01-02": {"600001.SH": dict(o=10.0, h=10.2, l=9.9, c=10.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.0, ma10=1.0, ma20=1.0)},
            # Buy day: opens +2%, drops intraday below stop -6% (must NOT sell same day due to T+1)
            "2025-01-03": {"600001.SH": dict(o=10.2, h=10.3, l=9.1, c=9.5, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=0.95, ma10=0.98, ma20=0.98)},
            # Next day: locked one-word limit down (cannot sell; must carry over)
            "2025-01-06": {"600001.SH": dict(o=8.55, h=8.55, l=8.55, c=8.55, prev_close=9.5, div_cash=0, bonus=0, rights=0, ref_exact=9.5, up=10.45, dn=8.55, idx=0.855, ma10=0.95, ma20=0.95)},
            # Unlocked day: sells at open
            "2025-01-07": {"600001.SH": dict(o=8.40, h=8.80, l=8.30, c=8.60, prev_close=8.55, div_cash=0, bonus=0, rights=0, ref_exact=8.55, up=9.41, dn=7.70, idx=0.86, ma10=0.93, ma20=0.93)},
        }
        sigs = {"2025-01-02": [{"thscode": "600001.SH", "score": 99.0, "kind": "auction_band", "min_open_pct": 1.5, "max_open_pct": 6.0}]}
        sent = {d: {"light": "green"} for d in days}

        retail = v3lab.simulate_stock_strategy(days, bars, sigs, sent, ("2025-01-03", "2025-01-07"), v3lab.S_EMOTION, "retail")
        no_min = v3lab.simulate_stock_strategy(days, bars, sigs, sent, ("2025-01-03", "2025-01-07"), v3lab.S_EMOTION, "no_minimum")
        theory = v3lab.simulate_stock_strategy(days, bars, sigs, sent, ("2025-01-03", "2025-01-07"), v3lab.S_EMOTION, "theory")

        self.assertEqual(retail["trades"], 1)
        self.assertGreater(retail["fees"], no_min["fees"])
        self.assertEqual(theory["fees"], 0.0)
        self.assertGreater(retail["with_cash_repo"], retail["total_return"])
        # Theory mode can exit on locked limit-down day (2025-01-06 at 8.55), whereas retail carries over to 8.40 - slippage.
        self.assertGreater(theory["total_return"], retail["total_return"])

    def test_strict_promotion_gate(self):
        passing = {
            "IS": {"retail": {"total_return": 0.15}},
            "OOS": {"retail": {"annualized": 0.16, "max_drawdown": 0.09, "payoff": 1.8, "trades": 18}},
            **{str(y): {"retail": {"total_return": 0.02}} for y in v3lab.YEARS},
        }
        res_pass = v3lab.evaluate_promotion_gate(passing)
        self.assertEqual(res_pass["rating"], "CANDIDATE_READY")
        self.assertTrue(res_pass["paper_eligible"])
        self.assertFalse(res_pass["live_eligible"])

        # One catastrophic year (-11%) immediately demotes to RESEARCH_ONLY.
        failing = dict(passing)
        failing["2022"] = {"retail": {"total_return": -0.11}}
        res_fail = v3lab.evaluate_promotion_gate(failing)
        self.assertEqual(res_fail["rating"], "RESEARCH_ONLY")
        self.assertFalse(res_fail["checks"]["no_catastrophic_year_worse_than_neg10pct"])

    def test_committed_v3_json_artifact_structure_and_hygiene(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "cn-backtest-v3-fullmarket.json"
        raw = path.read_text(encoding="utf-8")
        for forbidden in ("presigned", "X-api-key", "HITHINK_FINANCE_API_KEY", "Signature="):
            self.assertNotIn(forbidden, raw)
        doc = json.loads(raw)
        self.assertEqual(doc["schema_version"], 3)
        self.assertGreaterEqual(doc["data_meta"]["unique_stocks"], 5000)
        for yr in ("2021", "2022", "2023", "2024", "2025", "2026"):
            self.assertIn(yr, doc["sentiment_summary_by_year"])
            for strat in v3lab.STOCK_STRATEGIES:
                self.assertIn(yr, doc["strategies"][strat])
                self.assertIn("retail", doc["strategies"][strat][yr])
                self.assertIn("no_minimum", doc["strategies"][strat][yr])
                self.assertIn("theory", doc["strategies"][strat][yr])
        self.assertIn("ETF_ONLY", doc["dual_track"]["tracks"])
        self.assertIn("V3_DUAL_TRACK_PORTFOLIO", doc["dual_track"]["tracks"])


class HithinkClientAndPlanTests(unittest.TestCase):
    def setUp(self):
        client.clear_cache()

    def test_normalize_thscode(self):
        self.assertEqual(client.normalize_thscode("600519"), "600519.SH")
        self.assertEqual(client.normalize_thscode("sh600519"), "600519.SH")
        self.assertEqual(client.normalize_thscode("000001.SZ"), "000001.SZ")
        self.assertEqual(client.normalize_thscode("300750"), "300750.SZ")
        self.assertEqual(client.normalize_thscode("920001"), "920001.BJ")
        self.assertEqual(client.normalize_thscode("bj830799"), "830799.BJ")

    def test_graceful_degradation_without_key_or_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_env = Path(tmp) / "nope.env"
            with patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(client.fetch_auction_snapshot(["600519"], env_path=missing_env))
                self.assertIsNone(client.fetch_abnormal_monitor_list(env_path=missing_env))
                self.assertIsNone(client.fetch_limit_up_statistics(env_path=missing_env))
                self.assertIsNone(client.fetch_limit_up_ladder(env_path=missing_env))

        def failing_opener(*args, **kwargs):
            raise OSError("network down")

        self.assertIsNone(client.fetch_auction_snapshot(["600519"], api_key="k", opener=failing_opener))
        self.assertIsNone(client.fetch_limit_up_statistics(api_key="k", opener=lambda req, timeout=8: _FakeHTTPResponse({"code": 4001, "message": "rate limit"})))

    def test_client_endpoints_with_mocked_responses(self):
        seen_urls = []

        def fake_opener(req, timeout=8):
            seen_urls.append(req.full_url)
            if "/auction/snapshot" in req.full_url:
                return _FakeHTTPResponse({
                    "code": 0,
                    "data": {
                        "timestamp": 1790000000000,
                        "auction_phase": "final",
                        "data_status": "ready",
                        "total": 1,
                        "item": [{"thscode": "600519.SH", "auction_price": 1500.0}],
                    },
                })
            if "/abnormal-monitor-list" in req.full_url and "page=1" in req.full_url:
                return _FakeHTTPResponse({
                    "code": 0,
                    "data": {
                        "item": [{"thscode": "600000.SH", "name": "示例股", "monitor_type": 3, "monitor_label": "重点监控", "start_date_ms": 1, "end_date_ms": 2}],
                        "pagination": {"page": 1, "size": 30, "total": 2, "has_next": True},
                    },
                })
            if "/abnormal-monitor-list" in req.full_url and "page=2" in req.full_url:
                return _FakeHTTPResponse({
                    "code": 0,
                    "data": {
                        "item": [{"thscode": "600000.SH", "name": "示例股", "monitor_type": 1, "monitor_label": "严重异动", "start_date_ms": 3, "end_date_ms": 4}],
                        "pagination": {"page": 2, "size": 30, "total": 2, "has_next": False},
                    },
                })
            if "/limit-up-statistics" in req.full_url:
                return _FakeHTTPResponse({
                    "code": 0,
                    "data": {"trade_date": "2026-12-18", "seal_rate": 0.72, "open_stock_count": 14, "limit_up_stock_count": 36, "touched_limit_up_stock_count": 50},
                })
            if "/limit-up-ladder" in req.full_url:
                return _FakeHTTPResponse({
                    "code": 0,
                    "data": {"window": {"length": 30, "date_list": ["2026-12-18"]}, "item": [{"date": "2026-12-18", "boards": {"two_board": []}}]},
                })
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        snap = client.fetch_auction_snapshot(["600519", "sh600519"], api_key="k", opener=fake_opener)
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["item"][0]["thscode"], "600519.SH")

        mon = client.fetch_abnormal_monitor_list(api_key="k", opener=fake_opener)
        self.assertEqual(mon["total"], 2)
        # Severe abnormal (type 1) takes precedence over focus monitor (type 3).
        self.assertEqual(mon["by_code"]["600000"]["monitor_label"], "严重异动")

        stats = client.fetch_limit_up_statistics("2026-12-18", api_key="k", opener=fake_opener)
        self.assertAlmostEqual(stats["seal_rate"], 0.72)

        ladder = client.fetch_limit_up_ladder(api_key="k", opener=fake_opener)
        self.assertEqual(ladder["window"]["length"], 30)

    def test_execution_plan_regulatory_monitor_and_strategy_lab_v3(self):
        lab_payload = exec_plan.lab()
        self.assertIn("v3_fullmarket", lab_payload)
        self.assertEqual(lab_payload["v3_fullmarket"]["schema_version"], 3)

        with tempfile.TemporaryDirectory() as tmp:
            store = CNResearch(Path(tmp) / "cn.sqlite3")
            with store.db() as db:
                db.execute(
                    "INSERT INTO cn_positions(account_mode,code,name,shares,available_shares,cost_price,entry_date) "
                    "VALUES ('paper','600000','示例股',300,300,10,'2026-10-01')"
                )
            bars = [dict(date="2026-10-22", close=10.2, high=10.5, low=9.9, prev_close=10.0)] * 10
            env = dict(date="2026-10-22", environment=dict(traffic_light="yellow"))
            fake_mon = {
                "total": 1,
                "items": [],
                "by_code": {
                    "600000": {
                        "thscode": "600000.SH",
                        "code": "600000",
                        "monitor_type": 1,
                        "monitor_label": "严重异动",
                        "start_date_ms": 1,
                        "end_date_ms": 2,
                    }
                },
            }
            fake_stats = {
                "trade_date": "2026-10-22",
                "seal_rate": 0.68,
                "open_stock_count": 20,
                "limit_up_stock_count": 42,
                "touched_limit_up_stock_count": 62,
                "exact_boards": [],
            }
            with patch("cn_execution_plan.build_cockpit_payload", return_value=env):
                plan = exec_plan.build_execution_plan(
                    store,
                    "paper",
                    loader=lambda sym: bars,
                    monitor_provider=lambda: fake_mon,
                    stats_provider=lambda: fake_stats,
                )
            self.assertEqual(plan["positions"][0]["warning"], "REGULATORY_MONITOR")
            self.assertEqual(plan["positions"][0]["regulatory_monitor"]["monitor_label"], "严重异动")
            self.assertIn("严重异动", plan["positions"][0]["action"])
            self.assertTrue(plan["hithink_official"]["monitor_available"])
            self.assertEqual(plan["hithink_official"]["monitored_holdings"], ["600000"])
            self.assertAlmostEqual(plan["hithink_official"]["limit_up_statistics"]["seal_rate"], 0.68)

    def test_load_api_key_export_prefix_and_oserror_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "hithink.env"
            env_file.write_text('export HITHINK_FINANCE_API_KEY="exported_key"\n', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(hdata.load_api_key(env_file), "exported_key")
                with patch.object(Path, "read_text", side_effect=OSError("permission denied")):
                    self.assertIsNone(hdata.load_api_key(env_file))
                    self.assertIsNone(client.fetch_limit_up_statistics(env_path=env_file))

    def test_download_market_dump_sanitizes_presigned_url_errors(self):
        secret_url = "https://oss.example.invalid/dump.parquet?OSSAccessKeyId=AK123&Signature=SECRET_SIG_VALUE"
        calls = {"n": 0}

        def fake_urlopen(req, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeHTTPResponse({"code": 0, "data": {"presigned_url": secret_url}})
            raise OSError(f"Forbidden fetching {secret_url}")

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            with patch.dict(os.environ, {"HITHINK_FINANCE_API_KEY": "dummy_key"}, clear=True), patch(
                "cn_hithink_data.urlopen", side_effect=fake_urlopen
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    hdata.download_market_dump("daily-k", cache_dir=cache_dir, force=True)
            msg = str(ctx.exception)
            self.assertNotIn("SECRET_SIG_VALUE", msg)
            self.assertNotIn("oss.example.invalid", msg)
            self.assertNotIn("AK123", msg)
            self.assertEqual(list(cache_dir.iterdir()), [])

    def test_cached_call_negative_ttl_prevents_repeated_outage_calls(self):
        client.clear_cache()
        calls = {"n": 0}

        def failing():
            calls["n"] += 1
            return None

        self.assertIsNone(client.cached_call("neg_test", failing, ttl=300.0, negative_ttl=60.0))
        self.assertIsNone(client.cached_call("neg_test", failing, ttl=300.0, negative_ttl=60.0))
        self.assertEqual(calls["n"], 1)

    def test_execution_plan_passes_date_to_limit_up_statistics(self):
        from datetime import date as Date
        today_str = Date.today().isoformat()
        seen = {}

        def fake_stats(date=None, timeout=3.0):
            seen["date"] = date
            return {"trade_date": date, "seal_rate": 0.70, "open_stock_count": 10, "limit_up_stock_count": 30, "touched_limit_up_stock_count": 40, "exact_boards": []}

        with tempfile.TemporaryDirectory() as tmp:
            store = CNResearch(Path(tmp) / "cn.sqlite3")
            env = dict(date=today_str, environment=dict(traffic_light="yellow"))
            with patch("cn_execution_plan.build_cockpit_payload", return_value=env), patch(
                "cn_execution_plan.fetch_abnormal_monitor_list", return_value=None
            ), patch("cn_execution_plan.fetch_limit_up_statistics", side_effect=fake_stats):
                client.clear_cache()
                plan = exec_plan.build_execution_plan(store, "paper", loader=lambda sym: [])
            self.assertEqual(seen.get("date"), today_str)
            self.assertEqual(plan["hithink_official"]["limit_up_statistics"]["trade_date"], today_str)

    def test_dual_track_zero_signal_equivalence_and_immediate_attack_redeploy(self):
        import cn_etf_slow_trend as etf_slow

        n_days = 80
        days = [f"2025-01-{i+1:02d}" if i < 31 else f"2025-02-{i-30:02d}" if i < 59 else f"2025-03-{i-58:02d}" for i in range(n_days)]
        frames = {}
        for c in (*etf_slow.ATTACK, etf_slow.BOND):
            frames[c] = {}
            for i, d in enumerate(days):
                wiggle = 0.01 if i % 2 == 0 else -0.01
                if c == "sh518880":
                    px = round(4.0 + i * 0.03 + wiggle, 3)
                elif c == "sh510300":
                    px = round(3.5 + i * 0.02 + wiggle, 3)
                elif c == etf_slow.BOND:
                    px = round(100.0 - i * 0.01 + wiggle, 3)
                else:
                    px = round(5.0 - i * 0.01 + wiggle, 3)
                frames[c][d] = {"": (px, px), "qfq": (px, px)}

        period = (days[60], days[-1])

        # 1) Strict equivalence with ETF_ONLY when there are zero stock signals across all modes.
        for mode in ("retail", "no_minimum", "theory"):
            etf_only = v3lab.simulate_etf_only(days, frames, period, mode)
            dual_zero = v3lab.simulate_dual_track_portfolio(
                days, frames, {}, {}, {}, period, v3lab.S_SWING, mode
            )
            for key in ("total_return", "annualized", "with_cash_repo", "max_drawdown", "sharpe", "trades", "fees"):
                self.assertEqual(dual_zero[key], etf_only[key], f"Mismatch for {mode}.{key}")

        # 2) Non-mod-15 sniper exit immediately re-deploys attack ETF sleeve on next session without churning defense sleeve.
        # Entry at i=62 (signal on i=61), hard-stop exit at i=63 (not mod-15), attack ETF re-bought at i=64 (not mod-15!).
        stock_bars = {
            days[61]: {"600001.SH": dict(o=10.0, h=10.2, l=9.9, c=10.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.0, ma10=1.0, ma20=1.0)},
            days[62]: {"600001.SH": dict(o=10.1, h=10.2, l=10.0, c=10.1, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.01, ma10=1.0, ma20=1.0)},
            days[63]: {"600001.SH": dict(o=9.2, h=9.3, l=9.1, c=9.2, prev_close=10.1, div_cash=0, bonus=0, rights=0, ref_exact=10.1, up=11.11, dn=9.09, idx=0.92, ma10=0.98, ma20=0.98)},
        }
        stock_sigs = {
            days[61]: [{"thscode": "600001.SH", "score": 99.0, "kind": "auction_band", "min_open_pct": -1.5, "max_open_pct": 3.5}]
        }
        sent = {d: {"light": "green"} for d in days}

        dual = v3lab.simulate_dual_track_portfolio(
            days, frames, stock_bars, stock_sigs, sent, period, v3lab.S_SWING, "retail"
        )
        self.assertEqual(dual["sniper_trades"], 1)
        # Only 1 ETF sell (attack sleeve on i=62); defense sleeve untouched!
        self.assertEqual(dual["etf_trades"], 1)
        # Attack ETF was immediately re-deployed on i=64 (not left ~50% idle until i=75).
        self.assertLess(dual["avg_idle_cash_pct"], 0.15)
        # Exact retail fee count: 2 initial ETF buys (¥10) + 1 attack sell (¥5) + 1 stock buy (¥5) + 1 stock sell (¥5+stamp) + 1 attack re-buy (¥5) < ¥35.
        self.assertGreaterEqual(dual["fees"], 30.0)
        self.assertLess(dual["fees"], 35.0)


if __name__ == "__main__":
    unittest.main()

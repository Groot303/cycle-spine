"""Offline deterministic unit tests for v4 capital behavior store, lab, and strategy-lab integration.

Strictly offline: never accesses the network or reads any local API credentials.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import cn_capital_v4_lab as v4lab
import cn_capital_v4_store as v4store
import cn_etf_slow_trend as etf_slow
import cn_execution_plan as exec_plan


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


class V4StoreTests(unittest.TestCase):
    def test_parse_anomaly_link_and_timestamp(self):
        self.assertEqual(
            v4store.parse_anomaly_link(
                "https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=17&thsHqCode=600376&date=2026-12-16"
            ),
            ("600376.SH", "600376", "2026-12-16"),
        )
        self.assertEqual(
            v4store.parse_anomaly_link(
                "https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=33&thsHqCode=002547&date=2026-12-16"
            ),
            ("002547.SZ", "002547", "2026-12-16"),
        )
        self.assertEqual(
            v4store.parse_anomaly_link(
                "https://flow.10jqka.com.cn/app/anomaly_analysis/?marketId=151&thsHqCode=920001&date=2026-12-16"
            ),
            ("920001.BJ", "920001", "2026-12-16"),
        )
        self.assertEqual(v4store.parse_anomaly_link(""), (None, None, None))

        # 2026-12-16 09:25:03 CST = 1797384303000 ms
        d_str, t_str = v4store.ts_ms_to_cst_date_time(1797384303000)
        self.assertEqual(d_str, "2026-12-16")
        self.assertEqual(t_str, "09:25:03")

    def test_resumable_fetch_and_quota_graceful_stop(self):
        calls: list[str] = []

        def fake_opener(req, timeout=20):
            url = req.full_url
            calls.append(url)
            if "auction-opportunity-dates" in url:
                return _FakeHTTPResponse({"code": 0, "data": {"dates": ["2026-06-01", "2026-06-02"]}})
            if "auction-stock-opportunities" in url:
                return _FakeHTTPResponse(
                    {
                        "code": 0,
                        "data": {
                            "item": [
                                {
                                    "thscode": "600519.SH",
                                    "ticker": "600519",
                                    "name": "贵州茅台",
                                    "warn_type": "68713",
                                    "warn_name": "竞价抢筹",
                                    "warn_timestamp": 1797384303000,
                                    "bid_price": 20.5,
                                    "bid_change_ratio": 0.03,
                                    "bid_amount": 5e7,
                                    "previous_amount": 5e8,
                                    "grade": "4",
                                }
                            ],
                            "pagination": {"page": 1, "size": 20, "total": 1, "has_next": False},
                        },
                    }
                )
            if "dragon-tiger-list" in url and "board_type=org" in url:
                return _FakeHTTPResponse(
                    {
                        "code": 0,
                        "data": {
                            "stock_items": [
                                {
                                    "thscode": "000001.SZ",
                                    "ticker": "000001",
                                    "name": "平安银行",
                                    "org_net_value": 5e7,
                                    "net_value": 4e7,
                                    "org_net_rate": 0.05,
                                    "range_days": 1,
                                    "concept_list": [{"name": "AI算力"}],
                                }
                            ]
                        },
                    }
                )
            if "dragon-tiger-list" in url and "board_type=hot_money" in url:
                # Simulate hitting daily quota mid-run!
                return _FakeHTTPResponse({"code": 4002, "message": "daily quota exceeded"})
            return _FakeHTTPResponse({"code": 0, "data": {}})

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "v4.sqlite"
            cli = v4store.HithinkV4Client(api_key="dummy_test_key", min_interval=0.0, opener=fake_opener)
            summary = v4store.fetch_all_v4_datasets(
                ["2026-06-01", "2026-06-02"],
                db_path=db,
                client=cli,
                auction_pages=1,
                max_workers=1,
                verbose=False,
            )
            self.assertTrue(summary["exists"])
            self.assertTrue(summary["last_fetch_summary"]["quota_stopped"])
            self.assertEqual(summary["datasets"]["auction_opps"]["days"], 2)
            self.assertEqual(summary["datasets"]["lhb_org"]["days"], 2)
            # Ensure the dummy API key never leaked into SQLite metadata or fetch_log.
            raw_bytes = db.read_bytes()
            self.assertNotIn(b"dummy_test_key", raw_bytes)

            # Second run resumes cleanly and skips already-completed auction_opps & lhb_org!
            prev_calls = len(calls)
            cli2 = v4store.HithinkV4Client(api_key="dummy_test_key", min_interval=0.0, opener=fake_opener)
            v4store.fetch_all_v4_datasets(
                ["2026-06-01", "2026-06-02"],
                db_path=db,
                client=cli2,
                auction_pages=1,
                max_workers=1,
                verbose=False,
            )
            new_urls = calls[prev_calls:]
            self.assertFalse(any("auction-stock-opportunities" in u for u in new_urls))
            self.assertFalse(any("board_type=org" in u for u in new_urls))


class V4CausalityAndSignalTests(unittest.TestCase):
    def test_preopen_auction_filter_rejects_intraday_and_bearish(self):
        rows = [
            # Valid 09:25 bullish alert
            {"thscode": "600001.SH", "warn_hhmmss": "09:25:02", "warn_name": "竞价抢筹", "bid_change_ratio": 0.032, "bid_amount": 3e7, "previous_amount": 3e8, "grade": "4"},
            # Post-09:25 intraday alert -> MUST be rejected (zero lookahead!)
            {"thscode": "600002.SH", "warn_hhmmss": "09:31:10", "warn_name": "急速上涨", "bid_change_ratio": 0.055, "bid_amount": 5e7, "previous_amount": 3e8, "grade": "4"},
            # Exact boundary 09:26:00 -> MUST be rejected
            {"thscode": "600003.SH", "warn_hhmmss": "09:26:00", "warn_name": "竞价抢筹", "bid_change_ratio": 0.03, "bid_amount": 2e7, "previous_amount": 2e8, "grade": "3"},
            # Bearish alert at 09:25 -> MUST be rejected
            {"thscode": "600004.SH", "warn_hhmmss": "09:25:02", "warn_name": "竞价砸盘", "bid_change_ratio": -0.04, "bid_amount": 4e7, "previous_amount": 2e8, "grade": "4"},
            # Negative bid change -> MUST be rejected
            {"thscode": "600005.SH", "warn_hhmmss": "09:25:02", "warn_name": "竞价抢筹", "bid_change_ratio": -0.01, "bid_amount": 4e7, "previous_amount": 2e8, "grade": "4"},
        ]
        filtered = v4lab.filter_preopen_bullish_auctions(rows)
        self.assertEqual(set(filtered.keys()), {"600001.SH"})

    def test_catalyst_clusters_exclude_bearish_and_generic_boilerplate(self):
        anomalies = [
            # 4 distinct A-shares with real thematic catalyst "商业航天"
            {"thscode": "600101.SH", "tag_code": "LIMIT_UP", "keywords": ["商业航天", "此前涨幅较大"]},
            {"thscode": "600102.SH", "tag_code": "SHARP_RISE", "keywords": ["商业航天", "龙虎榜"]},
            {"thscode": "000103.SZ", "tag_code": "LIMIT_UP", "keywords": ["商业航天"]},
            {"thscode": "300104.SZ", "tag_code": "SHARP_RISE", "keywords": ["商业航天"]},
            # Duplicate row for same stock should not double-count
            {"thscode": "600101.SH", "tag_code": "SHARP_RISE", "keywords": ["商业航天"]},
            # Bearish LIMIT_DOWN rows should NEVER contribute to bullish catalyst cluster
            {"thscode": "600201.SH", "tag_code": "LIMIT_DOWN", "keywords": ["退市风险", "机器人"]},
            {"thscode": "600202.SH", "tag_code": "SHARP_FALL", "keywords": ["机器人"]},
            # Single-stock rumor (cluster size = 1)
            {"thscode": "600301.SH", "tag_code": "LIMIT_UP", "keywords": ["单票小作文"]},
        ]
        kw_counts, stock_best = v4lab.compute_catalyst_clusters(anomalies)
        self.assertEqual(kw_counts.get("商业航天"), 4)
        self.assertNotIn("此前涨幅较大", kw_counts)
        self.assertNotIn("龙虎榜", kw_counts)
        self.assertNotIn("机器人", kw_counts)
        self.assertEqual(kw_counts.get("单票小作文"), 1)
        self.assertEqual(stock_best["600101.SH"][0], 4)
        self.assertEqual(stock_best["600101.SH"][1], "商业航天")

    def test_retail_lhasa_filter_and_crowding_contrarian_filter(self):
        self.assertTrue(v4lab.is_retail_lhasa_seat("东方财富证券股份有限公司拉萨团结路第一证券营业部"))
        self.assertTrue(v4lab.is_retail_lhasa_seat("拉萨东环路"))
        self.assertFalse(v4lab.is_retail_lhasa_seat("深南东路"))
        self.assertFalse(v4lab.is_retail_lhasa_seat("章盟主"))

        prior_bars = {
            "600001.SH": dict(c=20.0, turnover=5e8, age=100, idx=1.2, ma20=1.0),
            "600002.SH": dict(c=20.0, turnover=5e8, age=100, idx=1.2, ma20=1.0),
            "600003.SH": dict(c=20.0, turnover=5e8, age=100, idx=1.2, ma20=1.0),
            "600004.SH": dict(c=20.0, turnover=5e8, age=100, idx=1.2, ma20=1.0),
        }
        # 600001 is crowded Top-2 on T-1 & Top-4 on T-2; 600002 is uncrowded (#18)
        hot_t1 = {"600001.SH": 2, "600002.SH": 18}
        hot_t2 = {"600001.SH": 4}
        lhb_org = {
            "600001.SH": {"org_net_value": 8e7, "net_value": 7e7, "org_net_rate": 0.08, "concepts": ["光模块"]},
            "600002.SH": {"org_net_value": 8e7, "net_value": 7e7, "org_net_rate": 0.08, "concepts": ["光模块"]},
        }
        lhb_hot = {
            "600001.SH": {"hot_money_net_value": 6e7, "net_value": 5e7, "hot_money_net_rate": 0.06, "seat_count": 2},
            "600002.SH": {"hot_money_net_value": 6e7, "net_value": 5e7, "hot_money_net_rate": 0.06, "seat_count": 2},
        }
        anomalies = [
            {"thscode": code, "tag_code": "LIMIT_UP", "keywords": ["光模块"]}
            for code in ("600001.SH", "600002.SH", "600003.SH", "600004.SH")
        ]
        auctions = [
            {"thscode": "600001.SH", "warn_hhmmss": "09:25:02", "warn_name": "竞价抢筹", "bid_change_ratio": 0.03, "bid_amount": 4e7, "previous_amount": 4e8, "grade": "4"},
            {"thscode": "600002.SH", "warn_hhmmss": "09:25:02", "warn_name": "竞价抢筹", "bid_change_ratio": 0.03, "bid_amount": 4e7, "previous_amount": 4e8, "grade": "4"},
        ]
        sigs = v4lab.build_signals_for_day(
            exec_day="2026-06-10",
            prior_bars=prior_bars,
            v3_sent_t1={"light": "yellow", "limit_down_count": 5},
            official_lu_t1={"seal_rate": 0.72},
            lhb_org_t1=lhb_org,
            lhb_hot_t1=lhb_hot,
            hot_t1=hot_t1,
            hot_t2=hot_t2,
            anomaly_t1=anomalies,
            auction_t=auctions,
        )
        # Crowded 600001.SH must be blocked in all 4 strategies; uncrowded 600002.SH passes!
        for strat in v4lab.V4_STRATEGIES:
            codes = [s["thscode"] for s in sigs[strat]]
            self.assertNotIn("600001.SH", codes, f"{strat} failed to block crowded Top-5 stock")
            self.assertIn("600002.SH", codes, f"{strat} missed valid uncrowded stock")


class V4SimulationAndGateTests(unittest.TestCase):
    def test_one_word_rejection_and_t_plus_one_limit_down_lock(self):
        days = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"]
        bars = {
            "2026-06-01": {
                "600010.SH": dict(o=10.0, h=10.2, l=9.9, c=10.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.0, ma10=1.0, ma20=1.0),
                "600011.SH": dict(o=10.0, h=10.2, l=9.9, c=10.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.0, ma10=1.0, ma20=1.0),
            },
            "2026-06-02": {
                # 600010 opens one-word limit-up -> MUST be rejected in retail mode!
                "600010.SH": dict(o=11.0, h=11.0, l=11.0, c=11.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.1, ma10=1.0, ma20=1.0),
                # 600011 opens +2% -> fillable
                "600011.SH": dict(o=10.2, h=10.5, l=10.1, c=10.3, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.03, ma10=1.0, ma20=1.0),
            },
            "2026-06-03": {
                # 600011 locked limit-down -> cannot sell today, must carry over!
                "600011.SH": dict(o=9.27, h=9.27, l=9.27, c=9.27, prev_close=10.3, div_cash=0, bonus=0, rights=0, ref_exact=10.3, up=11.33, dn=9.27, idx=0.927, ma10=1.0, ma20=1.0),
            },
            "2026-06-04": {
                # Opens lower and unlocked -> forced exit executes here!
                "600011.SH": dict(o=9.0, h=9.2, l=8.9, c=9.1, prev_close=9.27, div_cash=0, bonus=0, rights=0, ref_exact=9.27, up=10.2, dn=8.34, idx=0.91, ma10=0.98, ma20=0.98),
            },
        }
        sigs = {
            "2026-06-02": [
                {"thscode": "600010.SH", "score": 99.0, "kind": "auction_band", "min_open_pct": 1.0, "max_open_pct": 10.5},
                {"thscode": "600011.SH", "score": 88.0, "kind": "auction_band", "min_open_pct": 1.0, "max_open_pct": 6.0},
            ]
        }
        sent = {d: {"light": "yellow"} for d in days}
        res_retail = v4lab.simulate_v4_strategy(
            days, bars, sigs, sent, ("2026-06-01", "2026-06-04"), v4lab.S_HOT_AUCTION, "retail"
        )
        self.assertEqual(res_retail["unfilled_one_word_fast_board"], 1)
        self.assertEqual(res_retail["filled_count"], 1)
        self.assertEqual(res_retail["trades"], 1)
        self.assertLess(res_retail["total_return"], 0.0)

    def test_v4_dual_track_zero_signal_equivalence_and_redeploy(self):
        n_days = 80
        days = [f"2026-01-{i+1:02d}" if i < 31 else f"2026-02-{i-30:02d}" if i < 59 else f"2026-03-{i-58:02d}" for i in range(n_days)]
        frames = {}
        for c in (*etf_slow.ATTACK, etf_slow.BOND):
            frames[c] = {}
            for i, d in enumerate(days):
                wiggle = 0.01 if i % 2 == 0 else -0.01
                px = round((4.0 + i * 0.03 if c == "sh518880" else 3.5 + i * 0.02 if c == "sh510300" else 100.0 - i * 0.01 if c == etf_slow.BOND else 5.0 - i * 0.01) + wiggle, 3)
                frames[c][d] = {"": (px, px), "qfq": (px, px)}

        period = (days[60], days[-1])
        for mode in ("retail", "no_minimum", "theory"):
            etf_only = v4lab.simulate_etf_only(days, frames, period, mode)
            dual_zero = v4lab.simulate_v4_dual_track(
                days, frames, {}, {}, {}, period, v4lab.S_INST_CATALYST, mode
            )
            for key in ("total_return", "annualized", "with_cash_repo", "max_drawdown", "sharpe", "trades", "fees"):
                self.assertEqual(dual_zero[key], etf_only[key], f"Mismatch for {mode}.{key}")

        # Single sniper trade on i=62 -> hard stop exit on i=63 -> immediate attack ETF redeploy on i=64.
        stock_bars = {
            days[61]: {"600001.SH": dict(o=10.0, h=10.2, l=9.9, c=10.0, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.0, ma10=1.0, ma20=1.0)},
            days[62]: {"600001.SH": dict(o=10.1, h=10.2, l=10.0, c=10.1, prev_close=10.0, div_cash=0, bonus=0, rights=0, ref_exact=10.0, up=11.0, dn=9.0, idx=1.01, ma10=1.0, ma20=1.0)},
            days[63]: {"600001.SH": dict(o=9.2, h=9.3, l=9.1, c=9.2, prev_close=10.1, div_cash=0, bonus=0, rights=0, ref_exact=10.1, up=11.11, dn=9.09, idx=0.92, ma10=0.98, ma20=0.98)},
        }
        stock_sigs = {
            days[62]: [{"thscode": "600001.SH", "score": 99.0, "kind": "auction_band", "min_open_pct": -2.0, "max_open_pct": 5.0}]
        }
        dual = v4lab.simulate_v4_dual_track(
            days, frames, stock_bars, stock_sigs, {}, period, v4lab.S_INST_CATALYST, "retail"
        )
        self.assertEqual(dual["sniper_trades"], 1)
        self.assertEqual(dual["etf_trades"], 1)
        self.assertLess(dual["avg_idle_cash_pct"], 0.15)

    def test_promotion_gate_strict_thresholds(self):
        passing = {
            "IS_H1": {"retail": {"total_return": 0.08}},
            "OOS_H2": {"retail": {"total_return": 0.09, "annualized": 0.19, "max_drawdown": 0.08, "payoff": 1.75, "trades": 12}},
        }
        g_pass = v4lab.evaluate_v4_promotion_gate(passing)
        self.assertEqual(g_pass["rating"], "CANDIDATE_READY")
        self.assertTrue(g_pass["paper_eligible"])
        self.assertFalse(g_pass["live_eligible"])

        # Negative IS_H1 fails immediately even if OOS_H2 looks stellar
        fail_h1 = {
            "IS_H1": {"retail": {"total_return": -0.01}},
            "OOS_H2": passing["OOS_H2"],
        }
        g_fail = v4lab.evaluate_v4_promotion_gate(fail_h1)
        self.assertEqual(g_fail["rating"], "RESEARCH_ONLY")
        self.assertFalse(g_fail["paper_eligible"])
        self.assertFalse(g_fail["live_eligible"])

        # Low trade count (< 10) fails
        fail_trades = {
            "IS_H1": passing["IS_H1"],
            "OOS_H2": {"retail": {**passing["OOS_H2"]["retail"], "trades": 9}},
        }
        self.assertEqual(v4lab.evaluate_v4_promotion_gate(fail_trades)["rating"], "RESEARCH_ONLY")

    def test_strategy_lab_exposes_v4_capital_when_report_exists(self):
        payload = exec_plan.lab()
        self.assertIn("v4_capital", payload)
        if payload["v4_capital"] is not None:
            v4 = payload["v4_capital"]
            self.assertEqual(v4["schema_version"], 4)
            for s in v4lab.V4_STRATEGIES:
                self.assertIn(s, v4["strategies"])
                self.assertFalse(v4["strategies"][s]["promotion_gate"]["live_eligible"])
            self.assertIn(v4lab.S_DUAL_V4, v4["dual_track"]["tracks"])


if __name__ == "__main__":
    unittest.main()

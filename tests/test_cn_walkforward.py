import unittest
from cn_strategies_v2 import regime
from cn_walkforward_lab import metrics


class WalkforwardTests(unittest.TestCase):
    def test_market_requires_breadth_and_index_confirmation(self):
        self.assertEqual(regime(.60, 2), "green")
        self.assertEqual(regime(.40, 2), "yellow")
        self.assertEqual(regime(.20, 3), "red")

    def test_drawdown_includes_starting_capital(self):
        result = metrics([100, 90, 99], [-10, 9])
        self.assertAlmostEqual(result["max_drawdown"], .1)
        self.assertAlmostEqual(result["payoff"], .9)
        self.assertEqual(result["trades"], 2)

    def test_stock_delist_key_preserves_exchange(self):
        from cn_history_store import delist_dates
        rows=[["sh.000983","","","2023-01-01","2"],["sz.000983","","","","1"],
              ["sh.600001","","","2010-01-01","1"]]
        self.assertEqual(delist_dates(rows),{"sh.600001":"2010-01-01"})

    def test_legacy_and_paper_permissions(self):
        from cn_execution_plan import lab,build_execution_plan
        from cn_research import CNResearch
        from unittest.mock import patch
        from pathlib import Path
        import tempfile
        info=lab()
        self.assertEqual(info["baseline"]["strategies"]["S3_AUCTION_WEAK_TO_STRONG"]["rating"],"LEGACY_WATCH")
        research=info["baseline"]["walkforward"]
        research.update(as_of="2026-12-17",summary={"fixture":{"rating":"CANDIDATE_READY"}},
            candidates=[dict(code="600001",strategy="fixture",family="fixture",score=1,close=10,
            signal=dict(kind="auction_band",min_open_pct=1,max_open_pct=2))])
        with tempfile.TemporaryDirectory() as tmp, patch("cn_execution_plan.lab",return_value=info), patch(
                "cn_execution_plan.build_cockpit_payload",return_value=dict(date=research["as_of"],environment=dict(traffic_light="green"))):
            store=CNResearch(Path(tmp)/"plan.sqlite")
            for mode,count in [("paper",1),("live",0)]:
                self.assertEqual(len(build_execution_plan(store,mode,loader=lambda s:[])["candidates"]),count)

    def test_weekly_etf_trade_cost(self):
        from cn_etf_rotation import simulate
        days=[str(i).zfill(3) for i in range(31)]
        prices=[1+i*.01 for i in range(25)]+[1.25]*4+[.8,.8]
        frame={d:{"":(p,p),"qfq":(p,p)} for d,p in zip(days,prices)}
        result=simulate((days,{"fund":frame}),(days[25],days[30]),"retail")
        self.assertEqual(result["fees"],10)
        self.assertEqual(result["trades"],1)
        self.assertGreater(result["with_cash_repo"],result["total_return"])

    def test_active_stock_survives_legacy_delist_collision(self):
        from cn_walkforward_lab import confirmed_delist
        self.assertFalse(confirmed_delist("2026-12-17","2024-05-01","2026-12-17"))
        self.assertFalse(confirmed_delist("2023-12-29","2025-05-01","2023-12-29"))

    def test_slow_trend_fallback_and_combined_bond_lot(self):
        from cn_etf_slow_trend import ATTACK,BOND,targets,simulate
        features={c:(-1,False,False) for c in (*ATTACK,BOND)}
        self.assertEqual(targets(features),(BOND,BOND))
        days=[str(i).zfill(3) for i in range(80)]
        frames={c:{d:{"":(110,110),"qfq":(110,110)} for d in days} for c in features}
        out=simulate(days,frames,(days[60],days[-1]),"retail")
        self.assertEqual(out["fees"],5)
        self.assertEqual(out["trades"],0)
        self.assertAlmostEqual(out["curve"][-1][1],13751.15-11-5)

    def test_risk_adjusted_selection_requires_both_trends(self):
        from cn_etf_slow_trend import ATTACK,BOND,targets
        f={c:(0,False,False) for c in (*ATTACK,BOND)}
        f.update(sh510300=(5,True,False),sh518880=(2,True,True),sh511220=(1,True,True))
        self.assertEqual(targets(f),("sh518880",BOND))

    def test_defense_has_first_claim_on_gold(self):
        from cn_etf_slow_trend import ATTACK,BOND,targets
        features={c:(0,False,False) for c in (*ATTACK,BOND)}
        features.update(sh518880=(5,True,True),sz159915=(3,True,True))
        self.assertEqual(targets(features),("sh518880","sz159915"))

    def test_additive_adjustment_ignores_overnight_gap(self):
        from cn_etf_actions import actions
        prior={"":(10,10),"qfq":(8,8)}
        self.assertEqual(actions(prior,11,9,1),(1,0))
        self.assertEqual(actions(prior,11,9.1,1),(1,.1))
        self.assertEqual(actions({"":(20,20),"qfq":(10,10)},11,11,2),(2,0))

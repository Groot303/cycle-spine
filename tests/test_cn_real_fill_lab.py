import tempfile
import unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from cn_execution_plan import risk
from cn_execution_routes import execution_router
from cn_real_fill_sim import RetailAccount, RetailAccountProfile, price_limits
from cn_research import CNResearch
from cn_strategies import candidate, STRATEGIES


class Simulation(unittest.TestCase):
    def setUp(self):
        self.a=RetailAccount()
        self.bar=dict(open=10.,low=9.8,high=10.5,close=10.,prev_close=10.,turnover_pct=3.)
        self.sig=dict(kind="intraday_pullback",target_price=10)

    def buy(self,signal=None,**bar):
        return self.a.buy("600000","2026-01-05",dict(self.bar,**bar),signal or self.sig)

    def test_limits(self):
        for code,rate in [("301001",20),("688001",20),("920001",30),("430001",30),("600001",10)]:
            self.assertEqual(price_limits(code,100),(100-rate,100+rate))
        self.assertEqual(price_limits("600000",10.1,True),(9.60,10.61))

    def test_board_and_auction(self):
        for sig in [dict(kind="overnight_board"),dict(kind="turnover_board")]:
            self.assertEqual(self.buy(sig,open=11,low=11,high=11),"UNFILLED_ONE_WORD")
            self.assertEqual(self.buy(sig,open=11,low=10,high=11,turnover_pct=.5),"UNFILLED_ONE_WORD")
            self.assertEqual(self.buy(sig),"UNFILLED_NO_TRIGGER")
        auction=dict(kind="auction_band",min_open_pct=1.5,max_open_pct=6.)
        self.assertEqual(self.buy(auction),"UNFILLED_OUT_OF_BAND")
        self.assertEqual(self.buy(auction,open=10.15),"FILLED")

    def test_lock_and_fees(self):
        self.assertEqual(self.buy(),"FILLED")
        p=self.a.positions["600000"]
        self.assertEqual(p["shares"],600)
        self.assertEqual(self.a.fees,5)
        locked=dict(self.bar,open=9,high=9,low=9)
        self.assertEqual(self.a.exit_on_bar("600000","2026-01-05",locked),"HELD_T_PLUS_ONE")
        self.assertEqual(self.a.exit_on_bar("600000","2026-01-06",locked),"HELD_LOCKED_LIMIT_DOWN")
        self.assertEqual(self.a.exit_on_bar("600000","2026-01-07",self.bar),"SOLD")
        self.assertGreater(self.a.fees,10)
        self.assertEqual(RetailAccountProfile(min_commission=0).fee(1000),.25)

    def test_circuit_and_trailing(self):
        self.buy()
        self.a.close_session({"600000":dict(self.bar,close=11.5)})
        self.assertGreater(self.a.positions["600000"]["stop"],10.7)
        self.a.close_session({"600000":dict(self.bar,close=9)})
        self.assertEqual(self.a.cooldown,3)
        self.assertEqual(self.a.buy("600001","2026-01-06",self.bar,self.sig),"UNFILLED_ACCOUNT")

    def test_risk_and_strategy_gates(self):
        bars=[dict(self.bar,date="2026-01-06",volume=100)]*20
        for strategy in STRATEGIES:
            self.assertIsNone(candidate("600000",bars,strategy,"red"))
        p=dict(code="600000",cost_price=9,shares=700,entry_date="2026-01-05")
        lines=risk(p,bars,13751)
        self.assertEqual(lines["warning"],"OVERWEIGHT")
        self.assertGreater(lines["breakout_hold_price"],self.bar["high"])


class LedgerAPI(unittest.TestCase):
    def test_permissions_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=CNResearch(Path(tmp)/"cn.sqlite3")
            app=FastAPI()
            token=""
            app.include_router(execution_router(store,lambda:token))
            client=TestClient(app)
            body=dict(account_mode="paper",code="600001",name="示例",shares=100,
                      available_shares=0,cost_price=10,entry_date="2026-01-05")
            url="/api/cn/positions"
            self.assertEqual(client.post(url,json=body).status_code,403)
            token="key"
            self.assertEqual(client.post(url,json=body).status_code,401)
            headers={"x-api-token":token}
            self.assertEqual(client.post(url,json=body,headers=headers).status_code,200)
            self.assertEqual(client.get(url+"?mode=live",headers=headers).json(),[])
            for endpoint in ("positions","execution-plan","trades"):
                denied=client.get("/api/cn/"+endpoint+"?mode=live")
                self.assertEqual(denied.status_code,401)
                self.assertEqual(denied.headers["cache-control"],"no-store")
            self.assertEqual(client.get(url).headers["cache-control"],"no-store")
            row=client.get(url).json()[0]
            self.assertEqual(client.delete(url+"/"+str(row["id"])).status_code,401)
            self.assertEqual(client.delete(url+"/"+str(row["id"]),headers=headers).status_code,200)


class ExecutionSheet(unittest.TestCase):
    def test_red_light_and_ledger_risk(self):
        from unittest.mock import patch
        from cn_execution_plan import build_execution_plan
        with tempfile.TemporaryDirectory() as tmp:
            store=CNResearch(Path(tmp)/"cn.sqlite3")
            with store.db() as db:
                db.execute("INSERT INTO cn_positions(account_mode,code,shares,cost_price,entry_date) VALUES ('live','600000',700,10,'2026-10-01')")
            bars=[dict(date="2026-10-22",close=10,high=10.5,low=9.8,prev_close=10)]*10
            env=dict(date="2026-10-22",environment=dict(traffic_light="red"))
            with patch("cn_execution_plan.build_cockpit_payload",return_value=env):
                plan=build_execution_plan(store,"live",loader=lambda symbol:bars)
            self.assertEqual(plan["candidates"],[])
            self.assertEqual(plan["positions"][0]["warning"],"OVERWEIGHT")
            self.assertEqual(plan["exposure_limit"],0)
            self.assertEqual(plan["equity"],13751.15)


class AuditRegression(unittest.TestCase):
    def test_theoretical_gap_and_auction(self):
        account=RetailAccount(RetailAccountProfile(min_commission=0,commission_rate=0,
            stamp_duty_sell=0,slippage_bps=0),frictionless=True)
        bar=dict(open=10.,close=10.,high=10.,low=10.,prev_close=10.,turnover_pct=None)
        band=dict(kind="auction_band",min_open_pct=1.5,max_open_pct=6)
        self.assertEqual(account.buy("600000","01",bar,band),"UNFILLED_OUT_OF_BAND")
        account.buy("600000","01",bar,dict(kind="intraday_pullback",target_price=10))
        shares=account.positions["600000"]["shares"]
        account.exit_on_bar("600000","02",dict(bar,open=9.,high=9.,low=9.))
        self.assertEqual(account.results,[-shares])

    def test_peak_and_inactive_trail(self):
        p=dict(cost_price=10,shares=100,entry_date="01",code="600000")
        day=dict(date="01",close=10.,high=11.5,low=9.9,prev_close=10)
        self.assertIsNone(risk(p,[day],13751)["trail_or_breakeven_price"])
        self.assertEqual(risk(p,[day,dict(day,date="02")],13751)["trail_or_breakeven_price"],10.93)
        self.assertEqual(risk(p,[day],13751)["hard_stop_price"],9.5)

    def test_board_rules(self):
        self.assertEqual(price_limits("689001",10,True),(8,12))
        self.assertEqual(price_limits("920001",10,True),(7,13))
        account=RetailAccount()
        bar=dict(open=10.9,high=11,low=10.86,close=11,prev_close=10,turnover_pct=None)
        self.assertEqual(account.buy("600000","01",bar,dict(kind="turnover_board")),"UNFILLED_FAST_BOARD")

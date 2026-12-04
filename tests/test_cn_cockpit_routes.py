import tempfile
from datetime import timedelta
from unittest.mock import patch
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cn_research import CNResearch
from cn_routes import research_router
from tests.test_cn_research import Calendar, Clock, Source


class CockpitRoutesTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock=Clock()
        self.store=CNResearch(Path(tmp.name)/'cn.sqlite3',Source(clock),Calendar(),clock)
        self.store.collect()
        self.token='fixture'
        app=FastAPI()
        app.include_router(research_router(self.store,lambda:self.token))
        self.client=TestClient(app)
        self.headers={'x-api-token':'fixture'}

    def test_write_auth_and_readback(self):
        path='/api/cn/journal'
        body=dict(trade_date='2026-10-29',phase_override='主升',memo_text='节点复盘',tomorrow_anchors={'entry':'若确认承接则观察'})
        self.assertEqual(self.client.post(path,json=body).status_code,401)
        self.assertTrue(self.client.get('/api/cn/auth/status',headers=self.headers).json()['authorized'])
        self.assertEqual(self.client.post(path,json=body,headers=self.headers).status_code,200)
        result=self.client.get('/api/cn/cockpit').json()
        self.assertEqual(result['environment']['phase'],'主升')
        self.assertEqual(result['decision_cockpit']['daily_memo'],'节点复盘')
        self.token=''
        self.assertEqual(self.client.post(path,json=body,headers=self.headers).status_code,403)

    def test_date_bounds_and_parent_cycle_validation(self):
        for query in ('?date=2026-02-30','?days=31'):
            self.assertEqual(self.client.get('/api/cn/cockpit'+query).status_code,400)
        path='/api/cn/overrides/cycle'
        self.assertEqual(self.client.post(path,json={'cycle_id':'a','parent_cycle_id':'b'},headers=self.headers).status_code,200)
        self.assertEqual(self.client.post(path,json={'cycle_id':'b','parent_cycle_id':'a'},headers=self.headers).status_code,400)


    def test_backfill_rejects_wrong_source_date_and_preserves_daily(self):
        clock=self.store.clock
        target=(clock().date()-timedelta(days=1)).isoformat()
        with patch.object(self.store.calendar,'session',create=True,return_value=True), patch.object(
                self.store.source,'fetch_history',create=True,side_effect=self.store.source.fetch), patch('time.sleep'):
            result=self.store.backfill_daily_history(1)
        self.assertEqual(result['failed'],[target])
        self.assertEqual(result['saved'],[])
        self.assertEqual(self.client.get('/api/cn/cockpit').json()['date'],clock().date().isoformat())

    def test_backfill_endpoint_requires_token_before_scheduling(self):
        path='/api/cn/backfill?days=22'
        with patch.object(self.store,'backfill_daily_history') as backfill:
            self.assertEqual(self.client.post(path).status_code,401)
            backfill.assert_not_called()
            self.assertEqual(self.client.post(path,headers=self.headers).status_code,202)
            backfill.assert_called_once_with(22)

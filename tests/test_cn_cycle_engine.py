import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from cn_cycle_engine import build_cockpit_payload
from cn_research import CNResearch
from tests.cn_cockpit_fixture import seed
from tests.test_cn_research import Calendar, Clock, Source


class CycleEngineTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock=Clock()
        self.store=CNResearch(Path(tmp.name)/'cn.sqlite3',Source(self.clock),Calendar(),self.clock)
        seed(self.store,self.clock().date())

    def test_daily_and_intraday_evidence(self):
        cockpit=build_cockpit_payload(self.store)
        self.assertEqual(len(cockpit['month_panorama']['days']),22)
        self.assertTrue(any(c['parent_cycle_id'] for c in cockpit['month_panorama']['cycles']))
        self.assertEqual(cockpit['sectors_overview'][0]['limit_up_count'],18)
        self.assertTrue(cockpit['intraday_sector_tracks']['available'])
        self.assertGreater(len(cockpit['micro_events']['shatter_sync_events']),4)
        track=cockpit['intraday_sector_tracks']['tracks'][0]['points']
        self.assertIn('09:35:00',[p['time'] for p in track])
        self.assertIn('14:30:00',[p['time'] for p in track])
        self.assertGreater(len({p['value'] for p in track}),2)
        self.assertFalse(any('11:30:00'<p['time']<'13:00:00' for p in track))
        self.assertTrue(cockpit['micro_events']['drive_rankings'][0]['responses'])
        self.assertIn('warn',[r['alert_level'] for r in cockpit['risk_probe']['regulatory_watch']])
        older=build_cockpit_payload(self.store,(self.clock().date()-timedelta(days=1)).isoformat())
        self.assertFalse(older['intraday_sector_tracks']['available'])

    def test_unique_theme_and_persistent_override(self):
        day=self.clock().date().isoformat()
        self.store.save_annotation('role',dict(trade_date=day,symbol='300110',theme_override='半导体',is_promoted=True))
        self.store.save_annotation('journal',dict(trade_date=day,phase_override='冰点',memo_text='复盘记录'))
        cockpit=build_cockpit_payload(self.store,day)
        self.assertEqual(cockpit['environment']['phase_source'],'human')
        self.assertEqual(cockpit['decision_cockpit']['daily_memo'],'复盘记录')
        self.assertEqual(sum(s['limit_up_count'] for s in cockpit['sectors_overview']),19)
        self.assertIn('300110',[s['symbol'] for s in cockpit['sector_details']['半导体']['skeleton']])


    def test_regular_daily_survives_minute_snapshot_expiration(self):
        with self.store.db() as db:
            db.execute('DELETE FROM snapshots')
        self.clock.now+=timedelta(days=8)
        self.store.calendar.context=lambda now:{'trade_date':now.date().isoformat(),'active':False}
        cockpit=build_cockpit_payload(self.store)
        self.assertEqual(cockpit['date'],'2026-10-29')
        self.assertEqual(cockpit['status'],'historical')
        self.assertFalse(cockpit['intraday_sector_tracks']['available'])

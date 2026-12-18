"""Local browser-test fixture only. Never included by api.py."""
import json
import tempfile
from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from spine_static import mount_spine
from paper_routes import router_for
from paper_trading import PaperStore, timestamp
from tests.test_paper_trading import Clock, Market
from tests.test_automatic_strategy import Source, signal
from automatic_strategy import AutomaticStrategy, StrategyGroup, RULES_V2
from strategy_routes import strategy_router
from cn_research import CNResearch
from cn_routes import research_router
import tests.test_cn_research as cn_fixtures
import tests.test_cn_relay as relay_fixtures
from datetime import date, timedelta

app=FastAPI()
clock=Clock()
market=Market(clock)
site=Path(__file__).resolve().parents[1]/'site'
tmp=tempfile.TemporaryDirectory()
store=PaperStore(Path(tmp.name)/'ledger.sqlite',market,clock)
app.include_router(router_for(store))
source=Source();source.publish(symbol='NVDA')
engine=AutomaticStrategy(store,source);engine.tick()
engine_v2=AutomaticStrategy(store,source,rules=RULES_V2);engine_v2.tick()
group=StrategyGroup(engine,engine_v2)
app.include_router(strategy_router(engine,variants={'v1':engine,'v2':engine_v2}))
cn_clock=cn_fixtures.Clock();cn_clock.now-=timedelta(days=1)
class CNCalendar:
    def session(self,day):return date.fromisoformat(day).weekday()<5
    def context(self,now):return {**cn_fixtures.Calendar().context(now),'trade_date':now.date().isoformat()}
cn_source=cn_fixtures.Source(cn_clock)
for item in cn_source.rows[:4]:item['payload']['data']['qdate']=20261028
relay_clock=type('RelayClock',(),{'now':relay_fixtures.ANCHOR+timedelta(minutes=30)})()
class RelayCalendar:
    def context(self,now):return {'trade_date':relay_fixtures.DAY}
    def session(self,day):return relay_fixtures.SESSION
relay_store=CNResearch(Path(tmp.name)/'relay.sqlite',calendar=RelayCalendar(),clock=lambda:relay_clock.now)
def reset_relay(kind='complete'):
    frames=relay_fixtures.timeline()
    if kind=='gap':frames[32]['coherent']=False
    if kind=='unknown':
        for f in frames:f['pools']['up'].append(relay_fixtures.stock('300001','未核验样本',None))
    with relay_store.db() as db:
        db.execute('DELETE FROM snapshots')
        for f in frames:db.execute('INSERT INTO snapshots(date,observed_at,payload) VALUES(?,?,?)',
            (relay_fixtures.DAY,f['observed_at'],json.dumps(f)))
    relay_clock.now=relay_fixtures.ANCHOR+timedelta(minutes=4 if kind=='pending' else 30)
reset_relay()
from tests.cn_cockpit_fixture import seed as seed_cockpit
cockpit_store=CNResearch(Path(tmp.name)/'cockpit.sqlite',calendar=CNCalendar(),clock=cn_clock)
seed_cockpit(cockpit_store,(cn_clock.now+timedelta(days=1)).date())
class UIResearch(CNResearch):
    def cockpit_inputs(self,date,days):return cockpit_store.cockpit_inputs(date,days)
    def save_annotation(self,section,values):return cockpit_store.save_annotation(section,values)
    def backfill_daily_history(self,days=22):return {'status':'completed','saved':[],'failed':[]}
    def relay_report(self,date=None):return relay_store.relay_report(date)
cn_research=UIResearch(Path(tmp.name)/'research.sqlite',cn_source,CNCalendar(),cn_clock);cn_research.collect()
cn_clock.now+=timedelta(days=1);cn_source.rows=cn_fixtures.fixtures(cn_clock);cn_research.collect()
def execution_fixture(symbol):
    return [dict(date="2026-10-"+str(i).zfill(2), open=12., close=12.4, low=11.9, high=12.6,
                 volume=100000, turnover_pct=2.5, prev_close=12.2) for i in range(1,30)]
cn_research.execution_history=execution_fixture
with cn_research.db() as db:
    db.execute("INSERT INTO cn_positions(account_mode,code,name,shares,available_shares,cost_price,entry_date,strategy_id,thesis) VALUES(?,?,?,?,?,?,?,?,?)",
               ("paper","600001","离线示例",500,500,12,"2026-10-01","S1_TREND_CORE_PULLBACK","缩量回踩"))
app.include_router(research_router(cn_research,lambda: "fixture-cockpit"))

@app.post('/test/relay/{kind}')
def relay_fixture(kind:str):
    reset_relay(kind);return {'ok':True}

@app.post('/test/cn-open')
def cn_open():
    cn_clock.now+=timedelta(minutes=1)
    moved=cn_source.rows[0]['payload']['data']['pool'].pop(0);cn_source.rows[0]['payload']['data']['tc']=1
    cn_source.rows[1]['payload']['data']['pool'].append(moved);cn_source.rows[1]['payload']['data']['tc']=2
    cn_research.collect();return {'ok':True}

@app.post('/test/cn-reseal')
def cn_reseal():
    cn_clock.now+=timedelta(minutes=1)
    moved=cn_source.rows[1]['payload']['data']['pool'].pop();cn_source.rows[1]['payload']['data']['tc']=1
    cn_source.rows[0]['payload']['data']['pool'].append(moved);cn_source.rows[0]['payload']['data']['tc']=2
    cn_research.collect();return {'ok':True}

@app.post('/test/cn-offline')
def cn_offline():
    cn_clock.now+=timedelta(minutes=1)
    cn_source.rows=[dict(key=e['key'],received_at=cn_clock().isoformat(),error='test offline') for e in cn_source.rows]
    cn_research.collect();return {'ok':True}

@app.post('/test/cn-attribution-gap')
def cn_attribution_gap(known:bool=True):
    cn_clock.now+=timedelta(minutes=1)
    rows=cn_source.rows[1]['payload']['data']
    sample=cn_fixtures.raw_stock('000777','待核验样本')
    rows['pool']=([s for s in rows['pool'] if s['c']!='000777'] if known else [])+[sample]
    rows['tc']=len(rows['pool'])
    cn_research.collect();return {'ok':True}

@app.post('/test/signal')
def new_signal():
    source.publish([signal()],symbol='NVDA');group.tick()
    return {'orders':len(engine_v2.report()['account']['orders'])}

@app.post('/test/advance')
def advance():
    market.bar('NVDA','2026-10-27T14:35:00Z',100)
    clock.now=timestamp('2026-10-27T14:41:00Z')
    group.tick()
    return {'ok':True}

@app.post('/test/stop-advance')
def stop_advance():
    market.bar('NVDA','2026-10-27T14:45:00Z',85)
    clock.now=timestamp('2026-10-27T14:51:00Z')
    store.sync_all()
    with store.db() as db:
        a=engine_v2.setup(db)
        count=db.execute("SELECT COUNT(*) FROM protective_stops WHERE status='filled' AND account=?",(a['id'],)).fetchone()[0]
    return {'automatic_stops_filled':count}

@app.get('/api/signals')
def signals(): return json.loads((site/'data/signals.json').read_text())

@app.get('/api/signals_cn')
def signals_cn(): return json.loads((site/'data/signals_cn.json').read_text())

@app.get('/api/macro')
def macro(): return {'generated':'2026-10-27','indicators':{},'failures':{}}

app.mount('/api/charts',StaticFiles(directory=site/'data/charts'))
app.mount('/api/charts_cn',StaticFiles(directory=site/'data/charts_cn'))
mount_spine(app, site.parent / 'spine-web' / 'dist')
app.mount('/',StaticFiles(directory=site,html=True))

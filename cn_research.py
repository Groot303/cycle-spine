"""独立A股连板研究快照与观察日志，不调用任何买卖点检测器或交易接口。"""
import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cn_limitup_source import PublicLimitupSource, ResearchClock, SH, build_snapshot, attribution_summary, valid_attribution


def dump(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))


class CNResearch:
    def __init__(self,path,source=None,calendar=None,clock=None):
        self.path=Path(path);self.clock=clock or (lambda:datetime.now(timezone.utc))
        self.source=source or PublicLimitupSource(self.clock);self.calendar=calendar or ResearchClock()
        self.lock=threading.Lock()
        self.close_cache={}
        self.backfill_lock=threading.Lock()

    @contextmanager
    def db(self):
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        db=sqlite3.connect(self.path,timeout=10);self.path.chmod(0o600);db.row_factory=sqlite3.Row
        try:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS cn_positions(id INTEGER PRIMARY KEY, account_mode TEXT, code TEXT, name TEXT, shares INTEGER, available_shares INTEGER, cost_price REAL, entry_date TEXT, strategy_id TEXT, thesis TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(account_mode,code));
            CREATE TABLE IF NOT EXISTS cn_trade_journal(id INTEGER PRIMARY KEY, account_mode TEXT, trade_date TEXT, code TEXT, name TEXT, side TEXT, strategy_id TEXT, planned_price REAL, actual_price REAL, shares INTEGER, fee REAL, pnl REAL, rule_followed INTEGER, note TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS cn_daily_plans(account_mode TEXT, date TEXT, payload TEXT, PRIMARY KEY(account_mode,date));
            CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY,date TEXT,observed_at TEXT,payload TEXT);
            CREATE TABLE IF NOT EXISTS raw_sources(id INTEGER PRIMARY KEY,source TEXT,date TEXT,received_at TEXT,digest TEXT,payload TEXT,UNIQUE(source,date,digest));
            CREATE TABLE IF NOT EXISTS daily(date TEXT PRIMARY KEY,observed_at TEXT,payload TEXT);
            CREATE TABLE IF NOT EXISTS observations(date TEXT,code TEXT,state TEXT,first_seen TEXT,last_seen TEXT,payload TEXT,PRIMARY KEY(date,code));
            CREATE TABLE IF NOT EXISTS observation_events(id INTEGER PRIMARY KEY,date TEXT,code TEXT,observed_at TEXT,kind TEXT,payload TEXT);
            CREATE TABLE IF NOT EXISTS runtime(id INTEGER PRIMARY KEY CHECK(id=1),last_attempt TEXT,error TEXT);
            CREATE TABLE IF NOT EXISTS theme_memory(date TEXT,code TEXT,note TEXT,PRIMARY KEY(date,code));
            CREATE TABLE IF NOT EXISTS cn_role_overrides(trade_date TEXT,symbol TEXT,theme_override TEXT,role TEXT,cycle_parent_id TEXT,is_promoted INTEGER DEFAULT 0,note TEXT,updated_at TEXT,PRIMARY KEY(trade_date,symbol));
            CREATE TABLE IF NOT EXISTS cn_cycle_overrides(cycle_id TEXT PRIMARY KEY,name TEXT,theme TEXT,parent_cycle_id TEXT,start_date TEXT,end_date TEXT,anchor_symbol TEXT,node_date TEXT,node_type TEXT,note TEXT,updated_at TEXT);
            CREATE TABLE IF NOT EXISTS cn_daily_journal(trade_date TEXT PRIMARY KEY,phase_override TEXT,memo_text TEXT,tomorrow_anchors_json TEXT,updated_at TEXT);
            CREATE TRIGGER IF NOT EXISTS cn_events_no_update BEFORE UPDATE ON observation_events BEGIN SELECT RAISE(ABORT,'immutable observations'); END;
            CREATE TRIGGER IF NOT EXISTS cn_events_no_delete BEFORE DELETE ON observation_events BEGIN SELECT RAISE(ABORT,'immutable observations'); END;
            CREATE INDEX IF NOT EXISTS cn_snapshots_date ON snapshots(date,id);
            CREATE INDEX IF NOT EXISTS cn_events_date ON observation_events(date,id);
            ''')
            db.execute('BEGIN IMMEDIATE');yield db;db.commit()
        except Exception:db.rollback();raise
        finally:db.close()

    def collect(self):
        if not self.lock.acquire(blocking=False):return
        try:
            now=self.clock();context=self.calendar.context(now)
            with self.db() as db:
                previous=db.execute('SELECT * FROM snapshots ORDER BY id DESC LIMIT 1').fetchone()
                runtime=db.execute('SELECT * FROM runtime WHERE id=1').fetchone()
                if runtime and (now-datetime.fromisoformat(runtime['last_attempt'])).total_seconds()<45:return
                if (previous and not context['active'] and context.get('trade_date')==previous['date']
                        and json.loads(previous['payload']).get('attribution_contract')==2
                        and datetime.fromisoformat(previous['observed_at'])>=datetime.fromisoformat(context['expected_at'])-timedelta(minutes=3)):
                    return
                prior=self.attributions(db,context.get('trade_date'),now)
            if context.get('error'):
                with self.db() as db:db.execute('INSERT OR REPLACE INTO runtime VALUES(1,?,?)',(now.isoformat(),context['error']))
                return
            try:
                envelopes=self.source.fetch(context['trade_date'])
                observed=self.clock();snapshot=build_snapshot(envelopes,context,observed,prior)
                if snapshot['coherent'] and hasattr(self.source,'supplements'):
                    (market,market_meta),(movers,movers_meta)=self.source.supplements(snapshot['trade_date'])
                    snapshot['sources'].update(market_context=market_meta,active_movers=movers_meta)
                    snapshot['market_context'].update(market or {})
                    sealed={row['code'] for row in snapshot['pools']['up']}
                    snapshot['active_movers']=[row for row in movers or [] if row['code'] not in sealed]
                    self.add_regulatory_evidence(snapshot)
                with self.db() as db:
                    for envelope in envelopes:
                        if 'payload' not in envelope:continue
                        raw=dump(envelope['payload']);digest=hashlib.sha256(raw.encode()).hexdigest()
                        db.execute('INSERT OR IGNORE INTO raw_sources(source,date,received_at,digest,payload) VALUES(?,?,?,?,?)',
                                   (envelope['key'],context['trade_date'],envelope['received_at'],digest,dump(envelope)))
                    # 来源请求失败不会覆盖最近成功快照；错误状态仍单独持久化并对外展示。
                    if not snapshot['pools'] or (previous and (not snapshot['coherent'] or any(snapshot['sources'].get(key, {}).get('status') != 'ok' for key in ('previous', 'down')))):
                        db.execute('INSERT OR REPLACE INTO runtime VALUES(1,?,?)',
                            (observed.isoformat(),'行情来源暂不可用，未用空列表覆盖历史快照'))
                        return
                    if previous and previous['date']==snapshot['trade_date']:
                        old=json.loads(previous['payload'])
                        if snapshot['sources'].get('market_context',{}).get('status')=='error':
                            for key in ('market_volume_trillion','market_volume_delta','indices','volume_basis'):
                                if key in old['market_context']:
                                    snapshot['market_context'][key]=old['market_context'][key]
                            snapshot['sources']['market_context'].update(status='stale',prior_observed_at=old['observed_at'])
                        for code,proof in old.get('regulatory_evidence',{}).items():
                            snapshot.setdefault('regulatory_evidence',{}).setdefault(code,{**proof,'stale':True})
                    prior_day=db.execute('SELECT payload FROM daily WHERE date<? ORDER BY date DESC LIMIT 1',(snapshot['trade_date'],)).fetchone()
                    volume=snapshot['market_context'].get('market_volume_trillion')
                    prior_volume=json.loads(prior_day['payload'])['market_context'].get('market_volume_trillion') if prior_day else None
                    if volume is not None and prior_volume is not None:
                        snapshot['market_context']['market_volume_delta']=volume-prior_volume
                    self.remember_attributions(db,snapshot)
                    self.observe(db,snapshot)
                    payload=dump(snapshot)
                    db.execute('INSERT INTO snapshots(date,observed_at,payload) VALUES(?,?,?)',(snapshot['trade_date'],snapshot['observed_at'],payload))
                    db.execute('INSERT OR REPLACE INTO daily VALUES(?,?,?)',(snapshot['trade_date'],snapshot['observed_at'],payload))
                    db.execute('INSERT OR REPLACE INTO runtime VALUES(1,?,NULL)',(observed.isoformat(),))
                    # 原始响应和分钟快照保留7个自然日；每日最后快照保留60个自然日。
                    db.execute('DELETE FROM snapshots WHERE observed_at<?',((observed-timedelta(days=7)).isoformat(),))
                    db.execute('DELETE FROM raw_sources WHERE received_at<?',((observed-timedelta(days=7)).isoformat(),))
                    db.execute('DELETE FROM daily WHERE date<?',((observed-timedelta(days=60)).date().isoformat(),))
                    db.execute('DELETE FROM theme_memory WHERE date<?',((observed-timedelta(days=7)).date().isoformat(),))
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning('CN research collection unavailable: %s',type(exc).__name__)
                with self.db() as db:db.execute('INSERT OR REPLACE INTO runtime VALUES(1,?,?)',
                    (self.clock().isoformat(),'本轮采集未完成：'+str(exc)[:120]))
        finally:self.lock.release()

    def remember_attributions(self,db,snapshot):
        day=snapshot['trade_date'];observed=datetime.fromisoformat(snapshot['observed_at'])
        for rows in snapshot['pools'].values():
            for stock in rows:
                note={key:stock.get(key) for key in ('name','theme','concepts','source_event_time')}
                # 旧快照真实接收时间可作归因证据时间，不冒充来源事件或首次发现时间。
                note['attribution_observed_at']=stock.get('attribution_observed_at') or snapshot['observed_at']
                if valid_attribution(note,day,observed):
                    db.execute('INSERT INTO theme_memory VALUES(?,?,?) ON CONFLICT(date,code) DO UPDATE SET note=excluded.note',
                        (day,stock['code'],dump(note)))

    def attributions(self,db,day,now):
        if not day:return {}
        if not db.execute('SELECT 1 FROM theme_memory WHERE date=? LIMIT 1',(day,)).fetchone():
            # 升级首次使用时，只从已保存的同日真实快照恢复证据；不查询今日来源补造历史归因。
            for row in db.execute('SELECT payload FROM snapshots WHERE date=? AND observed_at<=? ORDER BY id',(day,now.isoformat())):
                self.remember_attributions(db,json.loads(row['payload']))
        return {row['code']:json.loads(row['note']) for row in db.execute('SELECT code,note FROM theme_memory WHERE date=?',(day,))}

    def observe(self,db,snapshot):
        if not snapshot['coherent']:return
        day,observed=snapshot['trade_date'],snapshot['observed_at']
        baseline=not db.execute('SELECT 1 FROM daily WHERE date=?',(day,)).fetchone()
        old={r['code']:dict(r) for r in db.execute('SELECT * FROM observations WHERE date=?',(day,))}
        current={s['code']:s for key in ('up','broken') for s in snapshot['pools'].get(key,[])}
        for code in sorted(set(old)|set(current)):
            stock=current.get(code);prior=old.get(code)
            state=stock['state'] if stock else 'out_of_pool'
            # 初次观测本身不是新封板事件；之后只记录两次采样间观察到的变化。
            kind=('baseline' if baseline else 'first_observed') if prior is None else (
                'observed_reseal' if prior['state']=='broken' and state=='sealed' else
                'observed_open' if prior['state']=='sealed' and state=='broken' else 'state_changed')
            payload=stock or json.loads(prior['payload'])
            if prior is None or prior['state']!=state:
                db.execute('INSERT INTO observation_events(date,code,observed_at,kind,payload) VALUES(?,?,?,?,?)',
                    (day,code,observed,kind,dump(dict(name=payload['name'],from_state=prior['state'] if prior else None,
                        to_state=state,source_first_seal=payload.get('first_seal'),source_last_seal=payload.get('last_seal'),
                        exact_event_time=None,timing_evidence='observed_snapshot_transition'))))
            db.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?)',
                (day,code,state,prior['first_seen'] if prior else observed,observed,dump(payload)))

    def report(self,date=None):
        now=self.clock();context=self.calendar.context(now)
        with self.db() as db:
            record=db.execute('SELECT * FROM daily WHERE date=?',(date,)).fetchone() if date else db.execute('SELECT * FROM snapshots ORDER BY id DESC LIMIT 1').fetchone()
            runtime=db.execute('SELECT * FROM runtime WHERE id=1').fetchone()
            days=[r['date'] for r in db.execute('SELECT date FROM daily ORDER BY date DESC LIMIT 30')]
            if not record:
                return dict(schema='cn-limitup-research-v1',market='cn',mode='research_only',status='unavailable',
                    trade_date=date or context.get('trade_date'),observed_at=None,server_time=now.isoformat(),
                    error='所选交易日暂无已采集快照' if date else (context.get('error') or (runtime['error'] if runtime else None) or '等待首次连板研究数据采集'),sources={},pools={},themes=[],progression=[],events=[],available_dates=days)
            result=json.loads(record['payload']);historical=bool(date and date!=context.get('trade_date'))
            # 旧数据重算覆盖率和“未知”标记，不改变原始快照或事后补入题材。
            result['themes'],coverage=attribution_summary(result['pools'],result['sources'],result['coherent'])
            result['summary'].update(coverage)
            age=(now-datetime.fromisoformat(result['observed_at'])).total_seconds()
            expected=context.get('expected_at')
            stale=(not historical and (not context.get('trade_date') or result['trade_date']!=context['trade_date'] or not expected
                or (datetime.fromisoformat(expected)-datetime.fromisoformat(result['observed_at'])).total_seconds()>180))
            partial=(not result['coherent'] or any(result['sources'].get(k,{}).get('status')!='ok' for k in ('up','broken','previous','down'))
                     or result['summary']['attributed_sealed']<result['summary']['attribution_total']
                     or not result['summary']['broken_attribution_complete'])
            result.update(status='historical' if historical else 'stale' if stale else 'partial' if partial else 'current' if context['active'] else 'closed',
                server_time=now.isoformat(),age_seconds=max(age,0),current_market_context=context,available_dates=days,
                last_attempt=runtime['last_attempt'] if runtime else None,collection_error=runtime['error'] if runtime and not historical else None)
            if result['collection_error'] and not historical:result['status']='stale'
            result['events']=[dict(id=r['id'],code=r['code'],observed_at=r['observed_at'],kind=r['kind'],**json.loads(r['payload']))
                for r in db.execute('SELECT * FROM observation_events WHERE date=? ORDER BY id DESC LIMIT 80',(result['trade_date'],))]
            for rows in result['pools'].values():
                for stock in rows:
                    seen=db.execute('SELECT first_seen FROM observations WHERE date=? AND code=?',(result['trade_date'],stock['code'])).fetchone()
                    stock['first_observed_at']=seen['first_seen'] if seen else None
            return result

    def relay_report(self,date=None):
        # 仅读取已保存的分钟证据，离开数据库事务后计算，不触发上游或交易。
        from cn_relay import analyze
        now=self.clock();day=date or self.calendar.context(now).get('trade_date')
        session=self.calendar.session(day) if day and hasattr(self.calendar,'session') else None
        with self.db() as db:
            rows=list(db.execute('SELECT payload FROM snapshots WHERE date=? ORDER BY id',(day,)))
        return analyze((json.loads(row['payload']) for row in rows),day,now,session)

    def cockpit_inputs(self, date, days):
        with self.db() as db:
            dates=[row[0] for row in db.execute('SELECT date FROM daily ORDER BY date DESC LIMIT 60')]
            requested=date
            date=date or (dates[0] if dates else None)
            daily=[json.loads(row[0]) for row in db.execute(
                'SELECT payload FROM daily WHERE date<=? ORDER BY date DESC LIMIT ?', (date,days))][::-1]
            frames=[json.loads(row[0]) for row in db.execute(
                'SELECT payload FROM snapshots WHERE date=? ORDER BY observed_at,id', (date,))]
            first=daily[0]['trade_date'] if daily else date
            roles={(r['trade_date'],r['symbol']):dict(r) for r in db.execute(
                'SELECT * FROM cn_role_overrides WHERE trade_date BETWEEN ? AND ?', (first,date))}
            memory={(r['date'],r['code']):json.loads(r['note']) for r in db.execute(
                'SELECT * FROM theme_memory WHERE date BETWEEN ? AND ?', (first,date))}
            journals={r['trade_date']:dict(r,anchors=json.loads(r['tomorrow_anchors_json'] or '{}')) for r in db.execute(
                'SELECT * FROM cn_daily_journal WHERE trade_date BETWEEN ? AND ?', (first,date))}
            cycles=[dict(r) for r in db.execute(
                'SELECT * FROM cn_cycle_overrides WHERE (start_date IS NULL OR start_date<=?) AND (end_date IS NULL OR end_date>=?)', (date,first))]
        report=self.report(requested)
        if daily and report['status']=='unavailable' and daily[-1]['trade_date']==date:
            report=self.report(date)
        return dict(daily=daily,frames=frames,roles=roles,memory=memory,journals=journals,cycles=cycles,
                    dates=dates,status=report['status'],error=report.get('collection_error'))

    def save_annotation(self, section, values):
        tables={
            'role':('cn_role_overrides', ('trade_date','symbol'), ('theme_override','role','cycle_parent_id','is_promoted','note')),
            'cycle':('cn_cycle_overrides', ('cycle_id',), ('name','theme','parent_cycle_id','start_date','end_date','anchor_symbol','node_date','node_type','note')),
            'journal':('cn_daily_journal', ('trade_date',), ('phase_override','memo_text','tomorrow_anchors_json')),
        }
        table,keys,fields=tables[section]
        where=' AND '.join(f'{k}=?' for k in keys)
        identity=tuple(values[k] for k in keys)
        with self.db() as db:
            if values.get('delete'):
                db.execute(f'DELETE FROM {table} WHERE {where}',identity)
                return
            if section=='cycle' and 'parent_cycle_id' in values:
                parent=values['parent_cycle_id']
                seen={values['cycle_id']}
                while parent:
                    if parent in seen:
                        raise ValueError('周期父子关系存在循环')
                    seen.add(parent)
                    row=db.execute('SELECT parent_cycle_id FROM cn_cycle_overrides WHERE cycle_id=?',(parent,)).fetchone()
                    parent=row[0] if row else None
            changes={k:values[k] for k in fields if k in values}
            changes['updated_at']=self.clock().isoformat()
            columns=(*keys,*changes)
            db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
                       f"ON CONFLICT ({','.join(keys)}) DO UPDATE SET "+','.join(f'{k}=excluded.{k}' for k in changes),
                       (*identity,*changes.values()))

    def backfill_daily_history(self, days=22):
        import time
        if not self.backfill_lock.acquire(blocking=False):
            return {'status':'busy','saved':[],'failed':[]}
        try:
            today=self.clock().astimezone(SH).date()
            dates=[]
            for offset in range(1,75):
                day=(today-timedelta(days=offset)).isoformat()
                if self.calendar.session(day):
                    dates.append(day)
                if len(dates)==days:
                    break
            with self.db() as db:
                existing={row[0] for row in db.execute('SELECT date FROM daily')}
            saved,failed=[],[]
            for day in reversed(dates):
                if day in existing:
                    continue
                try:
                    envelopes=self.source.fetch_history(day)
                    now=self.clock()
                    snapshot=build_snapshot(envelopes,dict(trade_date=day,active=False,phase='closed',historical_backfill=True),now)
                    if not snapshot['coherent'] or any(snapshot['sources'].get(k,{}).get('status')!='ok' for k in ('previous','down')):
                        failed.append(day)
                    else:
                        if hasattr(self.source,'historical_market'):
                            try:
                                market=self.source.historical_market(day)
                                snapshot['market_context'].update(market)
                                snapshot['sources']['market_context']=dict(source='eastmoney',status='ok'
                                    if market.get('market_volume_trillion') is not None and len(market['indices'])==3 else 'partial')
                            except Exception:
                                snapshot['sources']['market_context']=dict(source='eastmoney',status='error')
                        with self.db() as db:
                            db.execute('INSERT OR IGNORE INTO daily VALUES(?,?,?)',(day,now.isoformat(),dump(snapshot)))
                        saved.append(day)
                except Exception:
                    failed.append(day)
                time.sleep(0.25)
            return {'status':'partial' if failed else 'completed','saved':saved,'failed':failed}
        finally:
            self.backfill_lock.release()


    def add_regulatory_evidence(self, snapshot):
        """At most four new daily series per collection, with retries limited by cache."""
        if not hasattr(self.source,'close_series'):
            return
        day=snapshot['trade_date']
        self.close_cache={key:value for key,value in self.close_cache.items() if key[0]==day}
        leaders=[r for r in snapshot['pools'].get('up',[]) if r['boards']>=3]
        trends=[r for r in snapshot.get('active_movers',[]) if r.get('amount',0)>=1e9][:2]
        evidence={}
        remaining=4

        def closes(secid, adjust):
            nonlocal remaining
            key=(day,secid,adjust)
            cached=self.close_cache.get(key)
            if cached and (cached[1] or (self.clock()-cached[0]).total_seconds()<300):
                return cached[1]
            if not remaining:
                return {}
            remaining-=1
            try:
                data=self.source.close_series(secid,day,adjust)
                data.pop(day,None)
            except Exception:
                data={}
            self.close_cache[key]=(self.clock(),data)
            return data

        indices=snapshot['market_context'].get('indices',{})
        sh=snapshot['market_context'].get('sh_main_pct',indices.get('上证'))
        sz=snapshot['market_context'].get('sz_pct')
        for row in sorted(leaders,key=lambda r:-r['boards'])+trends:
            symbol=row['code']
            if symbol.startswith(('4','8','92')):
                continue
            prefix='1' if symbol.startswith('6') else '0'
            growth=symbol.startswith('30')
            star=symbol.startswith('68')
            index='1.000688' if star else '1.000001' if prefix=='1' else '0.399006' if growth else '0.399106'
            index_pct=snapshot['market_context'].get('star_pct') if star else sh if prefix=='1' else indices.get('创业板') if growth else sz
            if index_pct is None:
                continue
            reference=closes(index,0)
            if not reference:
                continue
            series=closes(prefix+'.'+symbol,1)
            sessions=sorted(reference)
            if not series:
                continue
            deviations={}
            for n in (10,30):
                window=sessions[-n:]
                if len(window)<n or not all(d in series for d in window):
                    continue
                first,last=window[0],window[-1]
                stock_return=series[last]*(1+row['change_pct']/100)/series[first]
                index_return=reference[last]*(1+index_pct/100)/reference[first]
                deviations[f'dev_{n}d_pct']=round(100*(stock_return-index_return),2)
            if deviations:
                evidence[symbol]=dict(**deviations,basis_note='东财前复权区间收益减市场参考指数区间收益，含目标日快照；交易所认定以公告为准')
        snapshot['regulatory_evidence']=evidence

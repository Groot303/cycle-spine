"""Deterministic 22-session cockpit sample. Never used by the live service."""
from datetime import datetime, timedelta

from cn_limitup_source import SH, build_snapshot
from cn_research import dump
from tests.test_cn_research import raw_stock


def seed(store, target):
    # Fixture window ends 2026-10-29 and omits the Mid-Autumn and National Day closures.
    holidays={'2026-09-25',*(f'2026-10-{i:02}' for i in range(1,8))}
    candidates=[target-timedelta(days=n) for n in range(45)]
    days=[day for day in candidates if day.weekday()<5 and day.isoformat() not in holidays][:22][::-1]
    previous = []
    for i, day in enumerate(days):
        theme = '机器人' if i<8 or i>=16 else '低空经济' if i<13 else '半导体'
        symbol = '000559' if i<8 or i>=16 else '002050' if i<13 else '600501'
        height = min(7,i+1) if i<8 else i-7 if i<13 else i-12 if i<16 else i-14
        leader = raw_stock(symbol,'测试核心'+symbol[-2:],height)
        leader['fbt']=100000
        up = [leader]
        count = 17 if i==21 else 4
        for j in range(count):
            r = raw_stock(str(300100+j),'测试梯队'+str(j+1),3 if j==0 and height>3 else 1)
            r.update(fbt=[93010,100110,133110][j%3],amount=10000000*(count-j))
            if i==21 and j in (4,7,10,13):
                r['fbt']=100100+j
            up.append(r)
        side=raw_stock('600110','测试分支',1)
        side['fbt']=100035
        up.append(side)
        broken = [raw_stock('600698','测试炸板',1)]
        broken[0].update(fbt=94500,zbt=100100,zdp=4.)
        if previous and previous[0]['c'] != symbol:
            old = {**previous[0],'zdp':-7.5,'zbt':100025}
            broken.append(old)
        now = datetime.combine(day,datetime.strptime('15:00','%H:%M').time(),SH)
        context = dict(trade_date=day.isoformat(),market_volume_trillion=1.05+i*.037,
                       market_volume_delta=.037,indices={'上证':.75,'创业板':1.2,'中证1000':1.53})
        envelopes = [dict(key=k,received_at=now.isoformat(),payload={'rc':0,'data':{
            'qdate':day.strftime('%Y%m%d'),'tc':len(rows),'pool':rows}})
            for k,rows in dict(up=up,broken=broken,previous=previous,down=[]).items()]
        labels = []
        for r in up+broken:
            note=[None]*23
            note[0],note[1],note[4],note[5],note[19]=r['c'],r['n'],now.timestamp(),(
                '半导体' if r['c']=='600110' else theme), theme
            labels.append(note)
        envelopes.append(dict(key='attribution1',received_at=now.isoformat(),payload={'errcode':'0','info':[labels]}))
        snapshot=build_snapshot(envelopes,context,now)
        mover=dict(code='601100',name='测试大成交中军',change_pct=8.9,price=30.,amount=5.2e9,turnover_pct=4.)
        snapshot['active_movers']=[mover]
        snapshot['regulatory_evidence']={symbol:dict(dev_10d_pct=91.4,dev_30d_pct=124.8,basis_note='Fixture 连续收盘序列样例')}
        with store.db() as db:
            db.execute('INSERT OR REPLACE INTO daily VALUES(?,?,?)',(day.isoformat(),now.isoformat(),dump(snapshot)))
            if i==21:
                b=next(r for r in snapshot['pools']['broken'] if r['code']=='600698')
                snapshot['pools']['broken'][0]={**b,'boards':3}
                morning=now.replace(hour=9,minute=35)
                afternoon=now.replace(hour=13,minute=0)
                samples=[morning+timedelta(minutes=n) for n in range(116)]
                samples += [afternoon+timedelta(minutes=n) for n in range(91)]
                for sampled_at in samples:
                    timestamp=sampled_at.isoformat()
                    sample_time=sampled_at.strftime('%H:%M:%S')
                    frame={**snapshot,'observed_at':timestamp,'pools':{**snapshot['pools']}}
                    frame['active_movers']=[{**mover,'change_pct':5.1 if sample_time<'10:01:00' else 8.9}]
                    frame['pools']['up']=[r for r in snapshot['pools']['up'] if r['first_seal']<=sample_time]
                    frame['pools']['broken']=[]
                    if '09:45:00'<=sample_time<'10:01:00':
                        frame['pools']['up'].append({**b,'state':'sealed','boards':3})
                    elif sample_time>='10:01:00':
                        frame['pools']['broken'].append({**b,'boards':3})
                    # Temporary weakness in a second theme makes intra-session divergence visible.
                    if '13:20:00'<=sample_time<'14:05:00':
                        side_stock=next(r for r in frame['pools']['up'] if r['code']=='600110')
                        frame['pools']['up'].remove(side_stock)
                        frame['pools']['broken'].append({**side_stock,'state':'broken','break_time':'13:20:00'})
                    db.execute('INSERT INTO snapshots(date,observed_at,payload) VALUES(?,?,?)',(day.isoformat(),timestamp,dump(frame)))
                db.execute('INSERT INTO snapshots(date,observed_at,payload) VALUES(?,?,?)',(day.isoformat(),now.isoformat(),dump(snapshot)))
        previous=up
    final=target.isoformat()
    store.save_annotation('role',dict(trade_date=final,symbol='601100',theme_override='机器人',role='板块中军'))
    store.save_annotation('role',dict(trade_date=final,symbol='600698',theme_override='机器人',role='节点票',is_promoted=True))

"""Read-only A-share cockpit projection from saved observations."""
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from statistics import mean

from cn_limitup_source import SH, valid_attribution

UNKNOWN = '题材待核验'
PHASES = ('冰点', '启动', '发酵', '主升', '高潮', '分歧切换', '退潮', '混沌')
ROLES = ('总龙头', '板块中军', '补涨龙', '穿越龙', '核心小弟', '节点票', '后排跟风')
LIGHTS = dict(zip(PHASES, ('blue', 'yellow_green', 'yellow_green', 'green', 'orange', 'yellow', 'red', 'yellow')))
RULES = dict(zip(PHASES, ('等待止跌确认', '观察首批晋级', '核对板块扩散', '优先核对核心承接',
                         '防范一致转分歧', '等待切换节点确认', '回避断板负反馈', '等待方向明确')))


def stocks(snapshot, overrides, memory):
    rows = {}
    pools = snapshot.get('pools', {})
    for kind in ('previous', 'active', 'down', 'broken', 'up'):
        for row in snapshot.get('active_movers', []) if kind == 'active' else pools.get(kind, []):
            code = row['code']
            mark = overrides.get((snapshot['trade_date'], code), {})
            stored=memory.get((snapshot['trade_date'],code),{})
            observed=datetime.fromisoformat(snapshot['observed_at'])
            verified_memory=stored.get('theme') if valid_attribution(stored,snapshot['trade_date'],observed) else None
            label=((row.get('theme') or {}).get('name') or (verified_memory or {}).get('name')
                   or rows.get(code,{}).get('theme'))
            if label==UNKNOWN:
                label=None
            rows[code] = {**rows.get(code, {}), **row, 'kind': kind, 'symbol': code,
                          'theme': mark.get('theme_override') or label or UNKNOWN, 'mark': mark}
    return rows


def environment(snapshot, rows, journal, previous):
    summary = snapshot.get('summary', {})
    up, broken, down = (summary.get(key) for key in ('sealed_count', 'broken_count', 'down_count'))
    height = summary.get('observed_height')
    rate = summary.get('snapshot_open_ratio_pct')
    prev = snapshot.get('pools', {}).get('previous', [])
    prior_boards={r['code']:r.get('yesterday_boards') for r in prev}
    nuke = sum((r['kind'] == 'down' and (r.get('first_seal') or r.get('last_seal') or '') in ('09:25:00','09:30:00') and r.get('open_count') == 0)
               or (r['kind'] != 'up' and r.get('change_pct', 0) <= -7
                   and ((previous.get(code) or {}).get('boards') or prior_boards.get(code) or 0) >= 2)
               for code, r in rows.items())
    phase = '混沌'
    if None not in (up, broken, down):
        if down >= 8 and down >= up:
            phase = '退潮'
        elif up <= 8:
            phase = '冰点'
        elif (rate or 0) >= 35:
            phase = '分歧切换'
        elif up >= 65:
            phase = '高潮'
        elif (height or 0) >= 5:
            phase = '主升'
        elif up >= 25:
            phase = '发酵'
        else:
            phase = '启动'
    rates = {}
    for key, match in [('1_to_2', lambda n: n == 1), ('2_to_3', lambda n: n == 2),
                       ('3_to_4_plus', lambda n: n >= 3)]:
        candidates = [r for r in prev if match(r.get('yesterday_boards') or 0)]
        known = snapshot.get('coherent') and snapshot.get('sources', {}).get('previous', {}).get('status') == 'ok'
        advanced = sum((rows[r['code']].get('boards') or 0) == r['yesterday_boards'] + 1
                       for r in candidates) if known else None
        rates[key] = dict(numerator=advanced, denominator=len(candidates) if known else None,
                          rate_pct=100 * advanced / len(candidates) if known and candidates else None)
    human = journal.get('phase_override')
    phase = human or phase
    context = snapshot.get('market_context', {})
    indices = context.get('indices', {})
    return dict(date=snapshot.get('trade_date'), phase=phase, phase_source='human' if human else 'algorithm',
                traffic_light=LIGHTS[phase], light_label=phase, discipline_rule=RULES[phase],
                market_volume_trillion=context.get('market_volume_trillion'), market_volume_delta=context.get('market_volume_delta'),
                index_resonance=dict(indices=indices, label=('指数共振上涨' if all(v > 0 for v in indices.values())
                    else '指数共振下跌' if all(v < 0 for v in indices.values()) else '指数分化') if len(indices) >= 3 else '指数数据不足'),
                max_board=height, limit_up_count=up, broken_count=broken, broken_rate=rate, limit_down_count=down,
                nuke_count=nuke if down is not None and up is not None else None, tier_promotion_rates=rates,
                prev_limit_up_premium=mean(r['change_pct'] for r in prev) if prev and snapshot.get('sources', {}).get('previous', {}).get('status') == 'ok' else None)


def seconds(value):
    if not value:
        return None
    h, m, s = map(int, value.split(':'))
    return h * 3600 + m * 60 + s


def clock(snapshot):
    return datetime.fromisoformat(snapshot['observed_at']).astimezone(SH).strftime('%H:%M:%S')


def intraday(frames, themes, overrides, memory, target, core):
    events, tracks, series = [], {theme: [] for theme in themes}, defaultdict(list)
    previous = {}
    previous_sample = None
    for frame in frames:
        if not frame.get('coherent'):
            previous = {}
            continue
        time = clock(frame)
        t = seconds(time)
        if not 34200 <= t <= 54000:
            continue
        if previous_sample is not None and t-previous_sample>180:
            previous={}
        previous_sample=t
        rows = stocks(frame, overrides, memory)
        for theme in themes:
            net = sum((r['kind'] == 'up') - (r['kind'] == 'broken') for r in rows.values() if r['theme'] == theme)
            points = tracks[theme]
            points.append(dict(time=time, value=net, inflection=bool(points and abs(net-points[-1]['value']) >= 2)))
        for code, row in rows.items():
            if row.get('change_pct') is not None:
                series[code].append(dict(time=time, pct=row['change_pct']))
            old = previous.get(code)
            if old and t - old[0] <= 180:
                before = old[1]
                if before['kind'] == 'up' and row['kind'] == 'broken':
                    events.append((seconds(row.get('break_time')) or t, 'break', row))
                if before['kind'] != 'up' and row['kind'] == 'up':
                    events.append((seconds(row.get('last_seal') or row.get('first_seal')) or t, 'seal', row))
                if row['kind'] == 'active':
                    baseline = [p['pct'] for p in series[code][:-1] if 0 < t-seconds(p['time']) <= 180]
                    if baseline and row['change_pct'] - min(baseline) >= 3.5 and before.get('change_pct', 0) < row['change_pct']:
                        events.append((t, 'surge', row))
        previous = {code: (t, row) for code, row in rows.items()}
    for row in target.values():
        if row['kind'] in ('up', 'broken') and row.get('first_seal') and not any(e[1]=='seal' and e[2]['symbol']==row['symbol'] and e[0]==seconds(row['first_seal']) for e in events):
            events.append((seconds(row['first_seal']), 'seal', row))
        if row['kind'] == 'broken' and row.get('break_time') and not any(e[1]=='break' and e[2]['symbol']==row['symbol'] for e in events):
            events.append((seconds(row['break_time']), 'break', row))
    events.sort(key=lambda e: e[0])
    sync, drive = [], []
    for t, kind, row in events:
        symbol = row['symbol']
        if symbol not in core:
            continue
        if kind == 'break':
            for when, response, other in events:
                if symbol == other['symbol'] or not -60 <= when-t <= 180:
                    continue
                same = row['theme'] != UNKNOWN and row['theme'] == other['theme']
                relation = 'negative_follow' if response=='break' else 'same_catchup' if same else 'cross_surge'
                mini = {code: [p for p in series[code] if -60 <= seconds(p['time'])-t <= 180]
                        for code in (symbol, other['symbol'])}
                sync.append(dict(symbol=symbol, name=row['name'], response_symbol=other['symbol'],
                                 response_name=other['name'], delta_seconds=when-t, relation_type=relation,
                                 mini_series=mini, anchor_seconds=t,
                                 timing_basis='source_timestamp' if row.get('break_time') else 'observed_transition'))
        if kind == 'seal' and t == seconds(row.get('first_seal')) and row['kind'] == 'up':
            replies = {}
            for when, response, other in events:
                if (0 < when-t <= 900 and response != 'break' and symbol != other['symbol']
                        and row['theme'] != UNKNOWN and row['theme'] == other['theme']):
                    replies.setdefault(other['symbol'], dict(symbol=other['symbol'], name=other['name'], delta_seconds=when-t))
            fast = [r for r in replies.values() if r['delta_seconds'] <= 300][:3]
            drive.append(dict(symbol=symbol, name=row['name'], responses=fast, agg_more_count=len(replies)-len(fast)))
    available = any(len(points) >= 2 for points in tracks.values())
    return dict(available=available, reason=None if available else '缺少足够的真实盘中分钟快照',
                basis='归因已核验或人工标定的观测样本，缺口保留',
                tracks=[dict(theme=k, points=v) for k,v in tracks.items()] if available else []), dict(
                    shatter_sync_events=sync, drive_rankings=sorted(drive, key=lambda r: -len(r['responses'])),
                    minute_evidence=available)


def cycles_for(history, overrides):
    cycles, active, last = {}, {}, None
    for env, rows in history:
        day = env['date']
        candidates = sorted((r for r in rows.values() if r['kind']=='up' and r['theme'] != UNKNOWN),
                            key=lambda r: -(r.get('boards') or 0))
        if not candidates:
            continue
        leader = candidates[0]
        theme = leader['theme']
        old = last
        if old and old['leader_symbol'] not in {r['symbol'] for r in candidates}:
            old['crack_date'] = old.get('crack_date') or day
        cycle = active.get(theme)
        if cycle is None or (cycle.get('crack_date') and cycle['leader_symbol'] != leader['symbol']):
            key = f'{day}-{sha256(theme.encode()).hexdigest()[:8]}'
            cycle = dict(cycle_id=key, name=theme, theme=theme, parent_cycle_id=old['cycle_id'] if old and old.get('crack_date') else None,
                         parent_crack_date=old.get('crack_date') if old else None,
                         parent_ceiling_board=max((p['board'] for p in old['points']), default=None) if old else None,
                         start_date=day, end_date=day, leader_symbol=leader['symbol'], leader_name=leader['name'],
                         is_breakout_upgrade=False, points=[], node_stocks=[])
            cycles[key] = active[theme] = cycle
        cycle['end_date'] = day
        cycle['leader_symbol'], cycle['leader_name'] = leader['symbol'], leader['name']
        height = leader['boards']
        cycle['is_breakout_upgrade'] |= bool(cycle['parent_cycle_id'] and height > cycle['parent_ceiling_board'])
        cycle['points'].append(dict(date=day, board=height, symbol=leader['symbol'], name=leader['name'],
                                    label=f'{height}B', event_type='seal'))
        if env['phase']=='冰点' or (old and old.get('crack_date')==day):
            cycle['node_stocks'].append(dict(date=day, symbol=leader['symbol'], name=leader['name'], label='★ 节点票'))
        last = cycle
    for mark in overrides:
        key = mark['cycle_id']
        cycle = cycles.setdefault(key, dict(cycle_id=key, points=[], node_stocks=[], is_breakout_upgrade=False,
                                            parent_crack_date=None, parent_ceiling_board=None, leader_name=None))
        cycle.update({k:v for k,v in mark.items() if v is not None})
        if mark.get('anchor_symbol'):
            cycle['leader_symbol'] = mark['anchor_symbol']
        if mark.get('node_date'):
            cycle['node_stocks'].append(dict(date=mark['node_date'], symbol=mark.get('anchor_symbol'), label=mark.get('node_type') or '★ 节点票'))
    return list(cycles.values())



def regulatory_row(row, evidence):
    code=row['symbol']
    proof=evidence.get(code,{})
    d10,d30=proof.get('dev_10d_pct'),proof.get('dev_30d_pct')
    remaining=100-d10 if d10 is not None else None
    level='unknown'
    if not proof.get('stale'):
        if (remaining is not None and remaining<=0) or (d30 is not None and d30>=200):
            level='danger'
        elif remaining is not None and remaining<12:
            level='warn'
        elif None not in (d10,d30):
            level='safe'
    return dict(symbol=code,name=row['name'],board=row.get('boards'),dev_10d_pct=d10,dev_30d_pct=d30,
                remaining_10d_pct=remaining,alert_level=level,
                basis_note=proof.get('basis_note','缺少连续个股与基准指数收盘序列')+(' · 上次行情' if proof.get('stale') else ''))


def build_cockpit_payload(store, target_date=None, days=22):
    data = store.cockpit_inputs(target_date, days)
    overrides, memory = data['roles'], data['memory']
    history, previous = [], {}
    for snapshot in data['daily']:
        rows = stocks(snapshot, overrides, memory)
        env = environment(snapshot, rows, data['journals'].get(snapshot['trade_date'], {}), previous)
        env['top_themes_counts'] = dict(Counter(r['theme'] for r in rows.values() if r['kind']=='up').most_common(5))
        history.append((env, rows))
        previous = rows
    if not history or (target_date and history[-1][0]['date'] != target_date):
        return dict(status='unavailable', date=target_date, error='所选交易日暂无已采集快照', available_dates=data['dates'])
    env, today = history[-1]
    journal = data['journals'].get(env['date'], {})
    evidence = data['daily'][-1].get('regulatory_evidence',{})
    feedback=[]
    watch=[regulatory_row(r,evidence) for r in today.values() if r['kind']=='up' and (r.get('boards') or 0)>=3]
    reg_badges={r['symbol']:{'warn':'压线预警','danger':'异动线触及'}.get(r['alert_level']) for r in watch}
    for index in range(max(1,len(history)-3), len(history)):
        prior, current = history[index-1][1], history[index][1]
        for code, row in prior.items():
            if (row.get('boards') or 0) < 3 or current.get(code, {}).get('kind') not in ('down','previous','broken','active'):
                continue
            now = today.get(code, {})
            pct = now.get('change_pct')
            tag = '待验证' if pct is None else '核按钮A杀' if pct <= -7 else '弱转强反包' if now.get('kind')=='up' else '温和断板'
            feedback.append(dict(symbol=code, name=row['name'], theme=row['theme'], prev_board=row['boards'],
                                 broken_date=history[index][0]['date'], today_pct=pct, feedback_tag=tag))
    cycles=cycles_for(history,data['cycles'])
    active_cycles={c.get('theme'):c for c in cycles if c.get('end_date')==env['date']}
    grouped = defaultdict(list)
    for row in today.values():
        if row['kind'] in ('up','broken','active') or row['mark'].get('is_promoted'):
            grouped[row['theme']].append(row)
    sectors, details, core = [], {}, set()
    for theme, members in grouped.items():
        up = sorted((r for r in members if r['kind']=='up'), key=lambda r: (-(r.get('boards') or 0), r.get('first_seal') or '99'))
        broken = [r for r in members if r['kind']=='broken']
        amount = sum(r.get('amount') or 0 for r in members)
        unknown_broken=any(r['theme']==UNKNOWN and r['kind']=='broken' for r in today.values())
        complete_broken=not unknown_broken and env['broken_count'] is not None
        sectors.append(dict(theme=theme, limit_up_count=len(up),broken_count=len(broken) if complete_broken or theme==UNKNOWN else None,
                            known_broken_count=len(broken), total_amount=amount,
                            state_label='封板集中' if len(up)>=5 else '分歧' if len(broken)>len(up) else '观察',
                            flow_summary=f'{len(up)} 只封板 · '+(f'{len(broken)} 只已归类炸板' if complete_broken or broken else '炸板归因待补全')))
        picks = {}
        if up:
            picks[up[0]['symbol']] = '总龙头'
        strong = [r for r in members if r['kind'] in ('up','active') and r.get('amount')]
        if strong:
            central = max(strong, key=lambda r:r['amount'])
            picks.setdefault(central['symbol'], '板块中军')
        cycle=active_cycles.get(theme,{})
        if cycle.get('parent_cycle_id') and up:
            switching=next((r for r in up if r['symbol'] not in picks and r['symbol'] not in
                            (history[-2][1] if len(history)>1 else {})),None)
            if switching:
                picks[switching['symbol']]='穿越龙' if cycle.get('is_breakout_upgrade') else '补涨龙'
        for r in up:
            if len(picks)>= (5 if len(up)>=10 else 3):
                break
            picks.setdefault(r['symbol'], '核心小弟')
        skeleton, crowd = [], dict(early=[], midday=[], late=[], unknown=[])
        counts = Counter(r['boards'] for r in up)
        broken_heights = Counter(((history[-2][1].get(r['symbol'], {}).get('boards') or 0)+1) for r in broken) if len(history)>1 else Counter()
        for row in members:
            code, mark = row['symbol'], row['mark']
            if code not in picks and not (mark.get('is_promoted') or mark.get('role')):
                if row['kind'] not in ('up','broken'):
                    continue
                t = seconds(row.get('first_seal'))
                crowd['unknown' if t is None else 'early' if t<36000 else 'midday' if t<48600 else 'late'].append(row)
                continue
            core.add(code)
            if mark.get('cycle_parent_id'):
                linked=next((c for c in cycles if c['cycle_id']==mark['cycle_parent_id']),None)
                if linked is not None:
                    linked.setdefault('attached_stocks',[]).append(dict(symbol=code,name=row['name'],date=env['date']))
            lifecycle = [dict(date=e['date'], board_tag=f"{h['boards']}B" if h.get('boards') else h['kind'],
                              pct_chg=h.get('change_pct'), seal_time=h.get('first_seal'),
                              turnover_rate=h.get('turnover_pct'), amount=h.get('amount'), note=h['mark'].get('note'))
                         for e, rs in history[-7:] if (h:=rs.get(code))]
            board = row.get('boards')
            stat=row.get('recent_stat') or {}
            one_price=row.get('first_seal') in ('09:25:00','09:30:00') and row.get('open_count')==0
            resealed=board==1 and isinstance(stat.get('days'),int) and isinstance(stat.get('ct'),int) and (
                stat['days']>stat['ct']>=2) and any(h['board_tag'] in ('broken','down','previous') for h in lifecycle[:-1])
            quality=('大容量趋势' if row['kind']=='active' else f"{stat['days']}天{stat['ct']}板·反包" if resealed else
                     f"{board}B·"+('一字' if one_price else '换手' if row.get('turnover_pct') and
                                  (row.get('open_count') or (row.get('first_seal') or '')>'09:30:00') else '筹码待核验')
                     if board else '断板')
            if row['kind']=='active' and (mark.get('role') or picks.get(code))=='板块中军':
                proof=regulatory_row(row,evidence)
                watch.append(proof)
                reg_badges[code]={'warn':'压线预警','danger':'异动线触及'}.get(proof['alert_level'])
            badge=reg_badges.get(code)
            skeleton.append(dict(**row,role=mark.get('role') or picks.get(code,'节点票'),
                role_source='human' if mark.get('role') or mark.get('is_promoted') else 'algorithm',
                chip_quality=quality,
                reg_badge=badge,pct_chg=row.get('change_pct'),turnover_rate=row.get('turnover_pct'),
                first_limit_time=row.get('first_seal'),note=mark.get('note'),lifecycle=lifecycle))
        details[theme] = dict(skeleton=skeleton,crowd_sessions=crowd,ladder=[
            dict(board=b,count=counts[b],broken_count=broken_heights[b],is_gap=not counts[b])
            for b in range(max(counts,default=0),0,-1)])
    sectors.sort(key=lambda r:(-r['limit_up_count'],-r['total_amount'],r['theme']))
    tracks, micro = intraday(data['frames'], [s['theme'] for s in sectors[:4] if s['theme']!=UNKNOWN], overrides, memory,today,core)
    risk = '核按钮A杀' if any(r['feedback_tag']=='核按钮A杀' for r in feedback) else '待观察' if not feedback or any(r['today_pct'] is None for r in feedback) else '当前观察样本无核按钮'
    checklist = [
        ('量能共振', None if env['market_volume_delta'] is None or len(env['index_resonance']['indices'])<3 else env['market_volume_delta']>0 and env['index_resonance']['label']=='指数共振上涨', env['index_resonance']['label']),
        ('亏钱效应', None if risk=='待观察' else risk!='核按钮A杀',risk),
        ('切换节点与强带动', True if micro['drive_rankings'] and micro['drive_rankings'][0]['responses'] else None,'检查封板后五分钟实测响应'),
        ('身位与异动安全',False if any(w['alert_level'] in ('warn','danger') for w in watch) else
         True if watch and all(w['alert_level']=='safe' for w in watch) else None,'核对高标压线与连续收盘证据'),
        ('中位断层与禁区',None if not sectors else not any(r['is_gap'] for r in details[sectors[0]['theme']]['ladder']),'核对活跃板块梯队断层'),
        ('明日 09:25 竞价',None,'开盘集合竞价后核验'),
    ]
    phase=env['phase']
    strongest=sectors[0]['theme'] if sectors else UNKNOWN
    leader=next((r['name'] for r in details.get(strongest,{}).get('skeleton',[]) if r['role']=='总龙头'),None)
    if phase in ('冰点','退潮','分歧切换'):
        emotion='若断板高标竞价负反馈收敛、跌停压力缓解，则观察修复，否则等待。'
    elif phase in ('主升','高潮'):
        emotion='若高标竞价溢价与核心板块承接同步，则观察延续，否则按分歧复盘。'
    else:
        emotion='若昨日强势票的竞价溢价扩散，则验证启动强度，否则等待方向明确。'
    entry=(f'若{leader}在 09:25 有承接且{strongest}前排同向，则核对核心进场条件，否则继续观察。'
           if leader and strongest!=UNKNOWN else '若竞价确认核心题材与核心票，则核对进场条件，否则等待补全证据。')
    exclusion=('若低位补涨填补梯队断层且有同题材响应，则观察晋级，否则回避中位断层和独立封板。'
               if sectors and any(r['is_gap'] for r in details[strongest]['ladder']) else
               '若低位补涨有同题材响应，则观察晋级，否则回避孤立后排。')
    anchors = dict(emotion=emotion,entry=entry,exclusion=exclusion)
    anchors.update(journal.get('anchors', {}))
    return dict(schema='cn-cockpit-v1',status=data['status'],date=env['date'],available_dates=data['dates'],
                sources=data['daily'][-1].get('sources',{}),observed_at=data['daily'][-1]['observed_at'],
                collection_error=data['error'], environment=env,
                month_panorama=dict(days=[e for e,_ in history],cycles=cycles),
                risk_probe=dict(recent_broken_feedback=feedback, conclusion=risk, regulatory_watch=watch),
                sectors_overview=sectors, sector_details=details, intraday_sector_tracks=tracks, micro_events=micro,
                decision_cockpit=dict(resonance_checklist=[dict(title=t,status='wait' if p is None else 'pass' if p else 'fail',evidence=e)
                                                            for t,p,e in checklist],
                                      tomorrow_anchors=anchors,daily_memo=journal.get('memo_text') or ''))

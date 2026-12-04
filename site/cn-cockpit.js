(function () {
  'use strict';
  const root = document.getElementById('cn-cockpit');
  const content = root.querySelector('.cockpit-content');
  const status = root.querySelector('[role=status]');
  const dialog = root.querySelector('dialog');
  const active = () => document.body.dataset.market === 'cn';
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = (n, unit='', precision=2) => n == null ? '—' : Number(n.toFixed(precision))+unit;
  const module = (n,title,body) => '<section class="cn-panel cockpit-module" id="cockpit-module-'+n+'"><h2>'+title+'</h2>'+body+'</section>';
  const colors = ['#d74e64','#b07928','#557cd4','#449984','#9b66be','#6e8198'];
  const phaseColors = {'冰点':'#5182bd','启动':'#649970','发酵':'#76a265','主升':'#ce5260','高潮':'#ce862d','分歧切换':'#cca747','退潮':'#31875c','混沌':'#728193'};
  let data, date='', theme='', token='', unlocked=false, serial=0, busy=false, timer;
  const plain = value => esc(value || '—');
  const empty = text => '<p class="cn-empty">'+esc(text)+'</p>';
  const button = (attr,value,label) => '<button type="button" '+attr+'="'+esc(value)+'">'+esc(label)+'</button>';
  const options = (values,current) => values.map(v=>'<option'+(v===current?' selected':'')+'>'+esc(v)+'</option>').join('');
  const rowTable = (heads,rows) => '<div class="cockpit-scroll"><table><thead><tr>'+heads.map(h=>'<th scope="col">'+h+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map(v=>'<td>'+plain(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';

  function panorama({days,cycles}) {
    const step=56, x=i=>40+i*step, width=Math.max(960,85+step*days.length);
    const boardMax=Math.max(7,...days.map(d=>d.max_board||0));
    const boardY=board=>184-145*board/boardMax;
    const dates=days.map(d=>d.date);
    const themes=[...new Set(days.flatMap(d=>Object.keys(d.top_themes_counts)))];
    const volumeMax=Math.max(1,...days.map(d=>d.market_volume_trillion||0));
    const tideMax=Math.max(1,...days.map(d=>Object.values(d.top_themes_counts).reduce((a,b)=>a+b,0)));
    const labels=[];
    function chartLabel(left,top,value,targetDate,tooltip=value) {
      const label=String(value||'');
      const clipped=[...label].slice(0,18).join('');
      const width=[...clipped].reduce((sum,char)=>sum+(/[^\x00-\x7F]/.test(char)?12:8),12);
      return '<g class="cockpit-chart-label" data-chart-date="'+esc(targetDate)+'"><title>'+esc(tooltip)+'</title>'+
        '<rect x="'+left+'" y="'+top+'" width="'+width+'" height="18" rx="4"/>'+
        '<text x="'+(left+6)+'" y="'+(top+13)+'">'+esc(clipped)+'</text></g>';
    }
    const boxes=cycles.map((c,i)=>{
      const start=dates.findIndex(d=>d>=c.start_date);
      let end=dates.findIndex(d=>d>c.end_date);
      if(end<0)end=dates.length;
      if(start<0||end<=start)return '';
      let depth=0,parent=c.parent_cycle_id;
      const visited=new Set([c.cycle_id]);
      while(parent&&!visited.has(parent)){
        visited.add(parent);
        depth++;
        parent=cycles.find(item=>item.cycle_id===parent)?.parent_cycle_id;
      }
      const color=colors[i%colors.length], y=9+Math.min(5,depth)*22;
      const points=(c.points||[]).filter(p=>dates.includes(p.date));
      labels.push(chartLabel(x(start)-20,y+2,c.name||c.theme||c.cycle_id,dates[start]));
      for(const node of c.node_stocks||[]){
        if(dates.includes(node.date))labels.push(chartLabel(x(dates.indexOf(node.date))-8,boardY(3)-22,'★',node.date,'★ '+(node.name||node.symbol||'节点')));
      }
      return '<rect x="'+(x(start)-24)+'" y="'+y+'" width="'+((end-start)*step-5)+'" height="'+(182-y)+'" fill="none" stroke="'+color+'" stroke-dasharray="5 4"/>'+
        '<polyline fill="none" stroke="'+color+'" stroke-width="2" points="'+points.map(p=>x(dates.indexOf(p.date))+','+boardY(p.board)).join(' ')+'"/>';
    }).join('');
    const hitAreas=days.map((d,i)=>'<g class="cockpit-date-column" role="button" tabindex="0" aria-label="'+d.date+
      '" data-cockpit-date="'+d.date+'"'+(d.date===data.date?' aria-current="date"':'')+'><title>'+d.date+' '+plain(d.phase)+
      '</title><rect x="'+(x(i)-28)+'" y="6" width="56" height="346" fill="transparent"/></g>').join('');
    const columns=days.map((d,i)=>{
      let tide=257;
      const bars=Object.entries(d.top_themes_counts).map(([t,n])=>{
        const h=57*n/tideMax;tide-=h;
        return '<rect x="'+(x(i)-14)+'" y="'+tide+'" width="28" height="'+h+'" fill="'+colors[themes.indexOf(t)%colors.length]+'"><title>'+esc(t)+' '+n+'</title></rect>';
      }).join('');
      const volume=44*(d.market_volume_trillion||0)/volumeMax;
      return '<g data-chart-date="'+d.date+'">'+bars+'<rect x="'+(x(i)-14)+'" y="'+(311-volume)+'" width="28" height="'+volume+'" fill="#6581a5"/>'+
        '<rect x="'+(x(i)-24)+'" y="319" width="48" height="9" rx="3" fill="'+phaseColors[d.phase]+'"/>'+
        '<text text-anchor="middle" x="'+x(i)+'" y="347">'+d.date.slice(5)+'</text></g>';
    }).join('');
    return '<div class="cockpit-scroll cockpit-panorama-scroll"><svg class="cockpit-panorama" style="width:'+width+'px" viewBox="0 0 '+width+' 355" aria-label="22日周期、题材潮汐与成交额">'+
      hitAreas+'<g pointer-events="none"><line x1="13" x2="'+(width-10)+'" y1="'+boardY(7)+'" y2="'+boardY(7)+'" stroke="#ba7e30" stroke-dasharray="3 5"/><text x="'+(width-32)+'" y="'+(boardY(7)-4)+'">7B</text>'+
      boxes+'</g>'+columns+labels.join('')+'</svg></div><p class="cockpit-legend">'+themes.map((t,i)=>'<span style="color:'+colors[i%colors.length]+'">● '+esc(t)+'</span>').join(' ')+'</p>'+
      '<label>复盘日 <select id="cockpit-date"><option value="">最新交易日</option>'+options(data.available_dates,date)+'</select></label>'+
      (unlocked?'<details data-persist="cycle-editor"><summary>周期标定</summary>'+button('data-cycle','new','新增周期')+
       cycles.map(c=>'<p>'+esc(c.name||c.cycle_id)+' · '+esc(c.cycle_id)+' '+button('data-cycle',c.cycle_id,'修正')+'</p>').join('')+'</details>':'');
  }

  function tracks({available,reason,tracks:series}) {
    if(!available)return empty(reason);
    const minute=time=>{const [h,m,s]=time.split(':').map(Number);return h*60+m+s/60;};
    const tx=time=>50+(minute(time)-570)*2.55;
    const max=Math.max(1,...series.flatMap(s=>s.points.map(p=>Math.abs(p.value))));
    const y=v=>91-60*v/max;
    const ranges=[];
    const times=[...new Set(series.flatMap(s=>s.points.map(p=>p.time)))].sort();
    for(const time of times){
      const latest=ranges.at(-1);
      if(latest && minute(time)-minute(latest.end)<=3)latest.end=time;
      else ranges.push({start:time,end:time});
    }
    return '<div class="cockpit-scroll"><svg class="cockpit-wide" viewBox="0 0 940 170" aria-label="各题材净封板数">'+
      ranges.map(({start,end})=>'<rect class="cockpit-track-window" x="'+tx(start)+'" y="24" width="'+
        Math.max(2,tx(end)-tx(start))+'" height="121"><title>已采集 '+start+'–'+end+'</title></rect>').join('')+
      ['09:30','10:30','11:30','13:00','14:00','15:00'].map(t=>'<text x="'+tx(t+':00')+'" y="161">'+t+'</text>').join('')+
      '<line x1="50" x2="892" y1="91" y2="91" stroke="#8495a8"/>'+series.map((s,i)=>{
        const color=colors[i];
        return s.points.map((p,j)=>{
          const last=s.points[j-1];
          return (last && minute(p.time)-minute(last.time)<=3?'<line x1="'+tx(last.time)+'" x2="'+tx(p.time)+'" y1="'+y(last.value)+'" y2="'+y(p.value)+'" stroke="'+color+'" stroke-width="2"/>':'')+
            '<circle cx="'+tx(p.time)+'" cy="'+y(p.value)+'" r="'+(p.inflection?4:2)+'" fill="'+color+'"><title>'+esc(s.theme)+' '+esc(p.time)+' '+p.value+'</title></circle>';
        }).join('');
      }).join('')+'</svg></div><p class="cockpit-legend">'+series.map((s,i)=>'<span style="color:'+colors[i]+'">● '+esc(s.theme)+'</span>').join(' ')+'</p>'+
      '<p class="cockpit-track-note">底色为已采集时段 · 最新采样 '+esc(times.at(-1))+'</p>';
  }

  function sectorPanel() {
    const d=data.sector_details[theme];
    if(!d)return empty('暂无可核对板块');
    return '<h3>'+esc(theme)+'</h3><div class="cockpit-grid">'+d.skeleton.map(s=>
      '<article class="cockpit-card"><h4>'+esc(s.name)+' <small>'+esc(s.symbol)+'</small></h4><p>'+esc(s.role)+' · '+(s.role_source==='human'?'✎ 人工':'算法')+
      ' · '+esc(s.chip_quality)+' '+esc(s.reg_badge)+'</p><p>'+num(s.pct_chg,'%')+' · '+num(s.amount == null?null:s.amount/1e8,' 亿')+' · 换手 '+num(s.turnover_rate,'%')+' · 首封 '+plain(s.first_limit_time)+'</p>'+
      (s.note?'<p>'+esc(s.note)+'</p>':'')+button('data-edit-stock',s.symbol,'改标')+
      '<details data-persist="life-'+s.symbol+'"><summary>轨迹</summary>'+rowTable(['日期','身位','涨跌','封板','换手','成交额（亿）','备注'],
       s.lifecycle.map(p=>[p.date,p.board_tag,num(p.pct_chg,'%'),p.seal_time,num(p.turnover_rate,'%'),num(p.amount==null?null:p.amount/1e8),p.note]))+'</details></article>').join('')+'</div>'+
      '<div class="cockpit-ladder">'+d.ladder.map(l=>'<span class="'+(l.is_gap?'cockpit-gap':'')+'">'+l.board+'B · '+(l.is_gap?'断层':l.count+' 封')+' · '+l.broken_count+' 炸</span>').join('')+'</div>'+
      '<p>全市场晋级率 '+Object.entries(data.environment.tier_promotion_rates).map(([k,r])=>({'1_to_2':'1进2','2_to_3':'2进3','3_to_4_plus':'3进4+'}[k])+' '+num(r.rate_pct,'%')+' ('+num(r.numerator)+'/'+num(r.denominator)+')').join(' · ')+'</p>'+
      Object.entries(d.crowd_sessions).filter(([k,list])=>k!=='unknown'||list.length).map(([k,list])=>'<details data-persist="crowd-'+k+'"><summary>'+
      ({early:'早盘前排',midday:'盘中发酵',late:'午后尾盘偷袭 · 次日防核',unknown:'封板时间待核验'}[k])+' · '+list.length+' 只</summary>'+
      (list.map(s=>'<p>'+esc(s.name)+' · '+esc(s.first_seal||'—')+' · '+num(s.change_pct,'%')+' '+button('data-promote',s.symbol,'提拔')+'</p>').join('')||empty('暂无标的'))+'</details>').join('');
  }

  function riskPanel(risk) {
    return '<div class="cockpit-grid"><div><h3>近 3 日断板高标反馈</h3><p>'+plain(risk.conclusion)+'</p>'+
      (risk.recent_broken_feedback.length?rowTable(['标的','断板日','昨高','今日','反馈'],risk.recent_broken_feedback.map(r=>[r.name,r.broken_date,r.prev_board+'B',num(r.today_pct,'%'),r.feedback_tag])):empty('暂无已核验的断板高标'))+
      '</div><div><h3>监管异动 · 10日 +100% / 30日 +200%</h3>'+ (risk.regulatory_watch.map(r=>'<article class="cockpit-card"><strong>'+plain(r.name)+'</strong><p>'+esc(r.basis_note)+'</p>'+
      [[10,100,r.dev_10d_pct],[30,200,r.dev_30d_pct]].map(([d,max,val])=>'<div>'+d+'日 '+num(val,'%')+(val==null?'':' <progress aria-label="'+d+'日偏离" max="'+max+'" value="'+Math.max(0,val)+'"></progress>')+'</div>').join('')+'</article>').join('')||empty('暂无符合监控条件的高标'))+'</div></div>';
  }

  function microPanel(micro) {
    const events=micro.shatter_sync_events.map(e=>{
        const series=Object.values(e.mini_series);
        const color=['#d74e64','#557cd4'];
        const all=series.flat(), lo=Math.min(...all.map(p=>p.pct)), hi=Math.max(...all.map(p=>p.pct));
        const x=t=>{ const [h,m,s]=t.split(':').map(Number); return 10+(h*3600+m*60+s-e.anchor_seconds+60)*0.95; };
        const lines=all.length?'<svg class="cockpit-mini" viewBox="0 0 250 75" aria-label="真实分钟涨幅"><line x1="67" x2="67" y1="1" y2="75" stroke="currentColor" stroke-dasharray="4 4"/>'+
          series.map((points,i)=>'<polyline fill="none" stroke="'+color[i]+'" stroke-width="2" points="'+points.map(p=>x(p.time)+','+(65-55*(p.pct-lo)/Math.max(1,hi-lo))).join(' ')+'"/>').join('')+'</svg>':'';
        return '<article class="cockpit-card">'+esc(e.name)+' → '+esc(e.response_name)+' · '+(e.delta_seconds>0?'+':'')+e.delta_seconds+'s · '+
          ({cross_surge:'跨板块响应',same_catchup:'同板块补位',negative_follow:'同步走弱'}[e.relation_type])+'<p>'+ (e.timing_basis==='observed_transition'?'按采样观察时刻对齐':'按来源炸板时刻对齐')+'</p>'+lines+'</article>';
      });
    const remaining=events.slice(4);
    return '<div class="cockpit-grid"><div><h3>炸板 · 前 1 分钟至后 3 分钟同步</h3><div class="cockpit-sync-events">'+
      (events.slice(0,4).join('')||empty('暂无已核验同步事件'))+
      (remaining.length?'<details data-persist="sync-events"><summary>展开其余 '+remaining.length+' 条</summary>'+remaining.join('')+'</details>':'')+
      '</div></div><div><h3>封板后 5 分钟带动性</h3>'+
      (micro.drive_rankings.map(r=>'<article class="cockpit-card"><strong>'+esc(r.name)+'</strong><p>'+
       (r.responses.map(p=>esc(p.name)+' +'+p.delta_seconds+'s').join(' · ')|| (micro.minute_evidence?'未观察到快速响应':'分钟证据不足'))+
       ' · 15分钟其余已观测 '+r.agg_more_count+' 只</p></article>').join('')||empty('暂无可对齐的核心封板'))+'</div></div>';
  }

  function decision(d) {
    return '<ul class="cockpit-checklist">'+d.resonance_checklist.map(c=>'<li><strong data-result="'+c.status+'">'+
      ({pass:'通过',fail:'未通过',wait:'待验'}[c.status])+'</strong> '+plain(c.title)+'<p>'+plain(c.evidence)+'</p></li>').join('')+
      '</ul><form id="cockpit-journal"><h3>明日 09:25 竞价剧本</h3>'+Object.entries(d.tomorrow_anchors).map(([k,v])=>
      '<label>'+({emotion:'情绪锚',entry:'核心进场锚',exclusion:'补涨与禁区'}[k])+'<textarea name="'+k+'" '+(unlocked?'':'readonly')+'>'+esc(v)+'</textarea></label>').join('')+
      '<label>周期阶段<select name="phase_override" '+(unlocked?'':'disabled')+'>'+options(['随算法','冰点','启动','发酵','主升','高潮','分歧切换','退潮','混沌'],data.environment.phase_source==='human'?data.environment.phase:'随算法')+'</select></label>'+
      '<label>复盘手记<textarea name="memo_text" '+(unlocked?'':'readonly')+'>'+esc(d.daily_memo)+'</textarea></label>'+
      '<button '+(unlocked?'':'disabled')+'>保存复盘</button></form>';
  }

  function render({revealDate=false}={}) {
    root.querySelector('[data-auth]').textContent=unlocked?'✎ 人工标定已解锁':'🔒 只读模式 / 解锁人工标定';
    if(!data?.environment){content.innerHTML=empty(data?.error||'等待工作台快照');return;}
    const open=[...content.querySelectorAll('details[open][data-persist]')].map(el=>el.dataset.persist);
    const scrolls=[...content.querySelectorAll('.cockpit-scroll')].map(el=>el.scrollLeft);
    const e=data.environment;
    if(!data.sector_details[theme])theme=data.sectors_overview[0]?.theme||'';
    const kpis=[['全市场成交额',num(e.market_volume_trillion,' 万亿',3)],['较昨增减',num(e.market_volume_delta,' 万亿',3)],
      ['指数共振',e.index_resonance.label],['最高板',num(e.max_board,'B')],['涨停',num(e.limit_up_count)],['炸板率',num(e.broken_rate,'%')],
      ['跌停 / 核按钮',num(e.limit_down_count)+' / '+num(e.nuke_count)],['昨涨停溢价',num(e.prev_limit_up_premium,'%')]];
    content.innerHTML=module(0,'出手环境','<div class="cockpit-light" data-phase="'+esc(e.traffic_light)+'"><strong>'+plain(e.phase)+'</strong> · '+plain(e.discipline_rule)+' · '+(e.phase_source==='human'?'人工':'算法')+'</div>'+
      '<dl class="cockpit-kpis">'+kpis.map(([k,v])=>'<div><dt>'+k+'</dt><dd>'+plain(v)+'</dd></div>').join('')+'</dl><p>'+
      Object.entries(e.index_resonance.indices).map(([k,v])=>esc(k)+' '+num(v,'%')).join(' · ')+'</p>')+
      module(1,'周期全景 · 题材潮汐 · 量能',panorama(data.month_panorama))+
      module(2,'亏钱效应探针',riskPanel(data.risk_probe))+
      module(3,'活跃板块与分时强弱','<div class="cockpit-grid">'+data.sectors_overview.map(s=>'<button type="button" class="cockpit-sector" data-sector="'+esc(s.theme)+'" aria-pressed="'+(theme===s.theme)+'"><strong>'+esc(s.theme)+'</strong><span>'+esc(s.state_label)+' · '+esc(s.flow_summary)+' · '+num(s.total_amount/1e8,' 亿')+'</span></button>').join('')+'</div>'+tracks(data.intraday_sector_tracks))+
      module(4,'板块角色与梯队',sectorPanel())+module(5,'盘中微观复盘',microPanel(data.micro_events))+
      module(6,'六项共振与次日复盘计划',decision(data.decision_cockpit));
    content.querySelectorAll('[data-persist]').forEach(el=>{el.open=open.includes(el.dataset.persist);});
    content.querySelectorAll('.cockpit-scroll').forEach((el,i)=>{el.scrollLeft=scrolls[i]||0;});
    const selected=content.querySelector('[aria-current="date"][data-cockpit-date]');
    if(revealDate&&selected){
      const viewport=selected.closest('.cockpit-panorama-scroll');
      const visible=viewport.getBoundingClientRect(), column=selected.getBoundingClientRect();
      if(column.left<visible.left || column.right>visible.right){
        viewport.scrollLeft+=column.left-visible.left-(viewport.clientWidth-column.width)/2;
      }
    }
  }

  async function load(force=false, selectionChanged=false) {
    if(!active() || document.hidden || (busy&&!force))return;
    const version=++serial;
    busy=true;
    try {
      const next=await window.ChanData.getJSON('/api/cn/cockpit?days=22'+(date?'&date='+encodeURIComponent(date):''));
      if(version!==serial || !active())return;
      if(next.status==='unavailable'){
        if(!data?.environment){data=next;render();}
        throw Error(next.error||next.detail||'当前没有可用的复盘快照。');
      }
      const revealDate=selectionChanged || next.date!==data?.date;
      const changed=next.observed_at!==data?.observed_at || next.date!==data?.date || force;
      data=next;
      status.textContent=[next.date,({stale:'快照滞后',partial:'来源部分缺失',historical:'历史快照',current:'盘中快照',closed:'收盘快照'}[next.status]),next.collection_error, ['error','stale'].includes(next.sources?.market_context?.status)?'量能与指数来源暂不可用':null, next.sources?.active_movers?.status==='error'?'强势股来源暂不可用':null].filter(Boolean).join(' · ');
      if(changed && (force || !root.querySelector('#cockpit-journal :focus')))render({revealDate});
    } catch(err) {
      if(version===serial&&active())status.textContent=(err.message||'读取工作台快照失败。')+(data?.environment?' · 保留上次快照 '+data.date:'');
    } finally {if(version===serial)busy=false;}
  }

  async function write(path, payload) {
    const response=await fetch('/api/cn/'+path,{method:'POST',headers:{'Content-Type':'application/json','x-api-token':token},body:JSON.stringify(payload)});
    if(!response.ok){
      const result=await response.json().catch(()=>null);
      throw Error(typeof result?.detail==='string'&&result.detail ? result.detail : '保存失败（HTTP '+response.status+'）');
    }
  }

  function show(title,body,kind) {
    dialog.innerHTML='<form data-kind="'+kind+'"><h2>'+title+'</h2>'+body+'<p role="alert"></p><button type="submit">确认</button> <button type="button" data-close>取消</button></form>';
    dialog.showModal();
  }

  root.addEventListener('click',ev=>{
    const target=ev.target.closest('button,[data-cockpit-date],[data-chart-date]');
    if(!target)return;
    const a=target.dataset;
    if('close' in a)dialog.close();
    if('retry' in a)load(true);
    if('auth' in a)show('解锁人工标定','<label>写权限口令<input name="token" type="password" autocomplete="off"></label>','auth');
    if(a.cockpitDate||a.chartDate){date=a.cockpitDate||a.chartDate;load(true,true);}
    if(a.sector){theme=a.sector;render();content.querySelectorAll('[data-sector]').forEach(el=>{if(el.dataset.sector===theme)el.focus();});}
    if(a.cycle && unlocked){
      const c=data.month_panorama.cycles.find(item=>item.cycle_id===a.cycle)||{};
      const fields=[['cycle_id','周期 ID'],['name','周期名称'],['theme','主驱动题材'],['parent_cycle_id','父周期 ID'],
                    ['start_date','起始日'],['end_date','结束日'],['anchor_symbol','锚定标的代码'],
                    ['node_date','节点日'],['node_type','节点类型'],['note','备注']];
      show('周期标定',fields.map(([key,label])=>'<label>'+label+'<input name="'+key+'" type="'+
        (key.endsWith('_date')?'date':'text')+'" value="'+esc(c[key])+'" '+(key==='cycle_id'&&c.cycle_id?'readonly':'')+'></label>').join('')+(c.updated_at?'<label><input type="checkbox" name="delete"> 删除周期标定</label>':''),'cycle');
    }
    if(a.editStock || a.promote) {
      if(!unlocked){show('解锁人工标定','<label>写权限口令<input name="token" type="password" autocomplete="off"></label>','auth');return;}
      const d=data.sector_details[theme];
      const stock=[...d.skeleton,...Object.values(d.crowd_sessions).flat()].find(s=>s.symbol===(a.editStock||a.promote));
      const mark=stock.mark||{};
      show((a.promote?'提拔 ':'改标 ')+esc(stock.name),
        '<input type="hidden" name="symbol" value="'+esc(stock.symbol)+'"><label>主驱动题材<input name="theme_override" value="'+esc(mark.theme_override)+'"></label>'+
        '<label>角色<select name="role">'+options(['随算法','总龙头','板块中军','补涨龙','穿越龙','核心小弟','节点票','后排跟风'],mark.role)+'</select></label>'+
        '<label>周期 ID<input name="cycle_parent_id" value="'+esc(mark.cycle_parent_id)+'"></label><label>备注<textarea name="note">'+esc(mark.note)+'</textarea></label>'+
        '<label><input type="checkbox" name="is_promoted" '+(a.promote||mark.is_promoted?'checked':'')+'> 提拔到骨架</label>'+
        '<label><input type="checkbox" name="delete"> 清除人工标定</label>','role');
    }
  });
  root.addEventListener('keydown',ev=>{
    if(ev.target.dataset.cockpitDate && ['Enter',' '].includes(ev.key)){ev.preventDefault();date=ev.target.dataset.cockpitDate;load(true,true);}
  });
  root.addEventListener('change',ev=>{
    if(ev.target.id==='cockpit-date'){date=ev.target.value;load(true,true);}
  });
  root.addEventListener('submit',async ev=>{
    ev.preventDefault();
    const form=ev.target, fields=Object.fromEntries(new FormData(form));
    const submit=form.querySelector('button');
    submit.disabled=true;
    try {
      if(form.dataset.kind==='auth'){
        const response=await fetch('/api/cn/auth/status',{cache:'no-store',headers:{'x-api-token':fields.token}});
        const auth=await response.json();
        if(!auth.authorized)throw Error(auth.enabled?'口令无效':'服务端未开放写权限');
        token=fields.token;unlocked=true;dialog.close();render();
      } else if(form.dataset.kind==='cycle'){
        const values=Object.fromEntries(Object.entries(fields).map(([key,value])=>[key,value||null]));
        await write('overrides/cycle',fields.delete==='on'?{cycle_id:fields.cycle_id,delete:true}:values);
        dialog.close();await load(true);
      } else if(form.dataset.kind==='role'){
        await write('overrides/role',{...fields,trade_date:data.date,role:fields.role==='随算法'?null:fields.role,
          is_promoted:fields.is_promoted==='on',delete:fields.delete==='on'});
        dialog.close();await load(true);
      } else {
        await write('journal',{trade_date:data.date,phase_override:fields.phase_override==='随算法'?null:fields.phase_override,
          memo_text:fields.memo_text,tomorrow_anchors:{emotion:fields.emotion,entry:fields.entry,exclusion:fields.exclusion}});
        await load(true);status.textContent+=' · 已保存';
      }
    } catch(err) {(form.querySelector('[role=alert]')||status).textContent=err.message;}
    finally {submit.disabled=false;}
  });
  function sync() {
    clearInterval(timer);
    if(active()&&!document.hidden){load();timer=setInterval(load,30000);}
    else {serial++;busy=false;if(dialog.open)dialog.close();}
  }
  window.addEventListener('chan-market',sync);
  window.addEventListener('online',()=>load(true));
  document.addEventListener('visibilitychange',sync);
  sync();
}());

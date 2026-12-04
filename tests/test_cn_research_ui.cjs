const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');

(async()=>{
  const base='http://127.0.0.1:18489';
  const server=spawn('python',['-m','uvicorn','tests.paper_fixture_server:app','--host','127.0.0.1','--port','18489','--log-level','error'],{cwd:path.resolve(__dirname,'..'),stdio:['ignore','ignore','pipe']});
  let logs='',browser;
  server.stderr.on('data',b=>logs+=b.toString());
  try {
    let ready=false;
    for(let i=0;i<100;i++){
      try{if((await fetch(base+'/api/cn/cockpit')).ok){ready=true;break;}}catch(_){}
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    assert.ok(ready,logs);
    browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',args:['--no-sandbox']});
    const page=await browser.newPage({viewport:{width:375,height:812},reducedMotion:'reduce'});
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.goto(base);
    await page.locator('[data-market="cn"]').click();
    const root=page.locator('#cn-cockpit');
    await root.locator('#cockpit-module-6').waitFor();
    assert.equal(await root.locator('.cockpit-module').count(),7);
    assert.equal(await root.locator('[data-cockpit-date]').count(),22);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),375);
    const overlaps=await root.locator('.cockpit-kpis > div,.cockpit-sector').evaluateAll(cards=>cards.some(card=>{
      const [label,value]=[...card.children].map(el=>el.getBoundingClientRect());
      return label&&value&&label.bottom>value.top+1;
    }));
    assert.equal(overlaps,false,'mobile labels and values occupy distinct rows');
    const nav=page.locator('.cn-bottom');
    assert.equal(await nav.isVisible(),false);
    await page.locator('.cockpit-legacy > summary').click();
    assert.equal(await nav.isVisible(),true);
    assert.equal(await nav.evaluate(el=>getComputedStyle(el).position),'static');
    await page.locator('.cockpit-legacy > summary').click();
    assert.equal(await nav.isVisible(),false);

    await root.locator('#cockpit-module-1').scrollIntoViewIfNeeded();
    const selectedVisible=()=>root.locator('[aria-current=date]').evaluate(el=>{
      const column=el.getBoundingClientRect(), frame=el.closest('.cockpit-panorama-scroll').getBoundingClientRect();
      return column.left>=frame.left-1 && column.right<=frame.right+1;
    });
    assert.ok(await selectedVisible(),'latest date starts inside mobile viewport');
    assert.ok(await root.locator('.cockpit-panorama-scroll').evaluate(el=>el.scrollLeft>0));
    assert.ok(await root.locator('[data-chart-date="2026-10-29"] rect:has(title)').first().evaluate(el=>{
      const rect=el.getBoundingClientRect();
      const hit=document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
      return hit===el;
    }), 'tide bar retains the pointer and tooltip');
    assert.ok(await root.locator('.cockpit-chart-label rect').count());
    assert.match(await root.locator('.cockpit-track-note').innerText(),/15:00:00/);
    assert.equal(await root.locator('.cockpit-sync-events > article:visible').count(),4);
    const extra=root.locator('[data-persist=sync-events]');
    await extra.locator('summary').click();
    assert.ok(await extra.locator('article:visible').count()>0);
    await extra.locator('summary').click();

    for(const viewport of [{width:1280,height:900},{width:375,height:812}]){
      await page.setViewportSize(viewport);
      await page.reload();
      await root.locator('#cockpit-module-6').waitFor();
      assert.ok(await selectedVisible());
      assert.equal(await nav.isVisible(),false);
      if(viewport.width===1280){
        const columns=await root.locator('.cockpit-kpis').evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(' ').length);
        assert.equal(columns,4);
      }
      if(process.env.COCKPIT_SCREENSHOT_DIR){
        fs.mkdirSync(process.env.COCKPIT_SCREENSHOT_DIR,{recursive:true});
        const device=viewport.width===1280?'desktop':'mobile';
        await page.screenshot({path:path.join(process.env.COCKPIT_SCREENSHOT_DIR,'review-'+device+'-v2.png'),fullPage:true});
      }
    }
    await root.locator('#cockpit-date').selectOption({index:22});
    await root.locator('.cockpit-date-column[aria-current=date]:first-child').waitFor();
    assert.ok(await selectedVisible(),'selector reveals a date outside the previous viewport');
    await root.locator('#cockpit-date').selectOption('');
    await root.locator('.cockpit-wide').waitFor();

    const wide=root.locator('.cockpit-panorama');
    assert.ok((await wide.boundingBox()).width>=960);
    await root.locator('[data-cockpit-date="2026-10-28"]').click();
    await root.locator('#cockpit-module-3').getByText('缺少足够的真实盘中分钟快照').waitFor();
    await root.locator('#cockpit-date').selectOption('');
    await root.locator('.cockpit-wide').waitFor();
    await page.route('**/api/cn/cockpit?**',async route=>{
      const response=await route.fetch();
      const halfDay=await response.json();
      for(const track of halfDay.intraday_sector_tracks.tracks){
        track.points=track.points.filter(point=>point.time<='11:30:00');
      }
      await route.fulfill({json:halfDay});
    },{times:1});
    await root.locator('[data-retry]').click();
    await root.getByText('底色为已采集时段 · 最新采样 11:30:00').waitFor();
    assert.equal(await root.locator('.cockpit-track-window').count(),1);
    await root.locator('[data-retry]').click();
    await root.getByText('底色为已采集时段 · 最新采样 15:00:00').waitFor();
    await root.locator('[data-sector="半导体"]').click();
    await root.locator('#cockpit-module-4').getByRole('heading',{name:'半导体',exact:true}).waitFor();
    await root.locator('[data-sector="机器人"]').click();
    await root.getByText('轨迹',{exact:true}).first().click();
    await root.locator('[data-persist^="life-"][open] table').first().waitFor();
    for(const group of ['early','midday','late']){
      await root.locator('[data-persist="crowd-'+group+'"] summary').click();
      assert.equal(await root.locator('[data-persist="crowd-'+group+'"][open]').count(),1);
    }
    await root.locator('[data-auth]').click();
    await root.locator('input[name=token]').fill('fixture-cockpit');
    await root.getByRole('button',{name:'确认',exact:true}).click();
    await root.getByRole('button',{name:'✎ 人工标定已解锁'}).waitFor();
    await root.locator('[data-persist=cycle-editor] summary').click();
    await root.getByRole('button',{name:'新增周期'}).click();
    await root.locator('dialog input[name=cycle_id]').fill('polish-test');
    await root.locator('dialog input[name=name]').fill('临时周期');
    await root.getByRole('button',{name:'确认',exact:true}).click();
    await root.locator('[data-cycle=polish-test]').click();
    await root.getByLabel('删除周期标定').check();
    await root.getByRole('button',{name:'确认',exact:true}).click();
    await root.locator('[data-cycle=polish-test]').waitFor({state:'detached'});
    const missing='**/api/cn/cockpit?**';
    await page.route(missing,route=>route.fulfill({json:{status:'unavailable'}}),{times:1});
    await root.locator('[data-retry]').click();
    await page.waitForFunction(()=>document.querySelector('#cn-cockpit [role=status]').textContent.includes('当前没有可用的复盘快照'));
    assert.equal(await root.locator('.cockpit-module').count(),7);
    const promote=root.locator('[data-persist="crowd-early"] [data-promote]').first();
    const code=await promote.getAttribute('data-promote');
    await promote.click();
    await root.locator('dialog textarea[name=note]').fill('节点承接已复核');
    await root.getByRole('button',{name:'确认',exact:true}).click();
    await root.locator('[data-edit-stock="'+code+'"]').waitFor();
    await root.locator('textarea[name=memo_text]').fill('收盘复盘');
    await root.getByRole('button',{name:'保存复盘'}).click();
    await page.waitForFunction(()=>document.querySelector('#cn-cockpit [role=status]').textContent.includes('已保存'));
    const saved=await (await fetch(base+'/api/cn/cockpit')).json();
    assert.equal(saved.decision_cockpit.daily_memo,'收盘复盘');
    assert.ok(saved.sector_details['机器人'].skeleton.some(r=>r.symbol===code&&r.note==='节点承接已复核'));
    await page.clock.install();
    let started;
    const request=new Promise(resolve=>{started=resolve;});
    await page.route('**/api/cn/cockpit?**',()=>{started();return new Promise(()=>{});});
    await root.locator('[data-retry]').click();
    await request;
    await page.clock.runFor(15010);
    await page.waitForFunction(()=>/请求超时.*保留上次快照/.test(document.querySelector('#cn-cockpit [role=status]').textContent));
    assert.equal(await root.locator('.cockpit-module').count(),7);
    await page.unroute('**/api/cn/cockpit?**');
    await page.evaluate(()=>window.dispatchEvent(new Event('online')));
    await page.waitForFunction(()=>!document.querySelector('#cn-cockpit [role=status]').textContent.includes('请求超时'));
    await page.locator('[data-market="us"]').click();
    assert.equal(await root.isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log('A-share cockpit UI passed');
  } finally {
    await browser?.close();
    server.kill();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

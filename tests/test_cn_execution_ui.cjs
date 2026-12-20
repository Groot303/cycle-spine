const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
(async()=>{
  const base='http://127.0.0.1:18537';
  const server=spawn('python',['-m','uvicorn','tests.paper_fixture_server:app','--port','18537'],{stdio:'ignore'});
  let browser;
  try{
    let ready=false;
    for(let i=0;i<120;i++){
      try{if((await fetch(base+'/api/cn/strategy-lab')).ok){ready=true;break}}catch{}
      await new Promise(r=>setTimeout(r,150));
    }
    assert.ok(ready,'fixture unavailable');
    browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--no-sandbox']});
    for(const [label,width,height] of [['desktop',1280,900],['mobile',375,812]]){
      const page=await browser.newPage({viewport:{width,height}});
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      page.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
      await page.goto(base+'/spine/');
      await page.getByRole('button',{name:'执行单 & 持仓风控'}).click();
      await page.getByText(/离线示例/).waitFor();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      const v4=page.getByTestId('v4-capital');
      await v4.getByText('v4 资金行为 × 竞价 × 催化共振（近 1 年实证）').waitFor();
      for (const text of ['机构真金白银净买 + 催化共振跟随','游资合力 + 09:25 官方竞价抢筹共振','政策/产业异动大催化共振核心','官方 09:25 竞价抢筹 × 情绪门控 × 反拥挤','2026 双轨组合（ETF双舱 + V4 资金狙击）']) {
        await v4.getByText(text).first().waitFor();
      }
      if(label==='desktop'){
        const v4Tables=v4.locator('.v4-capital-grid table');
        const cnt4=await v4Tables.count();
        assert.ok(cnt4>=4,'expected 4 v4 strategy tables');
        for(let i=0;i<cnt4;i++){
          const ov=await v4Tables.nth(i).evaluate(t=>({width:t.parentElement.clientWidth,scroll:t.parentElement.scrollWidth}));
          assert.ok(ov.width>=ov.scroll,'desktop v4 card clips metrics: '+JSON.stringify(ov));
        }
      }
      const v3=page.getByTestId('v3-fullmarket');
      await v3.getByText('v3 全市场 5,000+ 股 + 真实情绪周期（2021–2026）').waitFor();
      for (const text of ['全市场情绪共振容量龙头','全市场真实冰点破局先锋','全市场容量趋势中军波段','全市场情绪绿灯缩量低吸','双轨组合（ETF双舱+绿灯个股狙击）']) {
        await v3.getByText(text).first().waitFor();
      }
      if(label==='desktop'){
        const v3Tables=v3.locator('.v3-fullmarket-grid table');
        const cnt=await v3Tables.count();
        assert.ok(cnt>=4,'expected 4 v3 strategy tables');
        for(let i=0;i<cnt;i++){
          const ov=await v3Tables.nth(i).evaluate(t=>({width:t.parentElement.clientWidth,scroll:t.parentElement.scrollWidth}));
          assert.ok(ov.width>=ov.scroll,'desktop v3 card clips metrics: '+JSON.stringify(ov));
        }
      }
      const grid=page.locator('.walkforward-grid');
      const card=grid.locator(':scope > div').filter({hasText:'ETF 双舱慢趋势'});
      for (const text of ['2023 外推','IS','历史留出','研究观察','胜率','回撤']) {
        await card.getByText(text,{exact:true}).waitFor();
      }
      const table=card.locator('table');
      const overflow=await table.evaluate(t=>({width:t.parentElement.clientWidth,scroll:t.parentElement.scrollWidth}));
      if(label==='desktop') assert.ok(overflow.width>=overflow.scroll,'desktop card clips metrics');
      assert.deepEqual(errors,[]);
      if(process.env.SCREENSHOT_DIR){
        fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'plan-'+label+'.png'),fullPage:true});
      }
      await page.close();
    }
  }finally{if(browser)await browser.close();server.kill('SIGTERM')}
})().catch(e=>{console.error(e);process.exitCode=1});

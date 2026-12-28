// Run with node tests/mind_browser.cjs and Playwright installed. No live panel or account.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const web=path.resolve(__dirname,'../panel/web');
const tabs=['/mind','/mind-state','/mind-actions','/understanding','/mind-history','/mind-tools','/mind-settings'];
const content=['.mi-board','.mi-phase','.mi-event','#stat:not(:empty)','.mi-entry','.mi-select','.mi-setting'];
async function exercise(browser,embedded){
  const page=await browser.newPage();
  page.setDefaultTimeout(4500);
  const errors=[];
  const turns=['第一条','第二条'].map((text,id)=>({id:String(id),private:true,text,at:100+id,results:[],receipts:[]}));
  Object.assign(turns[1],{unverified:true,bound_current:true,grounding_error:'prior_mismatch'});
  Object.assign(turns[0],{evidence:{relation:'follow',anchor:'第二个',prior:'海边还是山里',role:'assistant'},
    practice:['本轮参考','先听完，再看是否需要建议'],choice:{need:'互动',move:'回应'},inner_events:[['abcd123','待核']],
    delivery:'voice',delivery_focus:'亲口回应',delivery_states:{voice:'failed'},plan_status:'ready',plan_ms:502,elapsed_ms:2310,reply_requests:2,
    recall_ms:37,rerank:"picked",rerank_ms:143,rerank_tokens:{prompt_tokens:120,completion_tokens:4,total_tokens:124},
    plan_tokens:{prompt_tokens:410,completion_tokens:65}});
  const prefs={practice:true,reflection:true,inner:true,record:true,recall:true,card:true,tools:true};
  let unavailable=false, requests=0;
  page.on('pageerror',e=>errors.push(e.message));
  const headers={'Access-Control-Allow-Origin':'null','Access-Control-Allow-Headers':'X-Nebula-Embed,Content-Type','Access-Control-Allow-Methods':'GET,POST,OPTIONS'};
  await page.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url()), u=url.pathname;
    const html=body=>route.fulfill({contentType:'text/html',body});
    if(url.host==='host.test')return html('<iframe style="position:fixed;inset:0;width:100%;height:100%;border:0" sandbox="allow-scripts" src="http://panel.test/mind?__nebula_embed=fixture"></iframe>');
    if(url.host!=='panel.test')return route.abort();
    if(u.startsWith('/web/')){
      const file=path.resolve(web,u.slice(5));
      if(!file.startsWith(web+path.sep)||!fs.existsSync(file))return route.abort();
      return route.fulfill({path:file,headers:{'Access-Control-Allow-Origin':'*'}});
    }
    if(tabs.includes(u)){
      let source=fs.readFileSync(path.join(web,u==='/understanding'?'understanding.html':'mind.html'),'utf8');
      if(embedded&&url.searchParams.get('__nebula_embed')==='fixture'){
        source=source.replace('<head>','<head><script>window.__nebulaEmbedToken="fixture"</script><script src="/web/js/embedded-panel.js"></script>');
      }
      return html(source);
    }
    if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
    if(embedded&&req.headers()['x-nebula-embed']!=='fixture')return route.fulfill({status:403,headers});
    const reply=json=>route.fulfill({json,headers});
    if(u==='/api/mind/inner')return reply({item:{status:'待核',at:1234567,source:'原文',sent:'再见',wish:'私密样本'}});
    if(u==='/api/mind'){
      requests++;
      if(unavailable)return route.fulfill({status:503,headers});
      if(req.method()==='POST')Object.assign(prefs,req.postDataJSON().changes);
      return reply({turns,preferences:prefs,scope:'test'});
    }
    if(u==='/api/mind/activity')return reply({at:100,mode:'clear',recording:true,actions:[{at:90,action:'reply',outcome:'sent'}]});
    if(u==='/api/understanding')return reply({has_card:true,profile:'测试卡'});
    return reply({ok:true,theme:'galaxy'});
  });
  await page.goto(embedded?'http://host.test/':'http://panel.test/mind');
  const f=embedded?page.frames()[1]:page.mainFrame();
  if(embedded)assert.equal(await f.evaluate(()=>window.origin),'null');
  for(let i=0;i<tabs.length;i++){
    if(i){
      const target=f.locator('.nv-tab[href="'+tabs[i]+'"]');
      if(!await target.count())await f.locator('.nv-diagnostics').click();
      await target.click();
    }
    await f.waitForURL(url=>url.pathname===tabs[i]);
    await f.locator(content[i]).first().waitFor();
    if(i===0){
      assert.equal(await f.locator('.mi-basis,.mi-plan,.nv-tab[href="/mind-tools"]').count(),0);
      assert.equal(await f.locator('.mi-reading a[href^="/mind-history?turn="]').count(),1);
      assert.match(await f.locator('.mi-reading').innerText(),/语音 · 未成功/);
    }
    if(i===5)assert.match(await f.locator('#mi-content').innerText(),/输入 410 · 输出 65/);
    if(i===3)assert.equal(await f.locator('#profile').inputValue(),'测试卡');
    else{
      assert.equal(await f.locator('#mi-content').getAttribute('aria-busy'),'false');
      assert.doesNotMatch(await f.locator('#mi-content').innerText(),/正在读取记录/);
    }
    if(i===0){
      const motion=f.locator('#mi-motion');
      if(embedded){
        // A fresh sandbox frame can paint before the host routes pointer events to it.
        // Establish real pointer delivery first, then test a single click.
        for(let attempt=0;attempt<5;attempt++){
          await page.mouse.move(0,0);
          await motion.hover();
          if(await motion.evaluate(el=>el.matches(':hover')))break;
          await f.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>done())));
        }
        assert(await motion.evaluate(el=>el.matches(':hover')), 'sandbox did not receive pointer');
      }
      assert.equal(await motion.getAttribute('aria-pressed'),'false');
      await motion.click();
      assert.equal(await f.locator('#mi-motion').getAttribute('aria-pressed'),'true');
      const before=requests;
      await Promise.all([
        page.waitForResponse(r=>r.request().method()==='GET'&&new URL(r.url()).pathname==='/api/mind'),
        f.locator('#mi-sync').click()
      ]);
      assert.ok(requests>before);
      if(embedded)assert.equal(new URL(f.url()).searchParams.get('__nebula_embed'),'fixture');
    }
    if(i===4){
      assert.match(await f.locator('.mi-basis').innerText(),/海边还是山里/);
      await f.locator('.mi-entry').last().click();
      assert.equal(await f.locator('.mi-reading h2').innerText(),'第二条');
      assert.match(await f.locator('.mi-reading').innerText(),/已确认本轮消息，但引用和前文对不上/);
    }
    if(i===5){
      await f.locator('.mi-select').selectOption('0');
      assert.match(await f.locator('#mi-content').innerText(),/中位 2\.3 秒.*额外规划 1 轮.*多次请求正文 1 轮/);
      for(const value of ['37 毫秒','已选出相关记忆','124 tokens','记忆筛选 0.1 秒'])
        assert((await f.locator('#mi-content').innerText()).includes(value),value);
      assert.match(await f.locator('#mi-content').innerText(),/规划 0\.5 秒/);
      assert.match(await f.locator('#mi-content').innerText(),/纠错经验 · 本轮参考/);
      assert.doesNotMatch(await f.locator('#mi-content').innerText(),/私密样本/);
      await f.getByText('私聊核对').click();
      await f.getByText('私密样本').waitFor({timeout:4000});
      await f.locator('.mi-select').selectOption('1');
      assert.match(await f.locator('#mi-content').innerText(),/第二条/);
    }
    if(i===6){
      assert.equal(await f.locator('.mi-setting input').count(),7);
      assert.equal(await f.getByRole('switch',{name:'长期纠错经验'}).isChecked(),true);
      assert.equal(await f.getByRole('switch',{name:'空闲时反思'}).isChecked(),true);
      await f.locator('.mi-setting input').first().click();
      await f.getByText('偏好已保存').waitFor();
      assert.equal(prefs.card,false);
      await f.getByRole('switch',{name:'保存理解记录'}).click();
      await f.getByRole('button',{name:'清空理解记录'}).click();
      await f.getByRole('button',{name:'取消',exact:true}).click();
      assert.equal(prefs.record,false);
      assert.equal(turns.length,2);
    }
  }
  unavailable=true;
  await f.locator('.nv-tab').first().click();
  await f.getByText('读取失败，请刷新重试。').waitFor();
  unavailable=false;
  await f.locator('#mi-sync').click();
  await f.locator('.mi-board').waitFor();
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('PASS',embedded?'sandbox':'standalone','7 tabs, motion, refresh, selection, preference and retry');
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH||undefined});
  try{await exercise(browser,true);await exercise(browser,false);}
  finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

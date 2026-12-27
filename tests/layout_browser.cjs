// Offline interaction tests. No account, server or user data required.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
const web=path.resolve(__dirname,'../panel/web');
const list=(n,create)=>Array.from({length:n},(_,i)=>create(i));
const stamp='2026-12-23 18:40';
const text='测试一段需要换行的较长文字。'.repeat(4);
const images=list(10,id=>({id,thumb:'/api/img',url:'/api/img',category:'test',tags:[]}));
const presets=['soft_floor','hard_floor','base_half_life.slow','max_half_life','weak_recall',
  'category_base.关系','category_cap.自我','category_factor.底线','category_factor.其他','future_option'];
const fixtures={
  '/api/status':{now:stamp,diary:{next:stamp}},
  '/api/breeze/status':{installed:true,state:{logged_in:true,claimed_today:false},log:['<div>sample</div>'.repeat(90)]},
  '/api/understanding':{has_card:true,profile:'测试'},
  '/api/persona':{items:[]},
  '/api/persona-history':{versions:[{at:100,id:18,reason:'<b>test</b>',risk:text}]},
  '/api/budget':{enabled:true,day:stamp,initialized:true,limits:{tokens:9000,calls:100},purpose_limits:{},
    purposes:[],waiting:[{queue:'job',id:99,state:'pending'}],
    auxiliary:{items:[{kind:'表达理解',known_calls:1,known_tokens:100,estimated_calls:1,estimated_tokens:21,calls:2}]}},
  '/api/lessons':{ok:true,pending:list(9,id=>({id,lesson:text,topic:'主题'})),active:[{id:103,lesson:'已生效'}]},
  '/api/interests':{interests:[{topic:"it's a test",at:100,weight:1}]},
  '/api/settings':{runtime:{matched:true,sharing:{plugins:{peer:{label:'示例插件',roles:['memory']}},providers:{voice:['peer']}}},categories:[
    {key:'forgetting',title:'遗忘',items:presets.map(path=>({file:'forgetting',path,label:path,value:1,type:'float'}))},
    {key:'identity',title:'身份',items:[]},
    {key:'coexistence',title:'功能分工',items:[
      {file:'plugin',path:'coexist_mode',type:'enum',value:'完整模式',options:['完整模式','自由组合']},
      ...['compose','group','memory','voice'].flatMap(key=>[
        {file:'plugin',path:'coexist_'+key,type:'bool',value:true,label:key},
        {file:'plugin',path:'coexist_policy_'+key,type:'str',value:'星芽优先'}
      ])
    ]}
  ]},
  '/api/memes/items':{items:images},'/api/memes/stats':{total:10,categories:[]},
  '/api/studio/items':{items:images},
  '/api/learning':{items:list(9,id=>({id,state:'current',payload:{topic:'主题',understanding:text,sources:[{quote:'原话'}]}}))},
  '/api/assembly-traces':{traces:list(9,i=>({at:100+i,kept:[],dropped:[]}))},
  '/api/mind/activity':{scope:'fixture',recording:true,actions:list(14,i=>({at:100+i,action:'reply',outcome:'sent'}))},
  '/api/wishes':{wishes:[{id:1176,text,at:stamp,state:'已实现'}]},
  '/api/commitments':{commitments:[]},
  '/api/profile/list':{ok:true,people:[{key:'qq:123456',facts:[{slot:'备注',value:'test'}]}]},
};
async function run(browser,width){
  const p=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  p.setDefaultTimeout(4000);
  const errors=[],saved=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),u=url.pathname;
    if(url.host!=='panel.test')return route.abort();
    if(req.method()==='POST'&&u==='/api/settings'){
      saved.push(req.postDataJSON());
      return route.fulfill({json:{ok:true,accepted:['forgetting::soft_floor'],changed:1}});
    }
    if(req.method()!=='GET')return route.abort();
    if(req.resourceType()==='document'||u.startsWith('/web/')){
      const name=u.startsWith('/web/')?u.slice(5):u==='/mind-actions'?'mind.html':u.slice(1)+'.html';
      const file=path.resolve(web,name);
      if(!file.startsWith(web+path.sep)||!fs.existsSync(file))return route.abort();
      return route.fulfill({path:file});
    }
    if(req.resourceType()==='image')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="120"/>'});
    if(u==='/api/memory/list'){
      const offset=Number(url.searchParams.get('offset'));
      const total=url.searchParams.get('kind')?1:45;
      const items=list(total,i=>({id:i+1200,text,source:'source',created_at:stamp})).slice(offset,offset+Number(url.searchParams.get('limit')));
      return route.fulfill({json:{items,has_more:offset+items.length<total}});
    }
    return route.fulfill({json:fixtures[u]||{}});
  });
  const visit=name=>p.goto('http://panel.test/'+name);
  const next=()=>p.locator('.nv-pages').first().getByText('下一页').click();
  const fits=async sel=>assert(await p.locator(sel).first().evaluate(el=>el.scrollWidth<=el.clientWidth+1),sel+' overflow at '+width);
  await visit('overview');
  await p.locator('#rows tr').nth(19).waitFor();
  await fits('.nocturne-table');
  if(width>760)assert((await p.locator('#rows td:nth-child(4)').first().boundingBox()).width>=140);
  await next();
  await p.getByText('#1220',{exact:true}).waitFor();
  await next();
  await p.getByText('#1244',{exact:true}).waitFor();
  assert.equal(await p.locator('#rows tr').count(),5);
  await p.selectOption('#kind','fact');
  await p.getByText('#1200',{exact:true}).waitFor();
  assert.equal(await p.locator('.nv-pages').count(),0);
  await visit('wishes');
  await p.locator('#wishes td').first().waitFor();
  await fits('.nocturne-table');
  await visit('profile');
  await p.locator('.add summary').click();
  assert((await p.locator('.slot input').first().boundingBox()).width>100);
  for(const name of ['memes','studio']){
    await visit(name);
    const button=p.locator('.nv-zoom').first();
    await button.waitFor();
    assert((await button.boundingBox()).width<310);
    await button.click();
    await p.locator('dialog[open]').waitFor();
    await p.keyboard.press('Escape');
    await p.locator('dialog[open]').waitFor({state:'detached'});
  }
  for(const [name,selector,first,last] of [['learning','.nv-lessons article',8,1],['trace','.req',8,1],['mind-actions','.mi-event',12,2]]){
    await visit(name);
    await p.locator(selector).first().waitFor();
    assert.equal(await p.locator(selector).count(),first);
    if(name==='learning'){
      await p.locator('article summary').first().click();
      await p.locator('article blockquote').first().waitFor();
    }
    if(name==='trace')assert.equal(await p.locator('.req[open]').count(),1);
    await next();
    assert.equal(await p.locator(selector).count(),last);
  }
  await visit('status');
  await p.locator('#breezeWrap strong').waitFor();
  assert.equal(await p.locator('#breezeWrap strong').textContent(),'今日未领取');
  assert.equal(await p.locator('#breezeLog').isVisible(),false);
  if(width<760)assert((await p.locator('#breezeWrap .card').boundingBox()).width>width*.8);
  if(width<760)assert(await p.locator('#breezeWrap dl').evaluate(dl=>
    Array.from(dl.children).every(item=>item.clientWidth>=dl.clientWidth-1)));
  await p.locator('#breezeWrap summary').click();
  await fits('#breezeLog');
  assert.equal(await p.locator('#breezeLog div').count(),0);
  assert((await p.locator('#breezeLog').boundingBox()).height<301);
  await visit('budget');
  await p.locator('#auxiliary tr').first().waitFor();
  for(const id of ['purposes','auxiliary','waiting']){
    assert(await p.locator('#'+id).evaluate(e=>{
      const table=e.closest('.nocturne-table');
      return table.scrollWidth<=table.clientWidth+1 && !!e.querySelector('td[data-label]');
    }),id+' at '+width);
  }
  await visit('understanding');
  const field=p.locator('#profile');
  await p.locator('#stat:not(:empty)').waitFor();
  const min=(await field.boundingBox()).height;
  assert(min<210);
  await field.fill(text.repeat(30));
  assert((await field.boundingBox()).height>min);
  await field.fill('短句');
  assert((await field.boundingBox()).height<=min+1);
  await visit('persona');
  await p.locator('#editCount:not(:empty)').waitFor();
  assert.equal(await p.locator('#editList').isVisible(),false);
  await p.locator('#selfEdits summary').click();
  assert.equal(await p.locator('#editList strong').textContent(),'<b>test</b>');
  await visit('lessons');
  await p.locator('#pending .row').first().waitFor();
  assert.equal(await p.locator('[role=tabpanel]:visible').count(),1);
  await next();
  await p.locator('#tabActive').click();
  await p.locator('#active .row').waitFor();
  await p.keyboard.press('ArrowRight');
  await p.locator('#interests .row').waitFor();
  await p.locator('#tabPending').click();
  assert.equal(await p.locator('#pending .row').count(),1);
  await visit('settings');
  await p.locator('#items details[open]').waitFor();
  assert.equal(await p.locator('#items .row').count(),presets.length);
  const input=p.locator('[data-key="forgetting::soft_floor"]');
  await input.fill('0.22');
  await p.locator('#items summary').first().click();
  await p.locator('#nav [data-key=identity]').click();
  await p.locator('#nav [data-key=forgetting]').click();
  assert.equal(await input.inputValue(),'0.22');
  await p.locator('#save').click();
  await p.locator('#msg').filter({hasText:'已保存'}).waitFor();
  assert.deepEqual(saved,[{values:[{file:'forgetting',path:'soft_floor',value:'0.22'}]}]);
  await p.locator('#nav [data-key=coexistence]').click();
  const mode=p.locator('[data-key="plugin::coexist_mode"]');
  assert.equal(await mode.locator('option').count(),2);
  assert.equal(await p.locator('.role-select').count(),0);
  await mode.selectOption('自由组合');
  await p.locator('#pick-voice').selectOption('自动让位');
  await p.locator('#pick-voice').selectOption('指定:peer');
  await p.getByRole('button',{name:'取消',exact:true}).click();
  assert.equal(await p.locator('#pick-voice').inputValue(),'自动让位');
  await p.locator('#pick-memory').selectOption('核验:peer');
  assert.match(await p.locator('.role-summary').innerText(),/私聊 · 星芽/);
  await p.locator('#pick-group').selectOption('停用');
  assert.match(await p.locator('.role-summary').innerText(),/群聊 · AstrBot/);
  await fits('#items');
  await p.locator('#save').click();
  await p.waitForFunction(()=>document.getElementById('save').disabled===false);
  const changes=Object.fromEntries(saved.at(-1).values.map(o=>[o.path,o.value]));
  assert.equal(changes.coexist_voice,true);
  assert.equal(changes.coexist_policy_voice,'自动让位');
  assert.equal(changes.coexist_policy_memory,'核验:peer');
  assert.equal(changes.coexist_group,false);
  assert.deepEqual(errors,[]);
  await p.close();
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH});
  try{await Promise.all([320,390,1649].map(width=>run(browser,width)));}
  finally{await browser.close();}
  console.log('PASS desktop and mobile panel interaction tests');
})().catch(e=>{console.error(e);process.exitCode=1;});

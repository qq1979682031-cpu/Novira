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
const fixtures={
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
  const errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),u=url.pathname;
    if(url.host!=='panel.test'||req.method()!=='GET')return route.abort();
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
  assert.deepEqual(errors,[]);
  await p.close();
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH});
  try{await Promise.all([390,1649].map(width=>run(browser,width)));}
  finally{await browser.close();}
  console.log('PASS desktop and mobile panel interaction tests');
})().catch(e=>{console.error(e);process.exitCode=1;});

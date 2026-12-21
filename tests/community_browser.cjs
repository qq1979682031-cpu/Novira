// Offline browser tests. Never put test data on the user's clipboard.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const web = path.resolve(__dirname, '../panel/web');
const group = '1087886032';

async function scenario(browser, {width,height,embedded=false,touch=false,theme,file='mind'}) {
  const page = await browser.newPage({viewport:{width,height},hasTouch:touch});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(4500);
  await page.addInitScript(() => {
    window.writes = [];
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text => {
      if(window.block) throw Error('Denied');
      window.writes.push(text);
    }}});
    document.execCommand = command => {
      if(command !== 'copy' || window.block !== 'native') return false;
      window.writes.push(window.getSelection().toString());
      return true;
    };
  });
  const headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
  await page.route('**/*', async r=>{
    const url = new URL(r.request().url());
    const html = body=>r.fulfill({contentType:'text/html',body});
    if(url.host==='host.test') return html('<iframe style="position:fixed;inset:0;width:100%;height:100%;border:0" sandbox="allow-scripts" src="http://panel.test/mind?__nebula_embed=fixture"></iframe>');
    if(url.host!=='panel.test') return r.abort();
    if(url.pathname.startsWith('/web/')){
      const asset=path.resolve(web,url.pathname.slice(5));
      if(!asset.startsWith(web+path.sep)||!fs.existsSync(asset))return r.abort();
      return r.fulfill({path:asset,headers});
    }
    if(url.pathname==='/mind'){
      let source=fs.readFileSync(path.join(web,file+'.html'),'utf8');
      if(embedded)source=source.replace('<head>','<head><script>window.__nebulaEmbedToken="fixture"</script><script src="/web/js/embedded-panel.js"></script>');
      return html(source);
    }
    if(url.pathname==='/api/appearance')return r.fulfill({json:{ok:true,theme,motion:false},headers});
    return r.fulfill({json:{ok:true,actions:[],turns:[],preferences:{}},headers});
  });
  try {
    await page.goto(embedded?'http://host.test/':'http://panel.test/mind');
    const frame=embedded?page.frames()[1]:page.mainFrame();
    const small=frame.locator('.nv-group-entry'),card=frame.locator('#nv-community');
    const result=()=>frame.evaluate(()=>window.writes);
    await small.waitFor();
    await frame.waitForFunction(t=>document.documentElement.dataset.appearance===t,theme);
    assert.equal(await card.isVisible(),false);
    assert.equal(await small.locator('strong').textContent(),group);
    const layout=await frame.evaluate(()=>{
      const nav=document.querySelector('.nv-primary');
      const box=document.querySelector('.nv-group-entry').getBoundingClientRect();
      const title=document.querySelector('.nocturne-brand').getBoundingClientRect();
      const more=document.querySelector('.nv-menu-toggle')?.getBoundingClientRect();
      return {extra:nav.scrollHeight-nav.clientHeight, left:box.left, right:box.right, top:box.top,
        bottom:box.bottom, brand:title.right, more:more?.left};
    });
    assert(layout.left>=0 && layout.right<=width && layout.top>=0 && layout.bottom<=height,JSON.stringify(layout));
    if(touch)assert(layout.brand<=layout.left && (!layout.more || layout.more>=layout.right),JSON.stringify(layout));
    if(!touch && height>=620)assert(layout.extra<=1,JSON.stringify(layout));
    if(!touch){
      await small.hover();
      await card.waitFor();
      assert.deepEqual(await result(),[]);
      await card.hover();
      if(process.env.NOVIRA_SCREEN) await page.screenshot({path:path.join(process.env.NOVIRA_SCREEN,theme+'.png'),clip:{x:0,y:height-405,width:480,height:405}});
      await card.click();
    }else await small.tap();
    await card.locator('.ng-tick').waitFor();
    assert.deepEqual(await result(),[group]);
    const footer=card.locator('.ng-foot');
    assert.equal(await footer.textContent(),'以上为可选增强资源，可根据需要下载。');
    assert.ok(await footer.evaluate(el=>el.scrollWidth<=el.clientWidth));
    const box=await card.boundingBox();
    assert(box.x>=0 && box.x+box.width<=width && box.y>=0 && box.y+box.height<=height,JSON.stringify(box));
    if(touch) {
      if(process.env.NOVIRA_SCREEN) {
        await page.waitForTimeout(270);
        await page.screenshot({path:path.join(process.env.NOVIRA_SCREEN,theme+'.png'),clip:{x:0,y:0,width,height:388}});
      }
      await card.waitFor({state:'hidden'});
      assert.equal(await small.locator('.ng-caption').textContent(),'官方群');
    }
    await page.keyboard.press('Escape');
    await card.waitFor({state:'hidden'});
    await frame.evaluate(()=>window.block='native');
    await small.focus();
    await page.keyboard.press('Enter');
    assert.deepEqual(await result(),[group,group]);
    await frame.evaluate(()=>window.block='all');
    await card.click();
    assert.equal(await card.locator('.ng-action').textContent(),'请手动复制');
    assert.equal(await frame.evaluate(()=>getSelection().toString()),group);
    await page.mouse.click(width-3,height-4);
    await card.waitFor({state:'hidden'});
    assert.deepEqual(errors,[]);
    console.log('PASS',theme,width,height,embedded?'embedded':'standalone',file);
  } finally {await page.close()}
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH});
  try {
    for (const data of [
      {width:1440,height:860,theme:'dust'},
      {width:920,height:720,theme:'nebula',embedded:true},
      {width:390,height:810,theme:'galaxy',touch:true,embedded:true},
      {width:320,height:650,theme:'constellation',touch:true},
      {width:1080,height:640,theme:'dust'},
    ]) await scenario(browser,data);
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

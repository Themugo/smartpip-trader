// Non-executing public-preview browser test. All tick and signal responses are explicit fixtures.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
require("node:fs").mkdirSync("artifacts/rc4-browser",{recursive:true});
(async()=>{
const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,args:['--no-sandbox']});
const page=await browser.newPage({viewport:{width:1440,height:900}});
const failures=[];
const subscribed=new Set();
let subscriptions=0;
page.on('pageerror',e=>failures.push(e.message));
await page.routeWebSocket('**/trading/v1/options/ws/public',ws=>{
  ws.onMessage(raw=>{const request=JSON.parse(raw);if(request.ticks){subscribed.add(request.ticks);subscriptions++;for(let i=0;i<40;i++)ws.send(JSON.stringify({req_id:request.req_id,tick:{quote:(request.ticks==='R_25'?200:100)+Math.sin(i/4)*1.5+i/25,symbol:request.ticks,epoch:Math.floor(Date.now()/1000)-40+i,pip_size:3},subscription:{id:'fixture-'+request.ticks}}));}});
});
await page.route('**/api/signals',route=>route.fulfill({json:{symbol:'R_100',expires_at_epoch:Math.floor(Date.now()/1000)+15,confidence_definition:'Fixture model score',execution_qualified:false,consensus:null}}));
await page.goto('http://127.0.0.1:4173/',{waitUntil:'domcontentloaded'});
await page.getByRole('heading',{name:'Volatility 100 Index'}).waitFor();
await page.getByRole('img',{name:/price chart/}).waitFor();
for(const width of [1920,1440,1024,768,390,360]){
 await page.setViewportSize({width,height:900});
 for(const theme of ['dark','light']){
  if(await page.locator('html').getAttribute('data-theme')!==theme)await page.getByRole('button',{name:'Switch to '+theme+' mode'}).click();
  for(const nav of ['Trade','Scanner','Automation','Portfolio','Research','Settings']){
   await page.getByRole('navigation',{name:'Trading workspaces'}).getByRole('button',{name:nav,exact:true}).click();
   await page.waitForTimeout(80);
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth+1);
   assert.equal(overflow,false,`Overflow at ${width} ${theme} ${nav}`);
   if([1440,390].includes(width)) await page.screenshot({path:`artifacts/rc4-browser/${width}-${theme}-${nav.toLowerCase()}.png`,fullPage:true});
  }
  await page.getByRole('navigation',{name:'Trading workspaces'}).getByRole('button',{name:'Trade',exact:true}).click();
  console.log('PASS',width,theme,'six public workspace states, no horizontal overflow');
 }
}
await page.setViewportSize({width:1440,height:900});
assert.equal(subscribed.size,10,'All configured instruments have distinct subscriptions');
const priorSubscriptions=subscriptions;
await page.getByRole('navigation',{name:'Trading workspaces'}).getByRole('button',{name:'Scanner',exact:true}).click();
const marketRow=page.getByRole('row').filter({hasText:'Volatility 25 Index'});
assert.match(await marketRow.innerText(),/200\.\d+|201\.\d+|202\.\d+/, 'Independent scanner price');
await page.getByRole('navigation',{name:'Trading workspaces'}).getByRole('button',{name:'Trade',exact:true}).click();
await page.getByRole('button',{name:'15s',exact:true}).click();
assert.ok(await page.getByRole('img',{name:/15s price chart/}).count());
await page.getByRole('button',{name:'1m',exact:true}).click();
assert.ok(await page.getByRole('img',{name:/1m price chart/}).count());
await page.getByRole('button',{name:/Volatility 25 Index/}).click();
await page.getByRole('heading',{name:'Volatility 25 Index'}).waitFor();
assert.equal(subscriptions,priorSubscriptions,'Switching markets must reuse public subscriptions');
assert.equal(failures.length,0,JSON.stringify(failures));
console.log('PASS observed timeframe switching, symbol change and no browser uncaught errors');
await browser.close();
})().catch(e=>{console.error(e);process.exit(1)});

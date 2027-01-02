// Explicitly non-executing authenticated browser fixture. Never targets real
// Supabase, Backend, or Broker. All remote HTTP/WebSocket traffic is intercepted.
const { chromium }=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const out='artifacts/rc4-browser/authenticated-fixture';
fs.mkdirSync(out,{recursive:true});
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,args:['--no-sandbox']});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const user={id:'10000000-0000-0000-0000-000000000001',aud:'authenticated',role:'authenticated',email:'fixture@example.invalid',app_metadata:{},user_metadata:{},created_at:new Date().toISOString()};
  const encode=value=>Buffer.from(JSON.stringify(value)).toString('base64url');
  const expires=Math.floor(Date.now()/1000)+3600;
  const token=encode({alg:'HS256',typ:'JWT'})+'.'+encode({sub:user.id,role:'authenticated',exp:expires,aud:'authenticated'})+'.fixture-signature';
  await page.addInitScript(({token,expires,user})=>{
    localStorage.setItem('sb-rc4-fixture-auth-token',JSON.stringify({access_token:token,refresh_token:'fixture-refresh',expires_at:expires,expires_in:3600,token_type:'bearer',user}));
    localStorage.setItem('onboarding_completed:'+user.id,'true');
  },{token,expires,user});
  let revision=2, selected='fixture-demo', connected=true, stopped=false;
  const errors=[], mutations=[];
  page.on('pageerror',err=>errors.push(err.message));
  const checked=()=>new Date().toISOString();
  const accounts=[{account_id:'fixture-demo',account_type:'demo',currency:'USD',balance:100,status:'active'},{account_id:'fixture-real',account_type:'real',currency:'EUR',balance:9,status:'active'}];
  const risk={max_stake:1,daily_loss_limit:5,max_open_contracts:2,max_trades_per_hour:4,cooldown_seconds:30};
  const context=()=>({mode:'account_preview',revision,accounts,selected_account_id:selected,verified_at:checked(),expires_at:new Date(Date.now()+300000).toISOString(),
    broker_session_available:true,broker_session_connected:connected,broker_session_state:connected?'connected':'disconnected',
    session_balance:connected?120:null,session_checked_at:connected?checked():null,session_expires_at:connected?new Date(Date.now()+45000).toISOString():null,
    reconciliation_state:connected?'checked':'unavailable',execution_allowed:false,automation_state:stopped?'EMERGENCY_STOPPED':'STOPPED',
    risk,emergency_stopped_at:stopped?checked():null,reason:'Non-executing fixture'});
  const ledger=()=>({account_id:selected,environment:selected==='fixture-demo'?'demo':'real',currency:selected==='fixture-demo'?'USD':'EUR',revision,
    scope:'recorded_orders_only',broker_history_certified:false,total_orders:selected==='fixture-demo'?1:0,settled_orders:0,recorded_realized_pnl:null,
    known_open_exposure:selected==='fixture-demo'?1:null,unresolved_submissions:0,orders:selected==='fixture-demo'?[{order_key:'fixture-order',market:'R_100',contract_type:'CALL',direction:'RISE',order_state:'open',requested_stake:1,quoted_stake:1,accepted_stake:1,potential_payout:2,actual_payout:null,profit:null,contract_id:'fixture-contract',requested_at:checked(),submitted_at:checked(),opened_at:checked(),settled_at:null}]:[]});
  await page.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url());
    if(url.hostname==='127.0.0.1')return route.continue();
    const headers={'access-control-allow-origin':'*','access-control-allow-headers':'*','access-control-allow-methods':'GET,POST,OPTIONS'};
    if(req.method()==='OPTIONS')return route.fulfill({status:204,headers});
    const reply=(json,status=200)=>route.fulfill({status,headers,json});
    if(url.hostname==='rc4-fixture.supabase.co'){
      if(url.pathname==='/rest/v1/profiles')return reply({onboarding_completed:true});
      if(url.pathname==='/auth/v1/user')return reply(user);
      return reply({message:'Fixture: service unavailable'},403);
    }
    if(url.hostname==='rc4-api.invalid'){
      if(url.pathname==='/api/signals')return reply({symbol:'R_100',expires_at_epoch:Math.floor(Date.now()/1000)+15,confidence_definition:'Fixture only',execution_qualified:false,consensus:null});
      if(url.pathname.startsWith('/api/account-context')){
        assert.equal(req.headers().authorization,'Bearer '+token,'authenticated API must use fixture user bearer');
        if(req.method()==='GET'&&url.pathname.endsWith('/orders')){
          assert.equal(url.searchParams.get('account_id'),selected);
          return reply(ledger());
        }
        if(req.method()==='GET')return reply(context());
        const body=req.postDataJSON();
        mutations.push(url.pathname);
        if(url.pathname.endsWith('/session/revoke')){
          assert.deepEqual(body,{account_id:selected,revision});connected=false;revision++;
        }else if(url.pathname.endsWith('/session')){
          assert.equal(body.account_id,selected);assert.equal(body.revision,revision);assert.equal(body.token,'fixture-reauthorization');connected=true;
        }else if(url.pathname.endsWith('/select')){
          selected=body.account_id;connected=false;revision++;stopped=false;
        }else if(url.pathname.endsWith('/emergency-stop')){
          assert.equal(body.account_id,selected);stopped=true;connected=false;revision++;
        }else throw new Error('Unexpected account mutation '+url.pathname);
        return reply(context());
      }
      // Legacy research APIs may be unavailable to a customer. Never forward.
      if(req.method()!=='GET')throw new Error('Unexpected execution or mutation '+url.pathname);
      return reply({detail:'Fixture: operator permission required'},403);
    }
    return route.abort();
  });
  await page.routeWebSocket('**/*',ws=>{
    ws.onMessage(raw=>{
      const r=JSON.parse(raw);
      if(r.ticks) for(let i=0;i<30;i++)ws.send(JSON.stringify({req_id:r.req_id,tick:{quote:100+i/10,symbol:r.ticks,epoch:Math.floor(Date.now()/1000)-30+i,pip_size:3},subscription:{id:'fixture-'+r.ticks}}));
    });
  });
  await page.goto('http://127.0.0.1:4174/',{waitUntil:'domcontentloaded'});
  const nav=page.getByRole('navigation',{name:'Trading workspaces'});
  await page.getByText('Connected · read only',{exact:true}).waitFor();
  await page.getByText('CALL',{exact:true}).waitFor();
  for(const width of [1920,1440,1024,768,390,360]){
    await page.setViewportSize({width,height:900});
    for(const theme of ['dark','light']){
      if(await page.locator('html').getAttribute('data-theme')!==theme)await page.getByRole('button',{name:'Switch to '+theme+' mode'}).click();
      for(const name of ['Trade','Scanner','Automation','Portfolio','Research','Settings']){
        await nav.getByRole('button',{name,exact:true}).click();
        await page.waitForTimeout(100);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false,`Authenticated overflow ${width} ${theme} ${name}`);
        if([1440,390].includes(width))await page.screenshot({path:`${out}/${width}-${theme}-${name.toLowerCase()}.png`,fullPage:true});
      }
    }
  }
  await page.setViewportSize({width:1440,height:900});
  await nav.getByRole('button',{name:'Settings',exact:true}).click();
  await page.getByRole('button',{name:'Revoke broker session'}).click();
  await page.getByRole('button',{name:'Connect selected demo session (read only)'}).waitFor();
  await page.getByLabel('Deriv personal access token').fill('fixture-reauthorization');
  await page.getByRole('button',{name:'Connect selected demo session (read only)'}).click();
  await page.getByText('Connected · read only',{exact:true}).waitFor();
  await page.getByRole('button',{name:/REAL fixture-real/}).click();
  await page.getByText('EUR 9.00',{exact:true}).first().waitFor();
  await nav.getByRole('button',{name:'Portfolio',exact:true}).click();
  await page.getByText('No recorded orders for this account').waitFor();
  assert.equal(await page.getByText('CALL',{exact:true}).count(),0);
  await nav.getByRole('button',{name:'Automation',exact:true}).click();
  await page.getByRole('button',{name:'Emergency stop',exact:true}).click();
  await page.getByText('EMERGENCY STOPPED',{exact:true}).first().waitFor();
  assert.equal(await page.getByRole('button',{name:/start automation/i}).count(),0);
  assert.deepEqual(mutations,['/api/account-context/session/revoke','/api/account-context/session','/api/account-context/select','/api/account-context/emergency-stop']);
  assert.deepEqual(errors,[]);
  console.log('PASS authenticated fixture: six workspaces, both themes, 1920/1440/1024/768/390/360, session revocation and renewal, account switch, isolated portfolio and emergency stop (no execution)');
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});

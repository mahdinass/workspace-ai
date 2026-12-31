// Opens one page in a real Edge without a profile, so scripts run. Reads only: it never clicks, types or downloads.
// In sign-in mode the owner gets a visible window and does everything in it.
const fs=require('fs'),path=require('path');
const ask=JSON.parse(fs.readFileSync(0,'utf8'));
const {chromium}=require(path.join(ask.modules,'playwright-core'));
const say=x=>new Promise(done=>process.stdout.write(JSON.stringify(x)+'\n',done));
(async()=>{
  const signin=ask.mode==='signin';
  const browser=await chromium.launch({channel:'msedge',headless:!signin,proxy:{server:ask.proxy,bypass:'<-loopback>'},
    args:['--force-webrtc-ip-handling-policy=disable_non_proxied_udp','--disable-quic']});
  const context=await browser.newContext({storageState:ask.state||undefined,acceptDownloads:false,serviceWorkers:'block',...(signin?{viewport:null}:{viewport:{width:1280,height:1600}})});
  const page=await context.newPage();
  if(signin){
    let last=null,open=true;
    browser.on('disconnected',()=>{open=false});context.on('close',()=>{open=false});
    await page.goto(ask.url,{waitUntil:'domcontentloaded',timeout:45000}).catch(()=>{});
    // Closing the window ends the sign-in, so what the site stored is read while it is open.
    while(open&&context.pages().length){
      try{last=await context.storageState()}catch{break}
      await new Promise(r=>setTimeout(r,700));
    }
    await say({state:last});
    await browser.close().catch(()=>{});
    process.exit(0);
  }
  context.on('page',other=>{if(other!==page)other.close().catch(()=>{})});
  page.on('dialog',d=>d.dismiss().catch(()=>{}));
  let status=0;
  try{status=(await page.goto(ask.url,{waitUntil:'domcontentloaded',timeout:30000}))?.status()||0}
  catch(error){await say({problem:/ERR_ABORTED|Download/.test(error.message)?'This address is a file, not a page':'The page did not open'});process.exit(0)}
  await page.waitForLoadState('networkidle',{timeout:7000}).catch(()=>{});
  for(let i=0;i<4;i++){await page.mouse.wheel(0,2500);await page.waitForTimeout(250)}
  await page.waitForLoadState('networkidle',{timeout:3000}).catch(()=>{});
  const found=await page.evaluate(()=>{
    const main=document.querySelector('main,[role=main],article');
    const all=document.body?.innerText||'',part=main?.innerText||'';
    return {title:document.title,text:part.length>400?part:all,login:!!document.querySelector('input[type=password]'),
      links:[...document.querySelectorAll('a[href]')].map(a=>[a.innerText.trim().replace(/\s+/g,' ').slice(0,90),a.href]).filter(([t,h])=>t&&/^https?:/.test(h)).slice(0,300)};
  });
  await say({...found,text:found.text.slice(0,400000),url:page.url(),status,state:ask.state?await context.storageState():null});
  await browser.close();process.exit(0);
})().catch(async error=>{await say({problem:'The browser could not start or stopped'});process.exit(0)});

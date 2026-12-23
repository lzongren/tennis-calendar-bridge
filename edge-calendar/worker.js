importScripts('collector.js', 'grid.js', 'agenda.js');

chrome.storage.local.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'});
chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
function gridSource(site) {
  return typeof site==='string' && /^[a-z0-9][a-z0-9-]{0,62}$/.test(site)
    ? 'https://'+site+'.my.accusportview.com/' : '';
}
let active;
let gridReader;
let logWrite=Promise.resolve();

// Keep diagnostics separate from the calendar payload. The private endpoint
// validates the same small vocabulary and bounds; never forward DOM text.
const stages = new Set(('start check retry opening window sport schedule day parsed upload accepted '+
  'loading timeout layout weekday navigation empty failed network rejected paused stopped').split(' '));
function logGrid(config,attempt,stage,day=0,count=0) {
  if (!config.app || !stages.has(stage) || !Number.isInteger(day) || day<0 || day>21 ||
      !Number.isInteger(count) || count<0 || count>999) return;
  const event={stage,day,count,attempt};
  const time=Date.now();
  logWrite=logWrite.then(async()=>{
    if (!await connected(config)) return;
    const {gridLog=[]}=await chrome.storage.local.get('gridLog');
    await chrome.storage.local.set({gridLog:[...gridLog.slice(-119),{time,...event}]});
    if (config.preview) return;
    // A missing diagnostics endpoint must never block a schedule upload.
    fetch(config.app+'api/discovery/member-calendar/progress',{
      method:'POST',credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',
      headers:{Authorization:'Bearer '+config.key,'Content-Type':'application/json'},
      body:JSON.stringify(event),signal:AbortSignal.timeout(5000)
    }).catch(()=>{});
  }).catch(()=>{});
}

// Fixed milestones only. No page content or exception strings leave the browser.
async function progress(config, stage) {
  if (!config.preview || !config.app.startsWith('http://127.0.0.1:')) return;
  await fetch(config.app+'api/discovery/member-calendar/progress',{
    method:'POST',credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',
    headers:{Authorization:'Bearer '+config.key},body:stage,signal:AbortSignal.timeout(2000)
  }).catch(()=>{});
}

async function connected(config) {
  const current = (await chrome.storage.local.get('config')).config;
  return current && current.key===config.key && current.app===config.app &&
    current.source===config.source && current.grid===config.grid &&
    current.shared===config.shared && current.branches===config.branches;
}

async function waitForSchedule(tabId, url) {
  // CourtReserve can load the club portal for tens of seconds before returning
  // to the requested list. A slow portal is not proof of a signed-out account.
  const list = /^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/(\d+)(?:\/[A-Za-z0-9]+)?$/.exec(url);
  const deadline = Date.now() + (list ? 90000 : 30000);
  while (true) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status==='complete' && tab.url===url) return null;
    const current = tab.url && new URL(tab.url);
    const portal = list && current?.origin==='https://app.courtreserve.com' &&
      current.pathname.replace(/\/$/,'')==='/Online/Portal/Index/'+list[1];
    if (list && current?.origin==='https://app.courtreserve.com' &&
        (/^\/Online\/Account\/LogIn(?:\/|$)/i.test(current.pathname) ||
         /attention required|just a moment|access denied/i.test(tab.title))) {
      return {paused:true};
    }
    if (Date.now()>=deadline) {
      if (tab.url!==url && !portal) return {paused:true};
      return {error:'Schedule is still loading. Will retry on the next check.'};
    }
    await new Promise(resolve => setTimeout(resolve,500));
  }
}

// Missing or inaccessible Agenda must not discard a successful list read.
async function attachAgenda(config,data) {
  const org=/^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/(\d+)(?:\/[A-Za-z0-9]+)?$/.exec(data.url)?.[1];
  if (!org || !await connected(config)) return;
  const url='https://app.courtreserve.com/Online/Calendar/Events/'+org;
  const tab=await chrome.tabs.create({active:false,url});
  try {
    if (await waitForSchedule(tab.id,url) || !await connected(config)) return;
    const [frame]=await chrome.scripting.executeScript({
      target:{tabId:tab.id},func:collectAgenda,args:[url,data.cards,data.captured_at]
    });
    for (const {index,date,href} of frame?.result||[]) {
      const links=data.cards[index].session_links??={};
      links[date]=href;
    }
  } finally {
    const current=await chrome.tabs.get(tab.id).catch(()=>null);
    if (current && !current.active) await chrome.tabs.remove(tab.id).catch(()=>{});
  }
}

async function collect(config, url, reader, attempt=1) {
  let tab;
  let popup;
  const grid=reader===collectGrid;
  const log=(...args)=>{if(grid)logGrid(config,attempt,...args)};
  let failure = 'No complete schedule. Check sign-in and class list.';
  let stage='failed';
  try {
    log('opening');
    tab = await chrome.tabs.create({active:false,url});
    const blocked = await waitForSchedule(tab.id, url);
    if (blocked) {
      log(blocked.paused?'paused':'loading');
      return blocked;
    }
    if (!await connected(config)) return {error:failure};
    if (grid) gridReader={id:tab.id,log,url};
    // A three-week read may outlive the worker's idle window.
    const heartbeat = setInterval(()=>chrome.runtime.getPlatformInfo(),20000);
    let frame;
    try {
      const read = allowWindow=>chrome.scripting.executeScript({
        target:{tabId:tab.id},func:reader,args:[url,grid?allowWindow:url===config.shared?config.branches.split(','):[]]
      });
      await progress(config, reader===collectGrid?'grid.start':'list.start');
      [frame] = await read(reader===collectGrid);
      if (!grid && frame?.result?.url===url && frame.result.cards?.length) {
        await attachAgenda(config,frame.result).catch(()=>{});
      }
      if (reader===collectGrid && frame?.result?.needsWindow && await connected(config)) {
        const current=await chrome.tabs.get(tab.id);
        if (current.url!==gridSource(config.grid) || current.active) return {error:failure};
        // Some grids do not paint until their tab is selected. Move only our tab.
        await progress(config,'grid.activate');
        log('window');
        popup=await chrome.windows.create({tabId:tab.id,type:'popup',focused:true,width:1280,height:860});
        [frame] = await read(false);
      }
    } finally {
      clearInterval(heartbeat);
    }
    const data = frame?.result;
    if (data?.paused || data?.error) {
      log(data.paused?'paused':data.stage||'failed',data.day);
      await progress(config,data.paused?'paused':data.error.startsWith('Date grid')?'grid.timeout':
        data.error.startsWith('Unexpected class')?'grid.layout':'unavailable');
      return data;
    }
    await progress(config,data?.cards?.length?'parsed':'empty');
    if (!data?.cards?.length || data.url!==url || !await connected(config)) {
      log('empty');
      return {error:failure};
    }
    log('parsed',0,data.cards.length);
    failure = 'Private calendar unreachable.';
    stage='network';
    log('upload');
    const {seriesOnly, ...calendar} = data;
    const response = await fetch(config.app+'api/discovery/member-calendar',{
      method:'POST',credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',
      headers:{Authorization:'Bearer '+config.key,'Content-Type':'application/json'},
      body:JSON.stringify(calendar),signal:AbortSignal.timeout(15000)
    });
    if (!response.ok) {
      log('rejected',0,response.status);
      return {error:'Import declined ('+response.status+').',retry:response.status>=500};
    }
    const {accepted}=await response.json();
    if (!Number.isInteger(accepted) || accepted<1) throw new Error();
    log('accepted',0,accepted);
    return {accepted,seriesOnly};
  } catch {
    log(stage);
    await progress(config,'failed');
    return {error:failure};
  } finally {
    if(grid)gridReader=null;
    if (tab?.id) {
      const current = await chrome.tabs.get(tab.id).catch(()=>null);
      if (current && (!current.active || (popup && current.windowId===popup.id && current.url===url))) {
        await chrome.tabs.remove(tab.id).catch(()=>{});
      }
    }
  }
}

async function run(manual, followup) {
  const {config,paused={},reports={}} = await chrome.storage.local.get(['config','paused','reports']);
  if (!config) return;
  const sources = [];
  if (!followup) {
    if (config.source!==config.shared) sources.push(['CourtReserve',config.source,collectCalendar]);
    if (config.branches && /^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/\d{1,10}$/.test(config.shared)) {
      sources.push(['Shared CourtReserve',config.shared,collectCalendar]);
    } else delete reports['Shared CourtReserve'];
  }
  const gridUrl=gridSource(config.grid);
  if (gridUrl) sources.push(['AccuSportView',gridUrl,collectGrid]);
  else delete reports.AccuSportView;
  const report = () => chrome.storage.local.set({paused,reports,status:Object.entries(reports)
    .map(([name,text])=>name+': '+text).join('\n')});
  for (const [name,url,reader] of sources) {
    if (!await connected(config)) return;
    const grid=reader===collectGrid;
    const {attempt=1,remaining=1}=followup||{};
    if (grid) {
      await chrome.alarms.clear('grid-followup');
      await chrome.storage.local.remove('gridNext');
      if (!paused[name] || manual) logGrid(config,attempt,attempt>1?'retry':followup?'check':'start');
    }
    reports[name] = 'Checking…';
    await report();
    const result = paused[name] && !manual ? {paused:true} : await collect(config,url,reader,attempt);
    if (!await connected(config)) return;
    paused[name] = Boolean(result.paused);
    let msg = result.paused ? 'Paused. Sign in and select Sync now.' :
      result.error || 'Synced '+result.accepted+' class times';
    if (result.seriesOnly) msg+=' · '+result.seriesOnly+' series without individual dates skipped';
    if (grid && !result.paused) {
      const retry=result.error && result.retry!==false && attempt<3;
      if (retry || (result.accepted && remaining>1)) {
        const delay=retry && attempt===2?3:1;
        const gridNext=retry?{attempt:attempt+1,remaining}:{attempt:1,remaining:remaining-1};
        await chrome.storage.local.set({gridNext});
        await chrome.alarms.create('grid-followup',{delayInMinutes:delay});
        if (retry) msg+=' Retry in '+delay+' min.';
      } else if (result.error) logGrid(config,attempt,'stopped');
    }
    reports[name] = msg+' · '+new Date().toLocaleString();
    await report();
  }
}
async function sync(manual=false, followup=null) {
  if (active) return;
  active = run(manual,followup);
  try { await active; } finally { active=null; }
}
async function schedule(manual=false, delayInMinutes=manual?3:30) {
  if (!(await chrome.storage.local.get('config')).config) return;
  await chrome.alarms.create('courses',{delayInMinutes,periodInMinutes:30});
  await sync(manual);
}
// Unpacked updates don't always provide a previousVersion event. On the first
// worker start, repair a possible 0.2.3 portal pause once, never on later logins.
async function recoverPortalPause() {
  const {config,paused={},portalChecked} = await chrome.storage.local.get(['config','paused','portalChecked']);
  if (portalChecked) return false;
  if (!config?.source || config.preview || !paused.CourtReserve) {
    await chrome.storage.local.set({portalChecked:true});
    return false;
  }
  await chrome.storage.local.set({portalChecked:true,paused:{...paused,CourtReserve:false}});
  await schedule(false,3);
  return true;
}
// A local verification marker may request a refresh, never enable a new source.
async function verifyUpgrade(recovered) {
  if (recovered || chrome.runtime.getManifest().optional_host_permissions?.length) return recovered;
  const {config,paused={},checkBuild}=await chrome.storage.local.get(['config','paused','checkBuild']);
  const version=chrome.runtime.getManifest().version;
  if (!config || config.preview || checkBuild===version) return false;
  const plan=await fetch(chrome.runtime.getURL('verify.json'),{cache:'no-store'}).then(r=>r.json()).catch(()=>null);
  if (plan?.version!==version) return false;
  if (plan.all===true) {
    await chrome.storage.local.set({checkBuild:version});
    await schedule();
    return true;
  }
  if (!gridSource(config.grid) || paused.AccuSportView) return false;
  await chrome.storage.local.set({checkBuild:version});
  await chrome.alarms.create('courses',{delayInMinutes:30,periodInMinutes:30});
  await sync(false,{attempt:1,remaining:3});
  return true;
}
const recovery = recoverPortalPause().then(verifyUpgrade);
chrome.runtime.onStartup.addListener(async ()=>{if (!await recovery) await schedule()});
chrome.alarms.onAlarm.addListener(async alarm=>{
  await recovery;
  if (alarm.name==='courses') sync();
  if (alarm.name==='cutover') cutover();
  if (alarm.name==='grid-followup') {
    if (active) return;
    const {gridNext}=await chrome.storage.local.get('gridNext');
    if (gridNext) await sync(false,gridNext);
  }
});

// Optional, short-lived test-to-production transition for unpacked installs.
// Only the operator's local file can confirm readiness. Never accept a URL from a server.
async function cutover() {
  if (active) return;
  const {config} = await chrome.storage.local.get('config');
  if (!config?.preview || Date.now()>config.preview.until) {
    await chrome.alarms.clear('cutover');
    return;
  }
  const signal=await fetch(chrome.runtime.getURL('ready.json'),{cache:'no-store'}).then(r=>r.json()).catch(()=>null);
  if (signal?.ready!==true || active || !await connected(config)) return;
  const {source,grid,shared,branches,preview:{app,key}}=config;
  await chrome.storage.local.set({config:{source,grid,shared,branches,app,key},status:'Checking…'});
  await chrome.alarms.clear('cutover');
  await schedule();
}
chrome.runtime.onMessage.addListener((message,sender)=>{
  if (gridReader && sender.tab?.id===gridReader.id && sender.frameId===0 && sender.url===gridReader.url &&
      ['sport','schedule','day'].includes(message?.gridStage)) {
    gridReader.log(message.gridStage,message.day,message.count);
  }
  if (message==='sync' && sender.url===chrome.runtime.getURL('settings.html')) schedule(true);
});

// An unpacked, operator-provisioned build can enroll without pasting a key into a form.
chrome.runtime.onInstalled.addListener(async () => {
  if (await recovery) return;
  const path=chrome.runtime.getManifest().optional_host_permissions;
  if (path?.length || (await chrome.storage.local.get('config')).config) return;
  try {
    const setup = await fetch(chrome.runtime.getURL('setup.json'));
    const {source,app,key,grid,shared,branches,preview} = await setup.json();
    if (!/^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/\d{1,10}(\/[a-zA-Z0-9]+)?$/.test(source) ||
        !/^(http:\/\/127\.0\.0\.1:\d+|https:\/\/[a-z0-9.-]+\.ts\.net)\/[a-z0-9/-]*\/$/i.test(app) ||
        typeof key!=='string' || key.length<32) return;
    const hosts=chrome.runtime.getManifest().host_permissions;
    if (!hosts.includes(new URL(app).origin+'/*') && !app.startsWith('http://127.0.0.1:')) return;
    if (grid && (!gridSource(grid) || !hosts.includes(gridSource(grid)+'*'))) return;
    if (shared && (!/^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/\d{1,10}$/.test(shared) ||
        typeof branches!=='string' || !/^[a-z][a-z -]{0,49}(,[a-z][a-z -]{0,49}){0,11}$/i.test(branches))) return;
    const config={source,app,key,grid,shared,branches};
    if (app.startsWith('http://127.0.0.1:') && preview &&
        /^https:\/\/[a-z0-9.-]+\.ts\.net\/[a-z0-9/-]*\/$/i.test(preview.app) &&
        chrome.runtime.getManifest().host_permissions.includes(new URL(preview.app).origin+'/*') &&
        typeof preview.key==='string' && preview.key.length>=32 && preview.key!==key) {
      config.preview={app:preview.app,key:preview.key,until:Date.now()+3600000};
    }
    await chrome.storage.local.set({config,paused:{},status:'Checking…'});
    if (config.preview) await chrome.alarms.create('cutover',{periodInMinutes:1});
    await schedule(true);
  } catch { /* No enrollment file on ordinary reloads. */ }
});

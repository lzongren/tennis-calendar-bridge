// AccuSportView: only the day selector is clicked. Never enter the checkout flow.
async function collectGrid(url, allowWindow=false) {
  if (url !== location.href || !/^https:\/\/[a-z0-9-]+\.my\.accusportview\.com\/$/.test(url)) return null;
  const blocked = () => location.href!==url ||
    /attention required|just a moment|access denied/i.test(document.title) ||
    document.querySelector('input[type=password],iframe[src*="challenge"]') ||
    /verify you are human|access denied|403 forbidden/i.test(document.body.innerText);
  if (blocked()) return {paused:true};
  // The app can draw a header in an inactive tab without updating the cells.
  // Give the grid its own selected tab before changing any dates.
  if (allowWindow && document.hidden) return {needsWindow:true};
  const report = (stage, day, count=0) => {
    if (typeof chrome!=='undefined' && chrome.runtime?.id) {
      chrome.runtime.sendMessage({gridStage:stage,day,count}).catch(()=>{});
    }
  };
  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  const now = new Date();
  const local = new Intl.DateTimeFormat('en-CA',{
    year:'numeric',month:'2-digit',day:'2-digit',timeZone:'America/Los_Angeles'
  }).formatToParts(now);
  const part = key => local.find(x=>x.type===key).value;
  const day = new Date(Date.UTC(+part('year'),+part('month')-1,+part('day')));
  const days = 21 - ((day.getUTCDay()+6)%7);
  const dateLabel = () => day.toLocaleDateString('en-US',{
    timeZone:'UTC',weekday:'short',year:'numeric',month:'long',day:'numeric'
  });
  const stamp = () => day.toISOString().slice(0,10);
  const minutes = s => {
    const m = /^(0?[1-9]|1[0-2]):([0-5]\d) (AM|PM)$/.exec(s);
    return m ? (+m[1]%12+(m[3]==='PM'?12:0))*60 + +m[2] : NaN;
  };
  const clock = n => new Date(n*60000).toISOString().slice(11,16);
  const cards = [];
  let previous;
  const label = b => b.innerText.replace(/\s+/g,' ').trim();
  const selections = new WeakMap();
  for (let i=0;i<days;i++,day.setUTCDate(day.getUTCDate()+1)) {
    const limit = Math.min(Date.now()+(i===0?40000:25000),now.getTime()+220000);
    let stable, grid, consecutive=0, reason;
    while (Date.now()<limit) {
      if (blocked()) return {paused:true};
      const buttons = [...document.querySelectorAll('button')].filter(b=>b.getClientRects().length);
      const button = buttons.find(b=>label(b)===dateLabel());
      // A new tab starts at the sport chooser, even when another tab shows the grid.
      if (!i && !button) {
        const sport = buttons.find(b=>label(b)==='Tennis');
        const schedule = buttons.find(b=>label(b)==='Schedule Court rental, private lessons and groups');
        const choice = sport && buttons.some(b=>label(b)==='Pickleball') ? sport :
          schedule && buttons.some(b=>label(b).startsWith('Group catalog')) ? schedule : null;
        if (choice && Date.now()-(selections.get(choice)||0)>3000) {
          selections.set(choice, Date.now());
          report(choice===sport?'sport':'schedule',0);
          choice.click();
        }
        await sleep(400);
        continue;
      }
      const spans = [...document.querySelectorAll('span')].filter(el=>!el.children.length && el.getClientRects().length);
      // Calibrate against adjacent labelled half-hour court cells, never a fixed pixel size.
      let unit;
      for (const span of spans) {
        const start = minutes(span.innerText.trim());
        if (!Number.isFinite(start)) continue;
        const cell = span.parentElement.parentElement;
        const next = cell.nextElementSibling;
        if (!next || minutes(next.innerText.split('\n')[0].trim())!==start+30) continue;
        const a = cell.getBoundingClientRect(), b = next.getBoundingClientRect();
        if (a.height>0 && Math.abs(b.y-a.y-a.height)<1 && Math.abs(a.height-b.height)<1) {
          unit=a.height;
          break;
        }
      }
      const titles = spans.filter(el=>/^Tennis Adult /i.test(el.innerText.trim()));
      const rows=[];
      reason=null;
      if (unit && button) for (const el of titles) {
        const title=el.innerText.trim().replace(/\s+/g,' ');
        if (/\b(junior|youth|private|pickleball|cancell?ed|kids|tournament|league)\b/i.test(title)) continue;
        const card=el.parentElement.parentElement;
        const [time,slots]=card.innerText.split('\n').map(x=>x.trim());
        const start=minutes(time);
        const duration=card.parentElement.getBoundingClientRect().height*30/unit;
        const rounded=Math.round(duration/15)*15;
        const names=title.match(/\((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\)/gi);
        if (names?.length===1 && names[0].slice(1,4).toLowerCase()!==dateLabel().slice(0,3).toLowerCase()) {
          reason='weekday';
          break;
        }
        if (!Number.isFinite(start) || !/^\d{1,3}\/\d{1,3}$/.test(slots) ||
            Math.abs(duration-rounded)>1 || rounded<15 || rounded>240 || start+rounded>=1440) {
          reason='layout';
          break;
        }
        rows.push({title,category:'Tennis Adult',date:stamp()+' '+clock(start)+'-'+clock(start+rounded),slots});
      }
      // A stale weekday or incomplete card often resolves on the next paint.
      // Do not include the requested date in the change detector.
      const signature = rows.map(r=>r.title+'|'+r.date.slice(11)+'|'+r.slots).join(';');
      const changed = !previous || !previous.title?.isConnected || previous.signature!==signature;
      const ready = !reason && unit && button && changed &&
        !document.querySelector('[aria-busy=true],[role=progressbar]');
      consecutive = ready ? (stable===signature ? consecutive+1 : 1) : 0;
      stable=signature;
      // An empty intermediate paint is common after the date header changes.
      if (consecutive >= (rows.length ? 3 : 13)) {
        grid={button,rows};
        previous={title:titles[0],signature};
        break;
      }
      await sleep(400);
    }
    if (!grid) {
      return {error:'Date grid not ready: '+stamp(),stage:reason||'timeout',day:i+1};
    }
    cards.push(...grid.rows);
    report('day',i+1,grid.rows.length);
    if (i+1===days) break;
    const parent=grid.button.parentElement;
    const next=parent.nextElementSibling;
    if (location.href!==url || grid.button.innerText.trim()!==dateLabel() ||
        parent.previousElementSibling?.tagName!=='BUTTON' || next?.tagName!=='BUTTON' ||
        next.type!=='button' || next.innerText.trim() || !next.querySelector('svg') ||
        next.disabled || parent.parentElement.children.length!==3) {
      return {error:'Date navigation unavailable',stage:'navigation',day:i+1};
    }
    next.click();
    await sleep(1200);
  }
  return {url,captured_at:now.toISOString(),cards};
}

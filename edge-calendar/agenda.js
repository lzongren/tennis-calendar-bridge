// Runs in an isolated world in our own CourtReserve tab. Only read links;
// the text of a Details anchor can itself be "Join waitlist".
async function collectAgenda(url, cards, capturedAt) {
  const org = /^https:\/\/app\.courtreserve\.com\/Online\/Calendar\/Events\/(\d+)$/.exec(url)?.[1];
  const safe = () => org && location.href===url && !document.querySelector('input[type=password]') &&
    !/attention required|just a moment|access denied/i.test(document.title);
  if (!safe()) return [];
  const pause = ms => new Promise(resolve=>setTimeout(resolve,ms));
  const today = new Date(new Date(capturedAt).toLocaleDateString('en-US',{
    timeZone:'America/Los_Angeles',year:'numeric',month:'short',day:'numeric'
  })+' 12:00 UTC');
  const day = 86400000, last = +today + (20-(today.getUTCDay()+6)%7)*day;
  const dateOf = (month,num,year) => {
    year ||= today.getUTCFullYear() + (today.getUTCMonth()===11 && /^jan$/i.test(month) ? 1 : 0);
    return Date.parse(month+' '+num+', '+year+' 12:00 UTC');
  };
  function key(title, date, time) {
    const clocks = [...time.matchAll(/\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])m?\b/ig)];
    if (clocks.length!==2 || !(+today<=date && date<=last)) return;
    const minutes = clocks.map(([,h,m,p])=>(h%12 + (p.toLowerCase()==='p'?12:0))*60 + Number(m||0));
    return JSON.stringify([title.trim().replace(/\s+/g,' ').toLowerCase(),date,...minutes]);
  }
  // The shared organization's Agenda omits branch names. A collision on
  // either side of this join must never select a different venue or date.
  const wanted = new Map(), found = new Map(), owners = new Map();
  cards.forEach((card,index)=>{
    function want(date,time) {
      const id = key(card.title,date,time);
      if (id) wanted.set(id,wanted.has(id) ? null : {index,date:new Date(date).toISOString().slice(0,10)});
    }
    if (card.dates?.length) {
      for (const line of card.dates) {
        const [,num,month,time] = line.split('\n');
        if (time) want(dateOf(month,num),time);
      }
    } else {
      const m = /^\w{3}, (\w{3}) (\d{1,2})(?:st|nd|rd|th)?(?:,? (20\d\d))?, (.+)$/.exec(card.date);
      if (m) want(dateOf(m[1],m[2],m[3]),m[4]);
    }
  });
  if (!wanted.size) return [];
  const agenda = ()=>[...document.querySelectorAll('input[type=radio]')]
    .find(el=>el.parentElement?.innerText.trim()==='Agenda');
  const control = name=>document.querySelector('[data-testid="calendar-'+name+'-btn"]');
  const deadline = Date.now()+15000;
  while (safe() && !agenda() && Date.now()<deadline) await pause(300);
  if (!safe() || !agenda()) return [];
  if (!agenda().checked) agenda().click();
  await pause(500);
  if (!safe() || !agenda()?.checked) return [];
  if (!control('today')?.disabled) control('today')?.click();
  const prefix = '/Online/Events/Details/'+org+'/';
  function readWeek(start) {
    const matches = [];
    for (const anchor of document.querySelectorAll('a[href]')) {
      if (anchor.origin!==location.origin || !anchor.pathname.startsWith(prefix) ||
          !/^[A-Za-z0-9]{1,100}$/.test(anchor.pathname.slice(prefix.length)) ||
          (anchor.search && !/^\?resId=\d+$/.test(anchor.search)) || anchor.hash ||
          anchor.username || anchor.password || !anchor.getClientRects().length) continue;
      const info = anchor.parentElement;
      const dateText = info?.parentElement?.parentElement?.previousElementSibling?.innerText;
      const m = /^\s*(\d{1,2})\s+[a-z]{3}\s+([a-z]{3})\s+(20\d\d)\s*$/i.exec(dateText||'');
      if (!m) continue;
      const date = dateOf(m[2],m[1],m[3]);
      if (date<start || date>=start+7*day) continue;
      const title = info.innerText.trim().split('\n')[0];
      const id = key(title,date,info.previousElementSibling?.innerText||'');
      if (id) matches.push([id,anchor.href]);
    }
    return matches;
  }
  for (let start=+today;start<=last;start+=7*day) {
    const until = Date.now()+9000;
    let previous;
    while (safe() && agenda()?.checked && Date.now()<until) {
      await pause(500);
      const rows = readWeek(start);
      const signature = JSON.stringify(rows);
      if (rows.length && signature===previous) {
        for (const [id,href] of rows) {
          if (!found.has(id)) found.set(id,new Set());
          found.get(id).add(href);
          owners.set(href,owners.has(href) && owners.get(href)!==id ? null : id);
        }
        break;
      }
      previous=signature;
    }
    const next = control('next');
    if (start+7*day>last || !safe() || !agenda()?.checked || !next || next.disabled) break;
    next.click();
  }
  const links=[];
  for (const [id,urls] of found) {
    const card=wanted.get(id), [href]=urls;
    if (card && urls.size===1 && owners.get(href)===id) links.push({...card,href});
  }
  return links;
}

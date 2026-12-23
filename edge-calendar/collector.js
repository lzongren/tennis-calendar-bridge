// Injected into one new background tab. No access to extension settings or account storage.
async function collectCalendar(url, branches=[]) {
  const org = /^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/(\d+)(?:\/[A-Za-z0-9]+)?$/.exec(url)?.[1];
  if (!org || location.href !== url) return null;
  if (/attention required|just a moment|access denied/i.test(document.title) ||
      document.querySelector('input[type="password"]')) return {paused:true};
  const field = (root, id) => root.querySelector('[data-testid="'+id+'"]');
  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  const until = Date.now()+110000;
  async function wait(test) {
    const deadline = Math.min(until,Date.now()+(branches.length?45000:15000));
    while (Date.now()<deadline) {
      const result = test();
      if (result) return result;
      await sleep(250);
    }
    throw new Error('Course view unavailable');
  }
  async function list() {
    await wait(()=>location.href===url && document.querySelector('[data-testid^="events-list-card-name-"]'));
    const search = field(document,'events-list-search-input');
    if (search?.value) {
      // A saved club list can initially filter to just one program name.
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(search,'');
      search.dispatchEvent(new Event('input',{bubbles:true}));
      await sleep(1500);
      await wait(()=>!field(document,'events-list-search-input')?.value &&
        document.querySelector('[data-testid^="events-list-card-name-"]'));
    }
  }
  await list();
  const categories = new Map();
  for (const branch of branches) {
    for (const kind of ['TENNIS CLINIC','POINT PLAY']) categories.set(branch.toUpperCase()+' ADULT '+kind,branch);
  }
  if (branches.length) {
    // Large shared catalogs paint in batches. Never publish an early partial list.
    let previous=0, stable=0;
    await wait(()=>{
      const count=document.querySelectorAll('[data-testid^="events-list-card-name-"]').length;
      stable=count && count===previous ? stable+1 : 0;
      previous=count;
      return stable>=4 && !field(document,'events-list-skeleton') && location.href===url;
    });
  }
  const now = new Date();
  const local = new Intl.DateTimeFormat('en-US',{
    timeZone:'America/Los_Angeles',year:'numeric',month:'short',day:'numeric'
  }).format(now);
  const today = new Date(local+' 12:00 UTC');
  const last = today.getTime()+(20-(today.getUTCDay()+6)%7)*86400000;
  const occurrences = new Map(), seenBranches = new Set(), seriesOnly = new Set();
  for (const name of document.querySelectorAll('[data-testid^="events-list-card-name-"]')) {
    const id = name.dataset.testid.split('-').pop();
    if (!/^\d+$/.test(id) || !name.getClientRects().length) continue;
    // A recurring class reuses its test ID on different dates, with distinct seats.
    const item = name.closest('[data-testid="events-list-card-'+id+'"]');
    if (!item) continue;
    const read = part => field(item,'events-list-'+part+'-'+id)?.innerText.trim() || '';
    const category = read('card-category-tag').replace(/\s+/g,' '), title = name.innerText.trim().replace(/\s+/g,' ');
    const branch=categories.get(category.toUpperCase());
    if (branches.length ? !branch : !/\badult tennis\b/i.test(category)) continue;
    if (!title || /\b(junior|youth|private|pickleball|kids|tournament|league|cancell?ed)\b/i.test(title)) continue;
    // A series can include a second date before the time. Read individual dates below.
    const displayed = read('card-date');
    const date = displayed.replace(/ [-–] \w{3}, \w{3} \d{1,2}(?:st|nd|rd|th)?(?:,? 20\d\d)?, /,', ');
    const match = /^\w{3}, (\w{3}) (\d{1,2})(?:st|nd|rd|th)?(?:,? (20\d\d))?,/.exec(date);
    if (!match) return {error:'Unrecognized class date.'};
    const year = match[3] || today.getUTCFullYear() + (today.getUTCMonth()===11 && match[1]==='Jan' ? 1 : 0);
    const first = Date.parse(match[1]+' '+match[2]+', '+year+' 12:00 UTC');
    if (!Number.isFinite(first) || first>last || (first<today && !/\(\d+ dates?\)$/i.test(date))) continue;
    const key=JSON.stringify([id,category,date,title]);
    // A whole-series registration is not a list of individual, bookable dates.
    // Never click Register, or substitute the package price for a drop-in fee.
    if (displayed!==date && /\(\d+ dates?\)$/i.test(date) && read('register-btn')==='Register' &&
        !field(item,'events-list-view-upcoming-dates-btn-'+id)) {
      seriesOnly.add(key);
      continue;
    }
    if (branch) seenBranches.add(branch);
    const card={title,category,date,price:read('card-cost'),slots:read('slots'),
      registration_shown:read('register-btn')==='Register',dates:[]};
    occurrences.set(key,{id,card});
  }
  if (seenBranches.size!==branches.length) return {error:'Incomplete club list. Check categories and filters.'};
  if (!occurrences.size || occurrences.size>(branches.length?400:100)) return {error:'No usable adult class cards.'};
  for (const {id,card} of occurrences.values()) {
    const series = /\((\d+) dates?\)$/i.exec(card.date);
    if (!series) continue;
    const button = field(document,'events-list-view-upcoming-dates-btn-'+id);
    if (location.href!==url || button?.innerText.trim().toUpperCase()!=='VIEW UPCOMING DATES') return {error:'Missing series link.'};
    button.click();
    await wait(()=>field(document,'events-details-date-row-time-0'));
    if (location.origin!=='https://app.courtreserve.com' ||
        !location.pathname.startsWith('/Online/Events/Details/'+org+'/') ||
        !field(document,'events-details-card-'+id)) return {error:'Unexpected series page.'};
    card.details = location.href;
    const fields = document.querySelectorAll('[role="tabpanel"] [data-testid^="events-details-date-row-time-"]');
    for (const time of fields) {
      if (!time.getClientRects().length) continue;
      let row = time;
      while (row && row.getAttribute('role')!=='tabpanel' && !/^[A-Z]{3}\n\d{1,2}\n[A-Z]{3}\n/.test(row.innerText)) row=row.parentElement;
      if (!row || row.querySelectorAll('[data-testid^="events-details-date-row-time-"]').length!==1) return {error:'Series date layout changed.'};
      const parts = row.innerText.split('\n');
      // A sold-out date also shows a "Full" badge before its price. Scope
      // fields to this date; never use the series fee or another row's seats.
      const index=time.dataset.testid.split('-').pop();
      const price=field(row,'events-details-date-row-price-'+index)?.innerText.trim() ?? parts[4];
      if (parts[3]!==time.innerText || !/^\$\d+(?:\.\d\d)?(?: \+ tax)?$/.test(price)) return {error:'Series price layout changed.'};
      const seats=field(row,'events-details-date-row-slots-'+index)?.innerText.trim();
      const states=[seats,...parts.slice(4)].filter(Boolean);
      const status=states.find(v=>/^cancell?ed$/i.test(v)) ||
        states.find(v=>/^Full(?: - \d+ Registrant\(s\) Waitlisted)?$/i.test(v)) ||
        states.find(v=>/^(?:\d+ (?:slots?|spots?) (?:left|available)|\d+ of \d+ spots? remaining)$/i.test(v)) ||
        states.find(v=>v==='Register');
      card.dates.push([...parts.slice(0,4),price,...(status?[status]:[])].join('\n'));
    }
    if (card.dates.length!==Number(series[1])) return {error:'Incomplete series dates.'};
    history.back();
    await list();
  }
  const result={url,captured_at:now.toISOString(),cards:[...occurrences.values()].map(x=>x.card)};
  if (seriesOnly.size) result.seriesOnly=seriesOnly.size;
  return result;
}

const field = name => document.getElementById(name);
const statusLine = document.querySelector('output');
function showLog(rows=[]) {
  field('log').textContent=rows.slice().reverse().map(({time,attempt,stage,day,count})=>
    [new Date(time).toLocaleTimeString(), '#'+attempt, stage,
     day?'day '+day:'', stage==='rejected'?'HTTP '+count:count||stage==='day'?count+' classes':'']
      .filter(Boolean).join('  ')).join('\n');
}
function show({status, config}) {
  statusLine.textContent = status || 'Not connected';
  if (config) {
    field('source').value = config.source;
    field('grid').value = typeof config.grid==='string' ? config.grid : '';
    field('shared').value = config.shared || '';
    field('branches').value = config.branches || '';
    field('app').value = config.app;
  }
}
chrome.storage.local.get(['config', 'status']).then(show);
chrome.storage.local.get('gridLog').then(({gridLog})=>showLog(gridLog));
chrome.storage.onChanged.addListener(changes => {
  if (changes.gridLog) showLog(changes.gridLog.newValue);
  if (changes.status) statusLine.textContent = changes.status.newValue;
  if (changes.config?.newValue) field('app').value=changes.config.newValue.app;
});
document.querySelector('form').onsubmit = async event => {
  event.preventDefault();
  const source = field('source').value.trim();
  const shared = field('shared').value.trim();
  const branches = field('branches').value.split(',').map(s=>s.trim()).filter(Boolean);
  const grid = field('grid').value.trim();
  if ((shared && !/^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/\d{1,10}$/.test(shared)) ||
      Boolean(shared)!==Boolean(branches.length) || branches.length>12 ||
      branches.some(s=>!/^[a-z][a-z -]{0,49}$/i.test(s)) ||
      new Set(branches.map(s=>s.toLowerCase())).size!==branches.length) {
    statusLine.textContent = 'Check the shared list URL and branch names.';
    return;
  }
  const target = new URL(field('app').value);
  const key = field('key').value.trim();
  if (!/^https:\/\/app\.courtreserve\.com\/Online\/Events\/List\/\d{1,10}(\/[a-zA-Z0-9]+)?$/.test(source) ||
      !(target.hostname.endsWith('.ts.net') && target.protocol === 'https:' ||
        target.hostname === '127.0.0.1' && target.protocol === 'http:') ||
      target.search || target.hash || target.username || target.password || key.length < 32) {
    statusLine.textContent = 'Check the club list, private app URL and import key.';
    return;
  }
  const origins=[target.protocol+'//'+target.hostname+'/*'];
  if (grid) origins.push('https://'+grid+'.my.accusportview.com/*');
  const allowed = await chrome.permissions.request({origins});
  if (!allowed) {
    statusLine.textContent = 'Private app access declined.';
    return;
  }
  field('key').value = '';
  const app = target.href.replace(/\/?$/, '/');
  await chrome.alarms.clear('grid-followup');
  await chrome.storage.local.remove(['gridNext','reports','gridLog','paused']);
  await chrome.storage.local.set({config:{app,source,key,grid,shared,branches:branches.join(',')}, status:'Syncing…'});
  await chrome.runtime.sendMessage('sync');
};
field('sync').onclick = () => chrome.runtime.sendMessage('sync');
field('stop').onclick = async () => {
  await chrome.alarms.clear('courses');
  await chrome.alarms.clear('cutover');
  await chrome.alarms.clear('grid-followup');
  await chrome.storage.local.remove(['config','paused','reports','gridLog','gridNext']);
  await chrome.storage.local.set({status:'Disconnected'});
  document.querySelector('form').reset();
};

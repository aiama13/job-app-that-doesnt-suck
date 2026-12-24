const $ = id => document.getElementById(id);
const ICONS = { sites: 'employer.svg', indeed: 'indeed.png', linkedin: 'linkedin.png', employers: 'nearby.svg' };
const UNREAD = 'No job description';
const VIEWS = { fresh: 'New', new: 'All jobs', applied: 'Applied', dismissed: 'Hidden', unread: 'LinkedIn: title only', filtered: 'Filtered out' };
const STYLES = { on_site: 'On-site', hybrid: 'Hybrid', remote: 'Remote' };
const KINDS = { full_time: 'Full-time', internship: 'Internship', part_time: 'Part-time', other: 'Other' };
const PLACE = { blocked: 'Blocked us, open it yourself', unreachable: "Site didn't load", no_page: 'No careers page', link_only: 'Check their page' };
let data = null, open = new Set(), timer = null, toastTimer;

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== 'list') e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k != null && k !== false));
  return e;
}
function toast(msg) {
  $('toast').textContent = msg; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 6000);
}
async function call(method, url, body) {
  const opts = { method };
  if (body instanceof FormData) opts.body = body;
  else if (body) { opts.body = JSON.stringify(body); opts.headers = { 'Content-Type': 'application/json' }; }
  let r;
  try { r = await fetch(url, opts); } catch { toast('App is closed. Type .\\run to open it.'); throw new Error('offline'); }
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    toast(typeof d.detail === 'string' ? d.detail : "That didn't work.");
    throw new Error('failed');
  }
  return r;
}
const quiet = p => p.catch(() => {});

async function load() {
  data = await (await call('GET', '/api/state')).json();
  draw();
  if (!employersFor || employersFor !== employersKey()) quiet(loadEmployers());
  if (data.run.running && !timer) timer = setInterval(() => quiet(poll()), 1500);
}
let lastFound = '';
const texts = {};
async function poll() {
  const run = await (await call('GET', '/api/run')).json();
  data.run = run;
  if (!run.running) { clearInterval(timer); timer = null; lastFound = ''; drawUsage(true); return load(); }
  const now = run.found + '/' + run.checked;
  if (now !== lastFound) { lastFound = now; return load(); }
  drawRun();
}

function draw() {
  const ready = !!data.profile, s = data.settings;
  $('app').hidden = $('found').hidden = $('parsed').hidden = !ready;
  $('cv').classList.toggle('two', ready);
  if (!opened) { opened = true; $('cv').open = !ready; $('wants').open = !s.titles.length || !s.places.length; }
  $('drop-title').textContent = ready ? data.resume.name : 'Add resume';
  $('drop-hint').textContent = data.profile?.basic ? 'Read without Claude. Check your job titles and keywords.' : ready ? 'Drop or click to replace' : 'PDF or Word. Drop it here or click.';
  const few = (list, n) => list.length > n ? [...list.slice(0, n), `+${list.length - n}`] : list;
  const show = (id, list) => $(id).replaceChildren(...list.map(x => el('span', { className: 'chip' }, x)));
  show('cv-brief', ready ? [data.resume.name, ...few(data.profile.skills, 5)] : []);
  const used = ready ? data.profile.skills.filter(k => !gone(k)) : [];
  $('brief').replaceChildren(...[...few(s.titles, 3), ...few(s.places, 2), ...few([...s.keywords, ...used], 3)].map(x => el('span', { className: 'chip' }, x)),
    ...s.sources.map(k => el('img', { className: 'board', src: 'boards/' + ICONS[k], alt: data.source_names[k], title: data.source_names[k] })));
  show('skills', ready ? data.profile.skills : []);
  $('radius').value = s.radius; $('remote').checked = s.remote;
  for (const box of levelBoxes) box.checked = s.levels.includes(box.value);
  chips('titles', s.titles, 'Add a job title', 8, 0, async v => { s.titles = v; await saveSettings(); });
  chips('places', s.places, 'City, State', 5, 0, async v => { s.places = v; await saveSettings(); await load(); });
  chips('keywords', [...used, ...s.keywords.filter(k => !used.some(u => same(u, k)))], 'Add a keyword', 40, 0, async v => {
    const cv = ready ? data.profile.skills : [], has = k => v.some(x => same(x, k));
    s.skipped = cv.filter(k => !has(k));
    s.keywords = v.filter(k => !cv.some(c => same(c, k))).slice(0, 12);
    await saveSettings();
  }, x => used.includes(x));
  drawSources();
  drawScoring();
  drawAddon();
  if (!ready) return;
  if (resumeShown !== data.resume.at) quiet(call('GET', '/api/resume.md').then(x => x.text()).then(t => { $('resume-text').textContent = t; resumeShown = data.resume.at; }));
  drawRun(); drawFilters(); drawRows();
}
let resumeShown = null, opened = false;
const same = (a, b) => a.toLowerCase() === b.toLowerCase();
const gone = k => data.settings.skipped.some(x => same(x, k));
function chips(id, list, hint, max, min, save, pink = () => false) {
  const box = $(id);
  if (box.contains(document.activeElement) && document.activeElement.value) return;
  const put = v => quiet(save(v).then(draw));
  const add = e => { const v = e.target.value.trim(); if (v) { e.target.value = ''; put([...new Set([...list, v])]); } };
  box.replaceChildren(...list.map(x => el('span', { className: 'chip' + (pink(x) ? ' cv' : '') }, x, list.length > min && el('button', { title: 'Remove', ariaLabel: 'Remove ' + x, onclick: () => put(list.filter(y => y !== x)) }, '×'))),
    list.length < max ? el('input', { placeholder: hint, ariaLabel: hint, maxLength: 80, onkeydown: e => { if (e.key === 'Enter') add(e); }, onblur: add }) : '');
}
function drawSources() {
  const s = data.settings;
  $('sources').replaceChildren(...Object.entries(data.source_names).map(([k, name]) => {
    const on = s.sources.includes(k), n = data.jobs.filter(j => statusOf(j) === 'new' && feedOf(j) === k).length;
    const tip = { sites: "Free list from stapply.ai, taken from employers' hiring pages. US only. About a minute, or a moment if the list hasn't changed.", linkedin: `Collects in the background while the app is open. ${data.collected.toLocaleString()} saved.${data.resting ? ` Paused for ${data.resting} min.` : ''}`, indeed: 'About 2 minutes. Indeed may block it at times.',
      employers: "Visits 30 local employers' own websites, starred ones first. About 6 minutes." }[k];
    return el('button', { className: 'feed', role: 'switch', ariaChecked: String(on), title: tip, onclick: () => {
      s.sources = on ? s.sources.filter(x => x !== k) : [...s.sources, k];
      quiet(saveSettings()); draw(); $('sources').querySelector(`[data-k=${k}]`).focus();
    }, 'data-k': k }, el('img', { src: 'boards/' + ICONS[k], alt: '' }), el('span', {}, name), n > 0 && el('small', { title: 'Jobs in your list' }, String(n)), el('i', {}));
  }));
}
const levelBoxes = [...$('levels').querySelectorAll('input')];
for (const box of levelBoxes) box.addEventListener('change', () => {
  if (!levelBoxes.some(b => b.checked)) box.checked = true;  // at least one
  data.settings.levels = levelBoxes.filter(b => b.checked).map(b => b.value);
  quiet(saveSettings().then(load));
});
function drawScoring() {
  const s = data.settings;
  $('scoring').replaceChildren(el('button', { className: 'feed', role: 'switch', ariaChecked: String(s.ai),
    title: 'Every job gets points for title, skills and experience. On: Claude then reads the best ' + data.batch + '. Off: points only.',
    onclick: () => { s.ai = !s.ai; quiet(saveSettings()); draw(); $('scoring').firstChild.focus(); } }, el('span', {}, 'AI scoring'), el('i', {})));
}
const MARK = { waiting: '', now: '', done: '✓', failed: '!', stopped: '–' };
function drawRun() {
  const r = data.run, on = data.settings.sources;
  $('go').disabled = r.running || !on.length;
  $('go-new').hidden = !data.new_since && !data.jobs.length;  // nothing to be newer than yet
  $('go-new').disabled = r.running || !(on.includes('sites') || on.includes('indeed') || on.includes('linkedin'));
  const left = data.jobs.filter(j => inView(j, 'new') && j.scored === 'points').length;
  $('go-ai').hidden = r.running || !data.settings.ai || !left;
  $('go-ai').textContent = `Score ${Math.min(left, data.batch)} more with AI`;
  $('stop').hidden = !r.running;
  $('stages').hidden = !r.stages.length;
  $('stages').replaceChildren(...r.stages.map(s => {
    const bar = el('i', {}); bar.style.width = s.status === 'now' && s.total ? 100 * s.done / s.total + '%' : s.status === 'now' ? '6%' : s.status === 'waiting' ? '0' : '100%';
    return el('li', { className: s.status, ariaCurrent: s.status === 'now' ? 'step' : 'false' },
      el('div', { className: 'top' }, ICONS[s.key] ? el('img', { src: 'boards/' + ICONS[s.key], alt: '' }) : el('img', { src: 'pup.svg', alt: '' }),
        el('b', {}, (s.status === 'now' && ICONS[s.key] ? 'Searching ' : '') + s.name), el('span', { className: 'mark' }, MARK[s.status])),
      el('div', { className: 'said' }, s.text + (s.status === 'now' && s.total ? ` (${Math.min(s.done + (ICONS[s.key] && s.key !== 'employers' ? 1 : 0), s.total)} of ${s.total})` : '')),
      el('div', { className: 'line' }, bar));
  }));
  const notes = r.error ? [r.error] : r.notes;
  $('notes').hidden = !notes.length; $('notes').textContent = notes.join('\n');
}
// The list can be thousands long, so it is only fetched when it could have changed.
const employersKey = () => JSON.stringify([data.settings.places, data.settings.radius, data.resume?.at, data.run.running]);
let employersFor = '', employers = [], empTab = null, empAll = false;
const EMP = {
  look: ['Worth a look', c => !!c.why, 'May have jobs that fit'],
  hiring: ['Hiring now', c => c.ads > 0, 'Has a recent job post on Indeed, any kind of job'],
  star: ['Starred', c => c.star, 'Visited first in the next search'],
  visited: ['Visited', c => !!c.status, 'The app checked their website'],
  all: ['All', () => true, 'Every employer found in the area'],
};
const loadEmployers = async () => { employersFor = employersKey(); employers = await (await call('GET', '/api/employers')).json(); drawCompanies(); };
function drawCompanies() {
  const n = k => employers.filter(EMP[k][1]).length, box = $('companies');
  box.hidden = !employers.length;
  if (!empTab) empTab = n('look') ? 'look' : 'all';
  box.querySelector('summary .chips').replaceChildren(...['look', 'all'].filter(n).map(k => el('span', { className: 'chip' }, `${n(k).toLocaleString()} ${k === 'all' ? 'in total' : 'worth a look'}`)));
  $('emp-tabs').replaceChildren(...Object.entries(EMP).map(([k, [name, , tip]]) => el('button', { className: 'chip tab', title: tip, ariaPressed: String(k === empTab), onclick: () => { empTab = k; empAll = false; drawCompanies(); } }, name, el('b', {}, n(k).toLocaleString()))));
  const find = $('emp-find').value.trim().toLowerCase();
  const cs = employers.filter(c => EMP[empTab][1](c) && `${c.name} ${c.type || ''} ${c.town || ''}`.toLowerCase().includes(find))
    .sort((a, b) => b.star - a.star || a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
  const said = c => c.jobs_found ? c.jobs_found + (c.jobs_found === 1 ? ' job found' : ' jobs found') : c.status ? PLACE[c.status] || 'No local jobs' : '';
  box.querySelector('ul').replaceChildren(...(empAll ? cs : cs.slice(0, 100)).map(c => {
    const listed = c.domain.startsWith('name:');
    return el('li', {},
      listed ? el('i', {}) : el('button', { className: 'star', ariaPressed: String(c.star), ariaLabel: 'Star ' + c.name, title: c.star ? 'Starred: visited first in the next search' : 'Star to visit first in the next search',
        onclick: () => quiet(call('PUT', '/api/star', { domain: c.domain, on: !c.star }).then(() => { c.star = !c.star; drawCompanies(); })) }, c.star ? '★' : '☆'),
      el('div', {}, el('a', { href: safe(c.careers_url || c.website), target: '_blank', rel: 'noopener noreferrer',
        title: c.careers_url ? 'Open careers page' : listed ? 'Open one of their job posts' : 'Open website' }, c.name), c.why && el('small', { title: 'Why it may fit' }, c.why)),
      c.ads > 0 && el('span', { className: 'key strong', title: 'Recent job posts on Indeed, any kind of job' }, 'Hiring'),
      el('span', {}, [said(c), c.town || (c.distance != null ? c.distance + ' mi' : '')].filter(Boolean).join(' · ')));
  }), ...(!empAll && cs.length > 100 ? [el('li', {}, el('button', { className: 'plain', onclick: () => { empAll = true; drawCompanies(); } }, `Show all ${cs.length.toLocaleString()}`))] : []),
    ...(cs.length ? [] : [el('li', {}, 'Nothing here yet')]));
}
$('emp-find').addEventListener('input', () => { empAll = false; drawCompanies(); });
const safe = u => /^https?:\/\//i.test(u || '') ? u : '#';
const feedOf = j => j.origin === 'nearby' ? 'employers' : { 'US job list': 'sites', Indeed: 'indeed', LinkedIn: 'linkedin' }[j.source] || 'employers';
// Feeds turned off are hidden, except jobs she already applied to.
const fedBy = j => j.status === 'applied' || data.settings.sources.includes(feedOf(j));
const isNew = j => !!data.new_since && j.first_seen >= data.new_since;
const inView = (j, k) => fedBy(j) && (k === 'fresh' ? statusOf(j) === 'new' && isNew(j) : statusOf(j) === k);
const statusOf = j => j.status !== 'new' ? j.status : j.off ? 'filtered' : j.hidden_reason === UNREAD && j.source === 'LinkedIn' ? 'unread' : j.hidden_reason ? 'filtered' : 'new';
function daysOld(d) {
  const [y, m, day] = d.split('-').map(Number), now = new Date();
  return Math.max(0, Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(y, m - 1, day)) / 864e5));
}
function age(d) {
  const n = daysOld(d);
  return n === 0 ? 'Today' : n === 1 ? 'Yesterday' : n < 60 ? n + ' days ago' : Math.round(n / 30) + ' months ago';
}
const dateText = d => { const [y, m, day] = d.split('-').map(Number); return new Date(y, m - 1, day).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }); };
function yearlyPay(text) {
  const t = (text || '').replace(/,/g, ''), m = t.match(/\d+(\.\d+)?\s*k?/gi);
  if (!m) return null;
  const nums = m.slice(0, 2).map(x => parseFloat(x) * (/k/i.test(x) ? 1000 : 1)), top = Math.max(...nums);
  const times = /hour|hr\b/i.test(t) ? 2080 : /week/i.test(t) ? 52 : /month/i.test(t) ? 12 : top < 200 ? 2080 : 1;
  return top * times >= 5000 ? top * times : null;
}
const text = f => ({ value: j => (f(j) || '').toLowerCase(), show: f, type: 'text' });
const pick = (f, options) => ({ value: f, show: j => options[f(j)], type: 'pick', options });
const atMost = (f, show, options) => ({ value: f, show, type: 'max', options });
const atLeast = (f, show, options) => ({ value: f, show, type: 'min', options });
const checks = j => { try { return JSON.parse(j.checks) || []; } catch { return []; } };
const LEVEL = { strong: 'Strong', partial: 'Partial', missing: 'Missing' };
const BOARDS = { Indeed: 'indeed.png', LinkedIn: 'linkedin.png', 'Nearby employer': 'nearby.svg', 'Employer site': 'nearby.svg' };
const pairs = j => { try { return JSON.parse(j.matches) || []; } catch { return []; } };
// Remote jobs often name the employer's own city.
const town = j => (j.location || '').replace(/\(?\bremote\b\)?|\bunited states( of america)?\b|\bUSA?\b/gi, '').replace(/^[\s,;·-]+|[\s,;·-]+$/g, '');
// Every column: how to read it, show it and filter it. Blank values stay in when a number filter is on.
const COLS = {
  fit: { name: 'Match', tip: 'How well it fits the resume, out of 100', ...atLeast(j => j.fit, j => j.fit == null ? null : String(j.fit), { 80: '80+', 70: '70+', 60: '60+', 50: '50+' }), down: true, sort: j => j.fit == null ? null : j.fit },
  title: { name: 'Job', ...text(j => j.title) },
  company: { name: 'Company', ...text(j => j.company) },
  reason: { name: 'Why it matches', tip: 'What the job asks for, compared with the resume', ...text(j => checks(j).length ? checks(j).map(c => `${c.need} ${c.evidence} ${c.level}`).join(' ') : pairs(j).map(p => p.resume + ' ' + p.job).join(' ')), sort: j => checks(j).length ? 100 + checks(j).filter(c => c.level === 'strong').length : pairs(j).length, down: true },
  source: { name: 'Board', ...pick(j => j.origin === 'nearby' ? 'Nearby employer' : j.source, {}) },
  posted: { name: 'Posted', ...atMost(j => j.posted ? daysOld(j.posted) : null, j => j.posted && dateText(j.posted), { 1: '1 day', 3: '3 days', 7: '7 days', 14: '14 days', 30: '30 days' }) },
  pay: { name: 'Pay', tip: 'Hourly pay is compared as full-time yearly pay', ...atLeast(j => yearlyPay(j.salary), j => j.salary, { 40000: '$40k+', 50000: '$50k+', 60000: '$60k+', 70000: '$70k+' }), down: true },
  tfit: { name: 'Title match', tip: 'Judged by the title alone', ...pick(j => j.reason, { Close: 'Close', Maybe: 'Maybe' }) },
  applied: { name: 'Applied on', ...atMost(j => j.applied_on ? daysOld(j.applied_on) : null, j => j.applied_on && dateText(j.applied_on), { 7: '7 days', 14: '14 days', 30: '30 days' }) },
  notes: { name: 'Notes', ...text(j => j.notes) },
  location: { name: 'Location', ...text(j => j.remote ? 'Remote' + (town(j) ? ', listed in ' + town(j) : '') : j.location || 'Location not listed') },
  style: { name: 'Where', ...pick(j => j.work_style, STYLES) },
  kind: { name: 'Type', ...pick(j => j.kind || 'other', KINDS) },
  years: { name: 'Experience', tip: 'Least experience the posting asks for', ...atMost(j => j.min_years, j => j.min_years == null ? null : j.min_years === 0 ? 'None' : j.min_years + (j.min_years === 1 ? '+ year' : '+ years'), { 0: 'None', 1: 'Up to 1', 2: 'Up to 2' }) },
  portfolio: { name: 'Portfolio', tip: 'Whether the posting asks for work samples', ...pick(j => j.portfolio == null ? null : String(j.portfolio), { 1: 'Needed', 0: 'Not mentioned' }) },
  software: { name: 'Software', ...text(j => j.software) },
  act: { name: '', type: 'none', value: () => null, show: () => null },
};
COLS.source.show = COLS.source.value;
const store = (k, v) => localStorage.setItem(k, JSON.stringify(v));
const stored = (k, v) => { try { return JSON.parse(localStorage.getItem(k)) ?? v; } catch { return v; } };
const APPLIED = ['title', 'company', 'applied', 'notes', 'source', 'pay', 'location', 'posted', 'act'];
let view = stored('view', 'new'), allFilters = stored('filters2', {}), sorts = stored('sorts', {}), hiddenCols = new Set(stored('hiddenCols2', ['style', 'kind', 'portfolio', 'software']));
if (!VIEWS[view]) view = 'new';
const filters = () => allFilters[view] ||= {};
const sortNow = () => COLS[sorts[view]?.col] ? sorts[view] : view === 'applied' ? { col: 'applied', down: false } : view === 'unread' ? { col: 'tfit', down: false } : { col: 'fit', down: true };
function shownCols() {
  if (view === 'unread') return ['tfit', 'title', 'company', 'location', 'posted', 'act'].map(k => [k, COLS[k]]);
  let cols = view === 'applied' ? APPLIED.map(k => [k, COLS[k]]) : Object.entries(COLS).filter(([k]) => !hiddenCols.has(k) && !['applied', 'notes', 'tfit'].includes(k));
  const room = $('wrap').clientWidth, need = () => cols.reduce((n, [k]) => n + WIDE[k], 0);
  if (innerWidth > 1180) for (const d of DROP) if (room && need() > room) cols = cols.filter(([k]) => k !== d);  // never squeeze: See match still shows it
  return cols;
}

function keep(j) {
  return inView(j, view) && Object.entries(filters()).every(([k, want]) => {
    const c = COLS[k];
    if (!c || want === '') return true;
    const v = c.value(j);
    if (c.type === 'text') return want.toLowerCase().split(/\s+/).every(w => v.includes(w));
    if (c.type === 'pick') return v === want;
    return v == null || (c.type === 'max' ? v <= +want : v >= +want);
  });
}
function order(a, b) {
  const sort = sortNow();
  if (sort.col === 'fit' && sort.down && (a.scored === 'points') !== (b.scored === 'points')) return a.scored === 'points' ? 1 : -1;  // the two scales differ: Claude's go first
  const f = COLS[sort.col].sort || COLS[sort.col].value, x = f(a), y = f(b), ex = x == null || x === '', ey = y == null || y === '';
  if (ex || ey) return ex - ey;
  return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y))) * (sort.down ? -1 : 1);
}
// Share of the page each column gets; they always add up to the full width.
const WIDE = { tfit: 130, fit: 84, title: 210, company: 140, reason: 330, source: 74, posted: 124, pay: 140, location: 140, style: 100, kind: 112, years: 124, portfolio: 112, software: 150, act: 128, applied: 130, notes: 300 };
const DROP = ['software', 'portfolio', 'kind', 'style', 'years', 'source', 'location', 'pay', 'posted'];
function drawFilters() {
  if ($('filters').contains(document.activeElement)) return;
  const sort = sortNow();
  const setFilter = (k, v, box) => { v ? filters()[k] = v : delete filters()[k]; box.classList.toggle('set', !!v); store('filters2', allFilters); drawRows(); };
  const all = shownCols().reduce((n, [k]) => n + WIDE[k], 0);
  $('heads').replaceChildren(...shownCols().map(([k, c]) => el('th', { className: 'c-' + k, ariaSort: sort.col === k ? (sort.down ? 'descending' : 'ascending') : 'none' },
    c.type === 'none' ? '' : el('button', { title: (c.tip ? c.tip + '. ' : '') + 'Click to sort', onclick: () => {
      sorts[view] = { col: k, down: sort.col === k ? !sort.down : !!c.down }; store('sorts', sorts); drawFilters(); drawRows();
    } }, c.name + (sort.col === k ? (sort.down ? ' ↓' : ' ↑') : '')))));
  const spare = Math.max(0, $('wrap').clientWidth - all), grow = { reason: .5, notes: .5, title: .25, company: .25 };
  shownCols().forEach(([k], i) => $('heads').children[i].style.width = WIDE[k] + spare * (grow[k] || 0) + 'px');
  $('filters').replaceChildren(...shownCols().map(([k, c]) => {
    if (c.type === 'none') return el('th', {});
    const now = filters()[k] || '', cls = now ? 'set' : '';
    if (c.type === 'text') return el('th', { className: 'c-' + k, 'data-name': c.name }, el('input', { value: now, className: cls, placeholder: 'Search', ariaLabel: 'Filter ' + c.name, oninput: e => setFilter(k, e.target.value, e.target) }));
    const opts = k === 'source' ? Object.fromEntries([...new Set(data.jobs.map(c.value))].sort().map(x => [x, x])) : c.options;
    const box = el('select', { className: cls, ariaLabel: 'Filter ' + c.name, onchange: e => { setFilter(k, e.target.value, e.target); e.target.blur(); } },
      el('option', { value: '' }, 'All'), ...Object.entries(opts).sort((a, b) => c.type === 'min' ? b[0] - a[0] : 0).map(([v, n]) => el('option', { value: v }, n)));
    box.value = now;
    return el('th', { className: 'c-' + k, 'data-name': c.name, title: c.type === 'max' || c.type === 'min' ? 'Jobs that don\'t say stay in the list' : '' }, box);
  }));
  $('cols').querySelector('div').replaceChildren(...Object.entries(COLS).filter(([k]) => !['title', 'applied', 'notes', 'act', 'tfit'].includes(k)).map(([k, c]) => el('label', {},
    el('input', { type: 'checkbox', checked: !hiddenCols.has(k), onchange: e => { e.target.checked ? hiddenCols.delete(k) : hiddenCols.add(k); if (!e.target.checked) delete filters()[k]; store('filters2', allFilters); store('hiddenCols2', [...hiddenCols]); drawFilters(); drawRows(); } }), ' ' + c.name)));
}
let most = 200, mostFor = '';  // drawing thousands of rows at once is slow
function drawRows() {
  const here = data.jobs.filter(j => inView(j, view)), shown = here.filter(keep).sort(order), cols = shownCols();
  $('cols').hidden = ['applied', 'unread'].includes(view);
  $('views').replaceChildren(...Object.entries(VIEWS).map(([k, n]) => el('button', { role: 'tab', title: k === 'unread' ? 'No description to compare. Click a job to read it on LinkedIn.' : '', ariaSelected: String(k === view), onclick: () => { view = k; store('view', k); document.activeElement.blur(); drawFilters(); drawRows(); } }, n, el('b', {}, String(data.jobs.filter(j => inView(j, k)).length)))));
  $('count').textContent = shown.length < here.length ? `Showing ${shown.length} of ${here.length}` : '';
  const now = JSON.stringify([view, filters()]);
  if (now !== mostFor) { most = 200; mostFor = now; }
  $('rows').replaceChildren(...shown.slice(0, most).flatMap(j => row(j, cols)), ...(shown.length > most ? [el('tr', {}, el('td', { colSpan: cols.length },
    el('button', { className: 'peek', onclick: () => { most += 200; drawRows(); } }, `Show more (${(shown.length - most).toLocaleString()} left)`)))] : []));
  $('empty').hidden = shown.length > 0;
  $('empty').textContent = here.length ? 'No jobs match these filters' : !data.settings.sources.length ? 'Turn on a job site' : view === 'fresh' ? 'No new jobs from the last search' : view !== 'new' ? 'Nothing here yet' : data.run.running ? 'Looking for jobs…' : 'No jobs yet';
}
// The full check when there is one, otherwise the quick word pairs.
const proof = j => checks(j).length ? checks(j) : pairs(j).map(p => ({ need: '', quote: p.job, evidence: p.resume, level: 'strong', must: true }));
const tally = j => {
  const cs = checks(j), n = l => cs.filter(c => c.level === l).length;
  return cs.length ? `${n('strong')} strong · ${n('partial')} partial · ${n('missing')} missing` : pairs(j).length ? `${pairs(j).length} matches found, quick look` : 'Nothing in common found';
};
const says = c => el('div', { className: 'say ' + c.level }, el('div', {}, el('b', {}, 'Job '), `“${c.quote}”`), el('div', {}, el('b', {}, 'You '), c.evidence ? `“${c.evidence}”` : 'Nothing found'));
// Marks each quoted phrase inside the posting, ignoring punctuation and formatting between words.
function marked(text, list) {
  const spots = [];
  for (const c of list) {
    const words = c.quote.toLowerCase().match(/[a-z0-9+#]+/g);
    const m = words && text.match(new RegExp(words.map(w => w.replace(/[+]/g, '\\+')).join('[^a-z0-9+#]+'), 'i'));
    if (m) spots.push({ at: m.index, end: m.index + m[0].length, c });
  }
  spots.sort((a, b) => a.at - b.at);
  const out = []; let pos = 0;
  for (const s of spots) {
    if (s.at < pos) continue;
    out.push(text.slice(pos, s.at), el('mark', { className: s.c.level, title: s.c.evidence ? 'Resume: ' + s.c.evidence : 'Not found in the resume' }, text.slice(s.at, s.end)));
    pos = s.end;
  }
  return [...out, text.slice(pos)];
}
const matchLevel = n => n >= 65 ? ['great', 'Great match'] : n >= 50 ? ['good', 'Good match'] : n >= 38 ? ['fair', 'Okay match'] : ['low', 'Weak match'];
function row(j, cols) {
  const isOpen = open.has(j.id);
  const toggle = () => {
    isOpen ? open.delete(j.id) : open.add(j.id); drawRows();
    if (!isOpen && !texts[j.id]) quiet(call('GET', `/api/jobs/${j.id}/text`).then(r => r.text()).then(t => { texts[j.id] = t; drawRows(); }));
  };
  const cells = cols.map(([k, c]) => {
    const td = (...kids) => el('td', { className: 'c-' + k, 'data-name': c.name }, ...kids);
    if (k === 'title') return td(el('div', { className: 'tags' }, isNew(j) && ['new', 'unread'].includes(statusOf(j)) && el('span', { className: 'new', title: 'Found in the last search, ' + ago(j.first_seen) }, 'New'), !!j.clearance && el('span', { className: 'new clear', title: 'Asks for a government security clearance' }, 'Clearance'), !!j.early && j.status === 'new' && el('span', { className: 'new early', title: 'LinkedIn said few people had applied when this was found' }, 'Early applicant')), el('a', { href: safe(j.url), target: '_blank', rel: 'noopener noreferrer', title: j.direct ? "Opens the employer's posting" : 'Opens the job site listing' }, j.title), ' ',
      statusOf(j) !== 'unread' && el('button', { className: 'peek', ariaExpanded: String(isOpen), onclick: toggle }, isOpen ? 'Close' : 'See match'));
    if (k === 'tfit') return td(el('span', { className: 'key ' + (j.reason === 'Close' ? 'strong' : 'partial') }, c.show(j) || 'Not sorted'));
    if (k === 'act') return td(...actions(j));
    if (k === 'notes') return td(el('div', { className: j.notes ? 'note' : 'none' }, j.notes || 'No notes'));
    const v = c.show(j);
    if (k === 'fit' && v) { const [cls, name] = matchLevel(j.fit); return td(el('div', { className: cls, title: name + (j.checks ? ', from the requirements check' : ', quick score only') }, v), el('small', { title: j.scored === 'points' ? 'Points for title, skills and experience' : j.checks ? 'Claude checked it line by line' : 'Claude read it, but not line by line yet' }, j.scored === 'points' ? 'Points' : 'AI')); }
    if (k === 'source') return td(el('img', { className: 'board', src: `boards/${BOARDS[v] || 'employer.svg'}`, alt: v, title: v }));
    if (k === 'reason' && !checks(j).length) return td(el('div', {}, j.reason || 'Not compared yet'), pairs(j).length > 0 && el('div', { className: 'keys' }, ...pairs(j).slice(0, 6).map(p => el('span', { className: 'key strong', title: 'In the posting and your resume' }, p.resume))));
    if (k === 'reason') {
      const cs = proof(j), good = cs.filter(c => c.level !== 'missing');
      return td(el('div', { className: 'says' }, ...(good.length ? good : cs).slice(0, 2).map(says)), el('div', { className: 'tally' }, tally(j)));
    }
    if (k === 'location' && j.remote) return td(el('div', { title: town(j) ? 'You can work from home. The employer listed it in ' + town(j) + '.' : '' }, 'Remote'), town(j) && el('small', {}, 'Listed in ' + town(j)));
    if (k === 'posted' && !v && j.seen) return td(el('div', { title: 'No posting date. The job was still listed on this day.' }, 'Seen ' + dateText(j.seen)));
    if (k === 'posted' && v) return td(el('div', {}, v), el('small', {}, age(j.posted)));
    return td(v ? el('div',  k === 'location' ? { title: v } : {}, v) : el('span', { className: 'none', title: 'Not listed' }, '–'));
  });
  return [el('tr', { className: isOpen ? 'opened' : '' }, ...cells), isOpen && el('tr', { className: 'info' }, el('td', { colSpan: cols.length }, details(j)))].filter(Boolean);
}
const setStatus = (j, body) => quiet(call('PUT', '/api/jobs/' + j.id, body).then(load).then(() => toast({ applied: 'Saved in the Applied tab', dismissed: 'Moved to the Hidden tab', new: 'Moved back to All jobs' }[body.status])));
const ago = t => { const m = Math.round(Date.now() / 60000 - t / 60); return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} hr ago` : `${Math.round(m / 1440)} days ago`; };
function actions(j) {
  const btn = (name, cls, fn, title = '') => el('button', { className: 'act ' + cls, title, ariaLabel: `${name}: ${j.title}`, onclick: fn }, name);
  const applied = btn('Applied', 'yes', () => openApply(j), 'Add to your applied list'), back = n => btn(n, 'no', () => setStatus(j, { status: 'new' }), 'Moves it back to All jobs');
  return { new: [applied, btn('Hide', 'no', () => setStatus(j, { status: 'dismissed' }), 'Find it later under Hidden')],
    applied: [btn('Edit', 'yes', () => openApply(j)), back('Undo')], dismissed: [applied, back('Unhide')], filtered: [applied, back('Keep')], unread: [applied, btn('Hide', 'no', () => setStatus(j, { status: 'dismissed' }), 'Find it later under Hidden')] }[statusOf(j)];
}
let applying = null;
function openApply(j) {
  const d = new Date(), today = [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, '0')).join('-');
  applying = j;
  $('apply-job').textContent = `${j.title}, ${j.company}`;
  $('apply-date').value = j.applied_on || today; $('apply-notes').value = j.notes || '';
  $('apply').showModal(); $('apply-notes').focus();
}
$('apply').addEventListener('submit', e => {
  if (e.submitter?.value === 'save') setStatus(applying, { status: 'applied', applied_on: $('apply-date').value || null, notes: $('apply-notes').value });
});
function details(j) {
  const cs = proof(j), words = [...new Set(cs.filter(c => c.evidence).map(c => c.evidence))];
  const extra = Object.entries(COLS).filter(([k, c]) => !shownCols().some(([s]) => s === k) && !['reason', 'notes', 'applied', 'act', 'tfit'].includes(k) && c.show(j)).map(([, c]) => `${c.name}: ${c.show(j)}`);
  return el('div', { className: 'detail' },
    j.notes && el('section', {}, el('h3', {}, 'Notes'), el('div', { className: 'note' }, j.notes)),
    (j.hidden_reason || j.off) && el('div', { className: 'flag' }, 'Filtered out: ' + (j.hidden_reason || j.off)),
    j.concern && el('div', { className: 'flag' }, 'Watch for: ' + j.concern),
    words.length > 0 && el('section', {}, el('h3', {}, 'Resume keywords that match'), el('div', { className: 'keys' }, ...words.map(w => el('span', { className: 'key ' + cs.find(c => c.evidence === w).level }, w)))),
    el('div', { className: 'sides' },
      el('section', {}, el('h3', {}, 'Side by side'), checks(j).length ? el('table', { className: 'checks' }, el('tbody', {},
        el('tr', {}, el('th', {}, 'Posting says'), el('th', {}, 'Resume says'), el('th', {}, 'Result')),
        ...cs.map(c => el('tr', {}, el('td', {}, c.need && el('b', {}, c.need + (c.must ? ' (required)' : '')), el('div', {}, `“${c.quote}”`)), el('td', {}, c.evidence ? `“${c.evidence}”` : 'Nothing found'),
          el('td', {}, el('span', { className: 'key ' + c.level }, LEVEL[c.level])))))) : el('div', {}, el('p', {}, j.reason || 'Not compared yet'), j.has_text && data.settings.ai && el('button', { className: 'peek', title: 'Checks each requirement against your resume. Uses a little Claude.', onclick: e => { e.target.disabled = true; e.target.textContent = 'Comparing…'; quiet(call('POST', `/api/jobs/${j.id}/check`).finally(() => { load(); drawUsage(true); })); } }, 'Compare line by line')), extra.length > 0 && el('p', { className: 'none' }, extra.join(' · '))),
      el('section', {}, el('h3', {}, 'Posting'), el('pre', {}, ...(texts[j.id] ? marked(texts[j.id].replace(/\*\*|\\(?=[^a-z0-9\s])/gi, ''), cs) : ['Loading…'])))));
}
let sized;
addEventListener('resize', () => { clearTimeout(sized); sized = setTimeout(() => { if (data?.profile) { drawFilters(); drawRows(); } }, 150); });
$('clear').addEventListener('click', () => { allFilters[view] = {}; store('filters2', allFilters); drawFilters(); drawRows(); });
document.addEventListener('click', e => { if (!$('cols').contains(e.target)) $('cols').open = false; });

async function saveSettings() {
  const s = data.settings;
  s.radius = +$('radius').value; s.remote = $('remote').checked;
  await call('PUT', '/api/settings', s);
}
for (const id of ['radius', 'remote']) $(id).addEventListener('change', () => quiet(saveSettings().then(load)));
for (const [id, url] of [['go', '/api/search'], ['go-new', '/api/search?new=true']]) $(id).addEventListener('click', () => quiet((async () => {
  $('go').disabled = $('go-new').disabled = true;
  try { await saveSettings(); await call('POST', url); if (data.new_since || data.jobs.length) { view = 'fresh'; store('view', view); } $('cv').open = $('wants').open = false; } finally { await load(); }
})()));
$('go-ai').addEventListener('click', () => quiet((async () => { $('go-ai').disabled = true; try { await saveSettings(); await call('POST', '/api/comb'); } finally { $('go-ai').disabled = false; await load(); } })()));
$('stop').addEventListener('click', () => quiet(call('POST', '/api/stop')));
async function upload(file) {
  if (!file) return;
  const f = new FormData(); f.append('file', file);
  $('drop').classList.add('busy');
  $('drop-title').textContent = 'Reading resume…'; $('drop-hint').textContent = 'About half a minute';
  try { await call('POST', '/api/resume', f); $('cv').open = true; }
  finally { $('file').value = ''; $('drop').classList.remove('busy'); resumeShown = null; await load(); drawUsage(); }
}
$('file').addEventListener('change', e => quiet(upload(e.target.files[0])));
addEventListener('dragover', e => { e.preventDefault(); $('drop').classList.add('over'); });
addEventListener('dragleave', () => $('drop').classList.remove('over'));
addEventListener('drop', e => { e.preventDefault(); $('drop').classList.remove('over'); if (!data?.run.running) quiet(upload(e.dataTransfer.files[0])); });
async function drawUsage(fresh) {
  let u;
  try { u = await (await fetch('/api/usage' + (fresh ? '?fresh=true' : ''))).json(); } catch { return; }
  $('usage').hidden = !Array.isArray(u) || !u.length;
  if ($('usage').hidden) return;
  $('usage').querySelector('div').replaceChildren(...u.map(x => {
    const fill = el('i', { className: x.left < 15 ? 'out' : x.left < 40 ? 'low' : '' }); fill.style.width = x.left + '%';
    return el('div', { className: 'use', title: x.resets ? 'Fills back up ' + x.resets : '' }, el('span', {}, x.name), el('span', { className: 'gauge' }, fill), el('b', {}, x.left + '%'));
  }));
}
setInterval(() => { if (!document.hidden) drawUsage(); }, 120000);
quiet(load()); drawUsage();
const MINE = { first_name: 'First name', last_name: 'Last name', preferred_name: 'Preferred name', email: 'Email', phone_number: 'Phone', address: 'Street address', address_line_2: 'Apartment',
  city: 'City', state: 'State', postal_code: 'ZIP code', country: 'Country', linkedin_url: 'LinkedIn link', portfolio_url: 'Website', github_url: 'GitHub link', current_job_title: 'Current job title',
  authorized_to_work: 'Allowed to work in the US', requires_sponsorship: 'Needs a visa sponsor' };
const YESNO = ['authorized_to_work', 'requires_sponsorship'];
async function drawMine() {
  const mine = await (await call('GET', '/api/details')).json();
  const save = e => { mine[e.target.name] = e.target.value; quiet(call('PUT', '/api/details', mine)); };
  $('my-details').replaceChildren(...Object.entries(MINE).map(([k, name]) => el('label', { className: 'field' }, name, YESNO.includes(k)
    ? el('select', { name: k, onchange: save }, ...['', 'Yes', 'No'].map(v => el('option', { value: v, selected: v === (mine[k] || '') }, v)))
    : el('input', { name: k, value: mine[k] || '', maxLength: 300, onchange: save }))));
}
let addonTimer = null;
function drawAddon() {
  const a = data.addon, ua = navigator.userAgent, page = (ua.includes('Edg/') ? 'edge' : 'chrome') + '://extensions';
  $('addon-panel').hidden = $('me').hidden = !a.here;  // the add-on folder is optional
  if (!a.here) return;
  $('addon-state').textContent = a.on ? 'On ✓' : 'Not set up';
  $('addon-title').textContent = a.on ? 'Ready to fill applications' : 'Three steps, one time';
  $('addon-hint').textContent = !a.on ? (ua.includes('Chrome/') ? 'This turns to On ✓ when it works.' : 'Open this page in Chrome first.')
    : a.file ? 'Open a job application and press Start filling.' : 'Add your resume again so it can be attached.';
  $('addon').hidden = a.on;
  if (!a.on && !addonTimer) addonTimer = setInterval(() => { if ($('addon-panel').open && !document.hidden) quiet(checkAddon()); }, 2000);
  if ($('addon').childElementCount) return;
  const copy = (text, name) => el('button', { title: text, onclick: e => quiet(navigator.clipboard.writeText(text).then(() => { e.target.textContent = 'Copied ✓'; })) }, name);
  $('addon').replaceChildren(
    el('li', {}, copy(page, 'Copy link'), 'Open a new tab, paste it at the top, press Enter'),
    el('li', {}, el('b', {}, 'Developer mode'), 'Turn it on, top right corner'),
    el('li', {}, copy(a.folder, 'Copy folder'), 'Click Load unpacked, paste, press Enter, then Select Folder'));
}
async function checkAddon() {
  const r = await fetch('/api/addon');
  if (!r.ok) return;
  data.addon = await r.json();
  if (data.addon.on) { clearInterval(addonTimer); addonTimer = null; }
  drawAddon();
}
$('icon').addEventListener('click', () => quiet(call('POST', '/api/desktop').then(() => { $('icon').textContent = 'Added ✓'; })));
quiet(drawMine());

// A widget's turn on screen, like TV. Weather: the lead day, then 降水確率 by the hour and the day after, then the
// week, a third of the turn each. News: one headline, still for the whole turn; the next item
// next turn.
import { current, type Day, type News, type Weather, type Widget } from './entry';
import { svg } from './icons';

const NAMES: Record<Day['day'], string> = { today: '今日', tomorrow: '明日', after: '明後日' };
const HOURS = ['0–6時', '6–12時', '12–18時', '18–24時'];
const DOW = '日月火水木金土';

// Sizes in container units: the turn fits whatever box it is drawn in, letterboxed to 16:9
const CSS = `
.ew { position: absolute; inset: 0; container-type: size; display: grid; place-items: center; overflow: hidden; color: #fff;
  background: linear-gradient(160deg, #0a3d91 0%, #1767c9 60%, #2a86e0 100%); font-family: "Hiragino Sans", "Noto Sans JP", system-ui, sans-serif; }
.ew-tv { position: relative; width: min(100cqw, 100cqh * 16 / 9); aspect-ratio: 16 / 9; container-type: inline-size; }
.ew svg { display: block; }
.ew-head { position: absolute; left: 4cqw; top: 3.5cqw; right: 4cqw; display: flex; justify-content: space-between; align-items: baseline; }
.ew-place { font-size: 5cqw; font-weight: 800; letter-spacing: .05em; }
.ew-date { font-size: 3cqw; }
.ew-panel { background: rgba(255,255,255,.96); color: #1b2430; border-radius: 1.6cqw; box-shadow: 0 .6cqw 1.6cqw rgba(0,0,0,.25); }
.ew-hi { color: #e53935; font-weight: 800; }
.ew-lo { color: #1e66d0; font-weight: 800; }
.ew-credit { position: absolute; right: 2.5cqw; bottom: 1.8cqw; font-size: 1.8cqw; text-shadow: 0 0 .5cqw rgba(0,0,0,.6); }
.ew-ttl { font-size: 2.8cqw; font-weight: 800; margin-bottom: 1.5cqw; }
.ew-what { font-size: 5.2cqw; font-weight: 800; margin-bottom: 2cqw; }
.ew-lead { position: absolute; left: 4cqw; right: 4cqw; top: 13cqw; bottom: 6cqw; display: grid; grid-template-columns: 38% 1fr; align-items: center; padding: 0 3cqw; }
.ew-lead svg { width: 24cqw; height: 24cqw; }
.ew-temps { display: flex; gap: 4cqw; font-size: 3cqw; color: #333; align-items: baseline; }
.ew-temps b { font-size: 9cqw; }
.ew-split { position: absolute; left: 4cqw; right: 4cqw; top: 13cqw; bottom: 6cqw; display: grid; grid-template-columns: 1.35fr 1fr; gap: 2.5cqw; }
.ew-split .ew-panel { padding: 2.2cqw 2.4cqw; display: flex; flex-direction: column; }
.ew-pops { flex: 1; min-height: 0; display: grid; grid-template-columns: repeat(4, 1fr); gap: 1.2cqw; align-items: end; }
.ew-pop { text-align: center; display: flex; flex-direction: column; justify-content: flex-end; height: 100%; }
.ew-bar { background: #2d7ff9; border-radius: .6cqw .6cqw 0 0; margin: 0 1.2cqw; }
.ew-pct { font-size: 3.2cqw; font-weight: 800; margin-bottom: .6cqw; min-height: 1.2em; }
.ew-hr { font-size: 2cqw; color: #3a3a3a; margin-top: .8cqw; border-top: 1px solid #ccc; padding-top: .6cqw; }
.ew-next { align-items: center; text-align: center; justify-content: center; }
.ew-next svg { width: 15cqw; height: 15cqw; margin: 0 auto; }
.ew-next .ew-what { font-size: 3cqw; margin: .8cqw 0; }
.ew-next .ew-t { font-size: 4.2cqw; }
.ew-week { position: absolute; left: 4cqw; right: 4cqw; top: 13cqw; bottom: 6cqw; display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; overflow: hidden; }
.ew-day { text-align: center; padding: 1.6cqw 0; display: flex; flex-direction: column; align-items: center; justify-content: space-between; }
.ew-day + .ew-day { border-left: 1px solid #e3e7ec; }
.ew-d { font-size: 2.8cqw; font-weight: 800; }
.ew-n { font-size: 1.8cqw; color: #3a3a3a; }
.ew-day svg { width: 9cqw; height: 9cqw; }
.ew-p { font-size: 2.1cqw; color: #1e66d0; font-weight: 700; min-height: 1.2em; }
.ew-day .ew-t span { display: block; font-size: 2.6cqw; line-height: 1.25; min-height: 1.25em; }
.ew-sat .ew-d { color: #1e66d0; } .ew-sun .ew-d { color: #e53935; }
.ew-wkend { background: #fff7d6; }
.ew-story { position: absolute; left: 4cqw; right: 4cqw; top: 12cqw; bottom: 5.5cqw; padding: 3cqw 4cqw; display: flex; flex-direction: column; justify-content: center; overflow: hidden; }
/* The headline alone: 3 lines fit the panel; flex: none, so the clamp cuts whole lines, never half of one */
.ew-story h3 { flex: none; margin: 0; font-size: 6cqw; font-weight: 800; line-height: 1.3; padding-left: 2.5cqw; border-left: 1.1cqw solid #e53935;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
`;

const esc = (s: string) => s.replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`);
const at = (date: string) => new Date(`${date}T00:00:00Z`);
const dayOf = (date: string) => `${at(date).getUTCDate()}日（${DOW[at(date).getUTCDay()]}）`;
const deg = (n: number | null, kind: 'hi' | 'lo') => (n === null ? '' : `<span class="ew-${kind}">${n}</span>℃`);
const title = (d: Day) => `${NAMES[d.day]} ${dayOf(d.date)}`;

function segments(w: Weather): string[] {
  const f = w.forecast, l = f.lead, n = f.next;
  const d = at(f.date);
  const head = (what: string) => `<div class="ew-head"><span class="ew-place">${esc(w.place)}${what}</span>`
    + `<span class="ew-date">${d.getUTCMonth() + 1}月${dayOf(f.date)}</span></div>`;
  const temp = (label: string, n: number | null, kind: 'hi' | 'lo') => `<span>${n === null ? '' : `${label} <b class="ew-${kind}">${n}</b>℃`}</span>`;
  const lead = `<div class="ew-lead ew-panel">${svg(l.code)}<div><div class="ew-ttl">${title(l)}</div><div class="ew-what">${esc(l.words)}</div>`
    + `<div class="ew-temps">${temp('最高', l.high, 'hi')}${temp('最低', l.low, 'lo')}</div></div></div>`;
  const pops = f.pops.map((p, i) => `<div class="ew-pop"><div class="ew-pct">${p === null ? '' : `${p}%`}</div>`
    + `<div class="ew-bar" style="height:${p ?? 0}%"></div><div class="ew-hr">${HOURS[i] ?? ''}</div></div>`).join('');
  const next = n ? `<div class="ew-ttl">${title(n)}</div>${svg(n.code)}<div class="ew-what">${esc(n.words)}</div>`
    + `<div class="ew-t">${[deg(n.high, 'hi'), deg(n.low, 'lo')].filter(Boolean).join(' / ')}</div>` : '';
  const split = `<div class="ew-split"><div class="ew-panel"><div class="ew-ttl">${NAMES[l.day]}の降水確率</div><div class="ew-pops">${pops}</div></div>`
    + `<div class="ew-panel ew-next">${next}</div></div>`;
  const week = f.week.map(x => {
    const dow = at(x.date).getUTCDay();
    const end = dow === 6 ? ' ew-sat ew-wkend' : dow === 0 ? ' ew-sun ew-wkend' : '';
    return `<div class="ew-day${end}"><div><div class="ew-d">${DOW[dow]}</div><div class="ew-n">${at(x.date).getUTCDate()}</div></div>${svg(x.code)}`
      + `<div class="ew-p">${x.pop === null ? '' : `${x.pop}%`}</div><div class="ew-t"><span class="ew-hi">${x.high ?? ''}</span><span class="ew-lo">${x.low ?? ''}</span></div></div>`;
  }).join('');
  return [head('の天気') + lead, head('の天気') + split, `${head('の週間天気')}<div class="ew-week ew-panel">${week}</div>`];
}

let told = 0; // news items shown so far: each turn shows the next

/** M月D日 H:MM at `ms`, on the clock of `zone` (the slot's). */
function clock(zone: string, ms: number): string {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
    timeZone: zone, month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(ms).map(x => [x.type, x.value]));
  return `${p.month}月${p.day}日 ${Number(p.hour)}:${p.minute}`;
}

function story(w: News): string {
  const items = current(w.items, Date.now());
  // ponytail: offline past every item's day, the panel stays empty until the saved list is checked again
  const i = items.length ? items[told++ % items.length] : undefined;
  const when = i ? clock(w.zone, Date.parse(i.at)) : '';
  return `<div class="ew-head"><span class="ew-place">ニュース</span><span class="ew-date">${when}</span></div>`
    + `<div class="ew-story ew-panel">${i ? `<h3>${esc(i.title)}</h3>` : ''}</div>`;
}

/** Draws `w`'s turn into `host` (a positioned box) and raises its play events as a video ad would: attempt, progress
 *  every 5 s, complete at its end; then empties `host` and calls `done`. Returns a stop that takes it down early. */
export function draw(host: HTMLElement, w: Widget, raise: (event: 'attempt' | 'progress' | 'complete', position: number) => void,
  done: () => void, now = () => performance.now()): () => void {
  if (!document.getElementById('promoreel-widget-css')) {
    document.head.append(Object.assign(document.createElement('style'), { id: 'promoreel-widget-css', textContent: CSS }));
  }
  const parts = w.widget === 'weather' ? segments(w) : [story(w)];
  const source = w.widget === 'weather' ? '気象庁' : w.source;
  const root = document.createElement('div');
  root.className = 'ew';
  root.innerHTML = `<div class="ew-tv"><div class="ew-seg">${parts[0]}</div>`
    + `${source ? `<div class="ew-credit">出典：${esc(source)}</div>` : ''}</div>`;
  host.replaceChildren(root);
  const seg = root.querySelector('.ew-seg')!;
  const start = now();
  const pos = () => (now() - start) / 1000;
  const later = (s: number, f: () => void) => setTimeout(f, s * 1000);
  const timers = parts.slice(1).map((p, k) => later((w.seconds * (k + 1)) / parts.length, () => { seg.innerHTML = p; }));
  for (let s = 5; s < w.seconds; s += 5) timers.push(later(s, () => raise('progress', pos())));
  timers.push(later(w.seconds, () => { raise('progress', pos()); raise('complete', pos()); host.replaceChildren(); done(); }));
  raise('attempt', 0);
  return () => { timers.forEach(clearTimeout); host.replaceChildren(); };
}

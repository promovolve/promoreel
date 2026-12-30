// The venue screen page (served by Promoreel at /screen). Unpaired, it shows a code (and a QR) and waits for someone signed in to Promoreel
// to claim it; then it plays its slot's ads in a loop, refetching them on each `changed` Promoreel pushes, at the
// slot's midnight, and every 5 minutes in case a push was lost. The token stays in localStorage and in headers only.
import '../../../../cuelay/src/player/cuelay-video';
import type { Ad } from '../../../../cuelay/src/player/slot';
import { parseScanned, parseScreenState } from './state';
import { newPlayId } from '../../../../cuelay/src/player/play-events';
import { readSse } from './sse';
import { Outbox, record, restart, uploadAll, type LoopState } from './outbox';
import { Clock } from './clock';
import { Files, type FileCache } from './files';
import { forget } from './forget';
import { Periods } from './periods';
import { isWidget, localToday, type Entry } from '../widgets/entry';
import { draw } from '../widgets/draw';
import { Sequence } from '../widgets/sequence';
import { playing } from '../widgets/main';
import { showing, type Message } from './messages';
import { drawBulletins, FULL, STRIP } from './bulletin';
import { MAX_AGE_MS, playable, SavedList, type Kind } from './saved';

// Ads are sized in container units (Safari 16+). Without them an ad's text and pictures break while its video still counts
// as played: nothing here runs, and the page's "too old" message shows.
if (!CSS.supports('width', '1cqw')) throw new Error('this browser is too old for the screen: no container units');
document.getElementById('old')?.remove(); // this browser runs the screen: no "too old" message
const IDLE_MS = 60_000; // Promoreel pings every 25 s: two missed pings and some mean the stream is dead
// ?market= when this page is served apart from Promoreel (Cuelay's dev server); Promoreel's own /screen needs none
const market = (new URLSearchParams(location.search).get('market') ?? location.origin).replace(/\/$/, '');
const KEY = `promoreel-screen-token ${market}`; // per marketplace: one's token is never sent to another
const player = document.querySelector('cuelay-video') as HTMLElement & {
  playlist: Ad[] | undefined; localize: ((ad: Ad) => Promise<Ad>) | undefined; scanned(booking: string, age: number): void;
};
const pairing = document.getElementById('pair') as HTMLElement; // the code, its QR and the message
const code = document.getElementById('code') as HTMLElement;
const qr = document.getElementById('qr') as HTMLElement | null;
const RETRY_MS = 3000; // Promoreel unreachable while asking or waiting: tried again after this
const LIMITED_MS = 60_000; // refused a code (429, too many from this address): asked again after this
const PAUSE_MS = 1000; // between waits: Promoreel holds each one 25 s, this only spares it a wait answered at once
const message = document.getElementById('message') as HTMLOutputElement;
// Promoreel's page words these, in its language; "{name}" is this screen's name
// just paired: where it joined and Disconnect, for JOINED_MS; its slot not approved: that, for as long as it is so
const paired = document.getElementById('paired') as HTMLElement | null;
const JOINED_MS = 60_000;
let joinedAt: ReturnType<typeof setTimeout> | undefined; // set while the just-paired line is up
let waiting = false; // Promoreel's last state: its slot isn't approved
const idle = document.getElementById('idle') as HTMLElement | null; // paired, with nothing to play
const away = document.getElementById('away') as HTMLElement | null; // nothing to play where its address is refused
let refused = false; // Promoreel's last answer was 403: not from this address
let refusedSince = 0; // when the 403s began
// ponytail: counted in memory, so a reload while refused plays the saved ads 5 more minutes
const REFUSED_MS = 5 * 60_000; // refused this long, its saved ads go: the owner doesn't want it playing here
// Which screen this is ("name · ID"), small in a corner for PAIRED_MS: on start and on a touch, never over the
// ads for good. Its owner looks the ID up in Promoreel.
const which = document.getElementById('which') as HTMLElement | null;
const PAIRED_MS = 10_000;
const JUST_PAIRED = 'promoreel-screen-just-paired';
const say = (el: HTMLElement, name: string) => { el.textContent = (el.dataset.text ?? '{name}').replace('{name}', name); };
const log = (line: string) => console.log(`[screen] ${line}`);
document.addEventListener('cuelay', e => log((e as CustomEvent<string>).detail));

const token = {
  get: () => { try { return localStorage.getItem(KEY); } catch { return null; } },
  set: (t: string | null) => { try { if (t) localStorage.setItem(KEY, t); else localStorage.removeItem(KEY); } catch { /* private mode */ } },
};

class NotPaired extends Error {}
class Refused extends Error {}

// Play events wait here, per marketplace like the token, until Promoreel confirms them
const OUTBOX_KEY = `promoreel-screen-outbox ${market}`;
const outbox = new Outbox({
  get: () => { try { return localStorage.getItem(OUTBOX_KEY); } catch { return null; } },
  set: v => { try { localStorage.setItem(OUTBOX_KEY, v); } catch (e) { log(`play events kept in memory only: ${e}`); } },
});

async function call(path: string, signal?: AbortSignal): Promise<Response> {
  const r = await fetch(`${market}${path}`, { headers: { Authorization: `Bearer ${token.get()}` }, cache: 'no-store', signal });
  if (r.status === 401) throw new NotPaired();
  if (r.status === 403) throw new Refused(`${path}: address not allowed`);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r;
}

function timeout(ms: number): AbortSignal {
  if (typeof AbortSignal.timeout === 'function') return AbortSignal.timeout(ms);
  const c = new AbortController();
  setTimeout(() => c.abort(), ms);
  return c.signal;
}

/** POST with the token. Any status but 401 comes back for the caller to judge. */
async function send(path: string, body: unknown): Promise<Response> {
  const r = await fetch(`${market}${path}`, {
    method: 'POST', headers: { Authorization: `Bearer ${token.get()}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(body), cache: 'no-store',
    signal: timeout(30_000), // a request that never settles must not hold the upload slot for good
  });
  if (r.status === 401) throw new NotPaired();
  return r;
}

// Kept per marketplace like the token, so a restart with no network still plays: the last list, its files
// (Cache Storage, where the browser has it), and when this screen had no connection, until Promoreel confirms them.
const kv = (key: string) => ({
  get: () => { try { return localStorage.getItem(key); } catch { return null; } },
  set: (v: string) => { try { localStorage.setItem(key, v); } catch (e) { log(`not kept, ${key}: ${e}`); } },
});
const saved = new SavedList(kv(`promoreel-screen-list ${market}`));
const periods = new Periods(kv(`promoreel-screen-periods ${market}`));
let files: Files | undefined;
if (market === location.origin && 'serviceWorker' in navigator) { // the page itself, for a restart with no network
  navigator.serviceWorker.register('/screen-sw.js', { scope: '/screen' }).catch(e => log(`no service worker: ${e instanceof Error ? e.message : e}`));
}
if (typeof caches !== 'undefined') {
  navigator.storage?.persist?.().then(kept => log(`storage kept for good: ${kept}`)).catch(() => {});
  const opened = caches.open(`promoreel-screen-files ${market}`).catch(() => undefined);
  const cache: FileCache = {
    match: async u => (await opened)?.match(u),
    put: async (u, r) => { const c = await opened; if (!c) throw new Error('no cache'); await c.put(u, r); },
    delete: async u => (await opened)?.delete(u) ?? false,
  };
  files = new Files(cache, kv(`promoreel-screen-files ${market}`), u => fetch(u, { mode: 'cors', credentials: 'omit' }), log);
  const f = files;
  player.localize = ad => f.localize(ad);
}
let saving: Promise<void> = Promise.resolve(); // one save at a time: two quick lists don't fetch a file twice

// Shown while this screen has no connection to Promoreel, so the shop can tell; too small for members to mind.
const notice = document.getElementById('offline') as HTMLElement;

const clock = new Clock();
let offline = false; // the event stream is down
let fallback: Kind | undefined; // what of the saved list plays (Promoreel's latest is all of it); undefined: nothing yet
let flipAt: ReturnType<typeof setTimeout> | undefined;
let entries: Entry[] = [];
let named = ''; // the screen's name, as last shown
let sequence: Sequence | undefined;
let loop: LoopState;
// A loop is one pass over the whole list, widgets too
function recorded(d: { play: string; booking?: string; event: string; position?: number; reason?: string }): void {
  const first = entries[0] && !isWidget(entries[0]) ? entries[0].booking : undefined;
  const key = entries.map(e => (isWidget(e) ? '' : e.booking ?? '')).join(',');
  loop = record(outbox, loop, key, first !== undefined && d.booking === first, d, clock.stamp(), newPlayId);
}
// An ad attempted and not yet mounted has no video to see: it counts as up until its next event, or its length and
// some, should it stop before its first frame
let mounting: { play: string; until: number } | undefined;
document.addEventListener('cuelay-play', e => {
  const d = (e as CustomEvent<{ play: string; booking?: string; index?: number; event: string; position?: number; reason?: string }>).detail;
  if (d.event === 'attempt') {
    const s = player.playlist?.[d.index ?? -1]?.creative.duration ?? 0;
    mounting = { play: d.play, until: performance.now() + (s + 3) * 1000 };
  } else if (d.play === mounting?.play) mounting = undefined;
  // an ad mounting late plays hidden under a widget: not seen, so not recorded, but its error is
  if (d.event === 'error' || !stage.firstChild) recorded(d);
  sequence?.onPlay(d);
});
// Widgets are drawn over the player; their turns are recorded as own content's plays, so their air is counted
const stage = document.body.appendChild(document.createElement('div'));
stage.id = 'stage';

let uploading = false; // one upload at a time: a tick or reconnect that finds one running is skipped
async function upload(): Promise<void> {
  const o = clock.jumped(); // the wall clock was set: what this page recorded is timed again, before it is sent
  if (o !== undefined) { outbox.retime(clock.session, o); periods.retime(clock.session, o); }
  if (uploading || !token.get()) return;
  uploading = true;
  const t = token.get();
  try {
    await uploadAll(outbox, events => send('/screen/plays', { events }), () => token.get() === t, Date.now, log);
    const batch = periods.batch(Date.now());
    if (batch.length && token.get() === t) {
      const r = await send('/screen/offline', { periods: batch });
      if (r.status === 400 || r.status === 413 || r.status === 422) log(`offline periods refused (HTTP ${r.status}), dropped`);
      else if (!r.ok) throw new Error(`/screen/offline: HTTP ${r.status}`);
      periods.confirm(batch.map(p => p.id));
    }
  } finally { uploading = false; }
}
setInterval(() => {
  if (offline) periods.touch(clock.stamp());
  upload().catch(failed);
}, 30_000);

let whichAt: ReturnType<typeof setTimeout> | undefined;
function flash(): void {
  if (!which?.textContent) return;
  which.hidden = false;
  clearTimeout(whichAt);
  whichAt = setTimeout(() => { which.hidden = true; }, PAIRED_MS);
}
for (const e of ['pointermove', 'pointerdown', 'keydown']) document.addEventListener(e, flash);

// The operator's and the owner's messages: over everything with the ads stopped, or in an L beside and under them.
const over = document.getElementById('message-full') as HTMLElement;
const strip = document.getElementById('message-strip') as HTMLElement;
let messages: Message[] = [];
let stopped = false; // a full-screen message is up: no ad plays
let tellAt: ReturnType<typeof setTimeout> | undefined;

/** Shows what is up now, and looks again when the next one ends. True: the ads were stopped and `list` plays again. */
function tell(list = entries, name = named): boolean {
  const now = Date.now(), s = showing(messages, now);
  document.body.classList.toggle('with-strip', !s.full && s.up.length > 0); // before the text is sized: it gives the strip its height
  document.body.classList.toggle('two', s.up.length > 1);
  drawBulletins(over, s.full ? s.up : [], FULL);
  drawBulletins(strip, s.full ? [] : s.up, STRIP);
  clearTimeout(tellAt);
  if (s.next !== undefined) tellAt = setTimeout(() => tell(), Math.min(s.next - now, 2 ** 31 - 1));
  if (s.full === stopped) return false;
  stopped = s.full;
  if (stopped) { // off the page, the player stops its ad at once: one only covered would count as played
    sequence?.stop();
    player.playlist = [];
    player.remove();
    mounting = undefined;
    return false;
  }
  stage.before(player);
  show(list, name);
  return true;
}
window.addEventListener('resize', () => tell());

/** Plays a list: Promoreel's, or what of the saved one may play. Nothing to play: which screen this is. */
function show(list: Entry[], name: string): void {
  sequence?.stop();
  entries = list;
  named = name;
  // the player starts over, idle after the ad it is playing until the list's first run: a loop cut off here is never finished
  restart(player, [], () => { loop = undefined; });
  sequence = new Sequence(list, {
    setPlaylist: ads => { player.playlist = ads; },
    showWidget: (w, done) => {
      const play = newPlayId();
      return draw(stage, w, (event, position) => recorded({ play, event, ...(event === 'progress' ? { position } : {}) }), done);
    },
    // hidden, not taken out of the layout: an ad still running under a widget plays on to its end
    hidePlayer: hidden => { player.style.visibility = hidden ? 'hidden' : ''; },
    playing: () => playing(player) || (mounting !== undefined && performance.now() < mounting.until),
    setTimer: (f, ms) => setTimeout(f, ms),
    clearTimer: t => clearTimeout(t as ReturnType<typeof setTimeout>),
  }, sequence?.last); // fetched again mid-loop, it carries on after what was up
  if (!stopped) sequence.start();
  if (idle) say(idle, name);
  const here = away?.querySelector('small');
  if (here) here.textContent = name;
  blank();
  if (which && which.textContent !== name) { which.textContent = name; flash(); } // started, or another screen
}

/** No list from Promoreel: what of the saved one may play now (its own videos only, once it is out of date). The
 *  list already playing is not started over while it is the same. Looked at again when it runs out, and at
 *  midnight in Tokyo, when yesterday's forecasts stop. */
function fallBack(): void {
  const s = saved.get();
  const now = Date.now();
  const p = playable(s, now);
  if (p.kind !== fallback || p.ads.length !== entries.length) show(p.ads, s?.name ?? ''); // fewer: a widget dropped
  fallback = p.kind;
  if (offline) periods.begin(p.kind, clock.stamp(), newPlayId);
  clearTimeout(flipAt);
  const midnight = Date.parse(`${localToday(now)}T00:00:00+09:00`) + 86_400_000;
  const next = Math.min(p.kind === 'saved' && s ? s.until : Infinity, midnight, s ? s.at + MAX_AGE_MS : Infinity);
  if (p.kind !== 'none') flipAt = setTimeout(fallBack, Math.min(next - now + 1000, 2 ** 31 - 1));
  log(`playing ${p.kind === 'saved' ? 'the saved list' : p.kind === 'own' ? 'own videos only' : 'nothing'} (${p.ads.length} ad(s))`);
}

let refetchAt: ReturnType<typeof setTimeout> | undefined;
const ASK_MS = 5 * 60_000; // a `changed` can be lost on its way: this long without one, it asks
let last: Promise<unknown> = Promise.resolve();
/** Plays Promoreel's list as it is now. `keep`: one that hasn't changed plays on, not started over. One at a time:
 *  asked twice at once on the day its token is renewed, the screen could keep the one that no longer works. */
function refresh(keep = false): Promise<void> {
  const mine = last.then(() => fetchList(keep));
  last = mine.catch(() => {});
  return mine;
}
async function fetchList(keep: boolean): Promise<void> {
  const state = parseScreenState(await (await call('/screen/state', timeout(30_000))).json());
  if (!token.get()) return; // Disconnect was pressed while this was asked: it is a new screen now
  if (state.token) token.set(state.token); // the old one works until this one is used
  for (const why of state.skipped) log(`ad skipped: ${why}`);
  waiting = !!state.waiting;
  const at = Date.now();
  messages = state.messages.map(({ seconds, ...m }) => ({ ...m, until: at + seconds * 1000 }));
  const same = keep && state.name === named && JSON.stringify(state.ads) === JSON.stringify(entries);
  if (!tell(state.ads, state.name)) { if (same) blank(); else show(state.ads, state.name); } // first: no ad starts under a message
  if (state.waiting) {
    clearTimeout(joinedAt); // it stays up until the slot is decided
    joinedAt = undefined;
    offer(((state.waiting === 'pending' ? paired?.dataset.waiting : paired?.dataset.rejected) ?? '{slot}').replace('{slot}', () => state.slotName)); // a function: a "$" in the name is not a pattern
  } else if (paired && !joinedAt) paired.hidden = true;
  fallback = 'saved';
  clearTimeout(flipAt);
  saved.put({ ads: state.ads, at, until: at + state.seconds * 1000, name: state.name, messages });
  if (files) { const f = files, list = state.ads.filter((e): e is Ad => !isWidget(e)); saving = saving.then(() => f.save(list, at)).catch(e => log(`saving failed: ${e}`)); }
  // the QR encoder is loaded only when an ad draws one: loaded now, the service worker keeps it for offline
  if (state.ads.some(a => !isWidget(a) && a.creative.layers.some(l => l.content.kind === 'qr'))) import('../../../../cuelay/src/qr/main').catch(() => {});
  log(`${state.ads.length} ad(s) until ${state.until}`);
  clearTimeout(refetchAt);
  const wait = (state.seconds + 1) * 1000; // just past the slot's midnight, counted down: this clock may be off
  refetchAt = setTimeout(() => refresh(wait > ASK_MS).catch(lost), Math.min(wait, ASK_MS));
}

/** Nothing to play: which screen this is, or, refused, why it is blank. */
function blank(): void {
  const none = entries.length === 0 && !!token.get();
  if (idle) idle.hidden = !none || refused || waiting; // waiting: #paired says why
  if (away) away.hidden = !none || !refused;
}

/** Reads /screen/events until it ends or goes silent; a failed state fetch keeps the last list. */
async function listen(): Promise<void> {
  const r = await call('/screen/events');
  if (refused) { refused = false; blank(); }
  if (offline) { offline = false; notice.hidden = true; periods.end(clock.stamp()); }
  upload().catch(failed);
  await readSse(r.body!, IDLE_MS, async (name, data) => {
    if (name === 'changed') await refresh().catch(lost);
    else if (name === 'scanned') scanned(data);
  });
}

/** A member scanned this screen's QR code: the ad answers, if it is still the one playing. */
function scanned(data: string): void {
  try {
    const { booking, age } = parseScanned(data);
    log(`scanned ${booking}, ${age} s ago`);
    player.scanned(booking, age);
  } catch (e) {
    log(`bad scanned event: ${e instanceof Error ? e.message : e}`);
  }
}

function failed(e: unknown): void {
  if (e instanceof NotPaired) return unpair();
  log(`error: ${e instanceof Error ? e.message : e}`);
}

/** No list from Promoreel: the saved one, as far as it may still play, and online another try in 30 s. */
function lost(e: unknown): void {
  failed(e);
  if (e instanceof NotPaired || !token.get()) return;
  fallBack();
  if (!offline) { clearTimeout(refetchAt); refetchAt = setTimeout(() => refresh(true).catch(lost), 30_000); }
}

/** The connection is gone: 「オフライン」 shows, and the time without it is recorded with what plays meanwhile. */
function cutOff(): void {
  if (offline || !token.get()) return;
  offline = true;
  notice.hidden = false;
  fallBack();
}

/** Refused for REFUSED_MS: its saved ads and their files go, so it stops playing; still paired, its name stays. */
function drop(): void {
  const s = saved.get();
  if (!s?.ads.length && !messages.length) return;
  log('refused for 5 min: saved ads and messages dropped');
  if (s) saved.put({ ...s, ads: [], messages: [] });
  messages = [];
  tell();
  void files?.clear();
  fallBack();
}

/** Shows `text` with Disconnect, over whatever plays. */
function offer(text: string): void {
  if (!paired) return;
  paired.querySelector('span')!.textContent = text;
  paired.hidden = false;
  const button = paired.querySelector('button')!;
  // told with the token it still has, and not waited for: removed already, or offline, it forgets all the same
  button.onclick = () => { send('/screen/unpair', {}).catch(() => {}); unpair(); };
  button.focus(); // a TV has only a remote: Enter presses it
}

function unpair(): void {
  token.set(null);
  outbox.clear();
  void forget({ saved, files, periods });
  offline = false;
  fallback = undefined;
  clearTimeout(flipAt);
  notice.hidden = true;
  messages = [];
  if (!tell([], '')) show([], '');
  clearTimeout(refetchAt);
  waiting = false;
  if (idle) idle.hidden = true;
  if (paired) paired.hidden = true;
  if (which) { which.textContent = ''; which.hidden = true; }
  void ask();
}

async function run(): Promise<void> {
  for (let backoff = 1; token.get(); backoff = Math.min(backoff * 2, 30)) {
    try {
      await listen();
      backoff = 1; // it was up: start over gently
    } catch (e) {
      if (e instanceof NotPaired) return unpair();
      log(`stream lost: ${e instanceof Error ? e.message : e}`);
      if (refused !== e instanceof Refused) { refused = e instanceof Refused; refusedSince = Date.now(); blank(); }
    }
    cutOff();
    if (refused && Date.now() - refusedSince >= REFUSED_MS) drop();
    log(`reconnecting in ${backoff} s`);
    await new Promise(done => setTimeout(done, backoff * 1000));
  }
}

const sleep = (ms: number) => new Promise(done => setTimeout(done, ms));

/** No token: shows a code, and a QR that opens Promoreel's page to claim it, and waits until it is claimed. A code
 *  that ran out is replaced; claimed, the screen starts over as the screen it was claimed for. */
let asking = false;
async function ask(): Promise<void> {
  if (asking) return;
  asking = true;
  pairing.hidden = false;
  let held: { code: string; secret: string } | undefined;
  while (!token.get()) {
    try {
      if (!held) {
        const r = await fetch(`${market}/screen/pair`, { method: 'POST', cache: 'no-store' });
        if (r.status === 429) { message.value = `Could not reach ${market}: HTTP 429`; await sleep(LIMITED_MS); continue; }
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const { code: c, secret } = await r.json() as { code: string; secret: string };
        held = { code: c, secret };
        code.textContent = c;
        if (qr) {
          qr.replaceChildren();
          const { renderQr } = await import('../../../../cuelay/src/qr/draw');
          renderQr(qr, `${market}/pair?code=${encodeURIComponent(c)}`, '#000000', '#ffffff', c);
        }
      }
      const r = await fetch(`${market}/screen/pair/wait`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(held), cache: 'no-store',
      });
      message.value = '';
      if (r.status === 410) { held = undefined; await sleep(PAUSE_MS); continue; } // ran out: a new code, never in a tight loop
      if (r.status === 202) { await sleep(PAUSE_MS); continue; }
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const body = await r.json();
      outbox.clear(); // nothing of the screen this was goes with the new one
      await forget({ saved, files, periods });
      token.set(body.token);
      // start over as the new screen: a screen paired before still holds its stream open
      try { sessionStorage.setItem(JUST_PAIRED, JSON.stringify({ org: String(body.org ?? ''), slot: String(body.slot_name ?? '') })); } catch { /* private mode */ }
      location.reload();
      return;
    } catch (err) {
      message.value = `Could not reach ${market}: ${err instanceof Error ? err.message : err}`;
      await sleep(RETRY_MS);
    }
  }
}

let just: { org: string; slot: string } | null = null;
try { const j = sessionStorage.getItem(JUST_PAIRED); sessionStorage.removeItem(JUST_PAIRED); just = JSON.parse(j ?? 'null'); } catch { /* private mode */ }
if (paired && just) {
  offer((paired.dataset.text ?? '{org} · {slot}').replace('{org}', just.org).replace('{slot}', just.slot));
  joinedAt = setTimeout(() => { joinedAt = undefined; paired.hidden = true; }, JOINED_MS);
}
if (token.get()) {
  periods.reopen(); // a period a power cut left open ends where it was last seen
  const s = saved.get();
  if (s && s.at <= Date.now()) messages = s.messages ?? []; // a clock that was reset can't tell when they end
  tell();
  if (s) fallBack(); // before the network answers, or with none
  void run();
}
else void ask();

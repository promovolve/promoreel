// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
// The screen page as a whole, loaded fresh per test against a fake Promoreel.
import { fixture } from '../../../../cuelay/src/creative/fixture';
import { widget } from '../widgets/fixture';
import { playing } from '../widgets/main';

const M = 'https://m.example';
type Route = (url: string, init?: RequestInit) => Promise<Response>;

/** A stream that sends `text` and then stays open, as Promoreel's event stream does. */
function stream(text = ''): Response {
  return new Response(new ReadableStream({ start(c) { if (text) c.enqueue(new TextEncoder().encode(text)); } }));
}
const state = () => Response.json({ ads: [], until: '2026-12-08T00:00:00+09:00', seconds: 3600, name: 'Till 1' });

function memory(): Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> {
  const m = new Map<string, string>();
  return { getItem: k => m.get(k) ?? null, setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); } };
}

const KINDS = ['danger', 'caution', 'info'].map(k =>
  `<template id="bulletin-${k}"><article class="bulletin ${k}"><div class="top-line"><b>${k}</b><small data-operator="Operator"></small></div><p class="words"></p></article></template>`).join('');

async function load(route: Route): Promise<void> {
  (window as unknown as { happyDOM: { setURL(u: string): void } }).happyDOM.setURL(`http://localhost/screen?market=${M}`);
  document.body.innerHTML = `<section id="pair" hidden><p id="code"></p><div id="qr"></div><output id="message"></output></section>
    <p id="idle" data-text="{name}" hidden></p><section id="away" hidden><small></small></section><p id="which" hidden></p><p id="offline" hidden></p>
    <section id="message-full" hidden></section><section id="message-strip" class="low" hidden></section>${KINDS}
    <p id="paired" hidden data-text="Connected to {org} · {slot}." data-waiting="{slot} · Waiting for the operator's approval" data-rejected="{slot} · Not approved"><span></span> <button>Disconnect</button></p>
    <cuelay-video></cuelay-video>`;
  vi.stubGlobal('fetch', vi.fn(route));
  vi.stubGlobal('caches', undefined); // no Cache Storage: these tests are about the list, the dot and periods
  vi.resetModules();
  await import('./screen');
  await vi.advanceTimersByTimeAsync(0);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
  // Node's own web storage is off and shadows happy-dom's: one in memory, as a browser's
  for (const name of ['localStorage', 'sessionStorage']) vi.stubGlobal(name, memory());
  localStorage.setItem(`promoreel-screen-token ${M}`, 'T');
});
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals(); });

test('an offline restart with an out-of-date list of advertiser ads only shows the screen’s name, not black', async () => {
  const booked = { videoUrl: 'https://cdn.example/v.mp4', creative: fixture(), adParameters: '{}', booking: 'b1' };
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [booked], at: Date.now() - 2, until: Date.now() - 1, name: 'Till 1' }));
  await load(async () => { throw new TypeError('offline'); });
  await vi.advanceTimersByTimeAsync(2000);
  expect(document.getElementById('idle')!.hidden).toBe(false);
  expect(document.getElementById('idle')!.textContent).toBe('Till 1');
  expect(document.getElementById('pair')!.hidden).toBe(true); // paired: its name, no code
});

test('refused where it is with nothing to play, it says why; allowed again, the notice goes', async () => {
  const booked = { videoUrl: 'https://cdn.example/v.mp4', creative: fixture(), adParameters: '{}', booking: 'b1' };
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [booked], at: 0, until: 1, name: 'Till 1' }));
  let allowed = false;
  await load(async url => {
    if (!allowed) return new Response('{"error":"address not allowed"}', { status: 403 });
    return url.endsWith('/screen/events') ? stream() : state();
  });
  await vi.advanceTimersByTimeAsync(2000);
  const away = document.getElementById('away')!;
  expect([away.hidden, away.querySelector('small')!.textContent]).toEqual([false, 'Till 1']);
  expect(document.getElementById('idle')!.hidden).toBe(true);
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBe('T'); // still paired: it comes back
  allowed = true;
  await vi.advanceTimersByTimeAsync(60_000);
  expect([away.hidden, document.getElementById('idle')!.hidden]).toEqual([true, false]);
});

test('refused for 5 minutes, it drops its ads and says why; still paired, its name kept', async () => {
  const booked = { videoUrl: 'https://cdn.example/v.mp4', creative: fixture(), adParameters: '{}', booking: 'b1' };
  const now = Date.now();
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [booked], at: now, until: now + 86_400_000, name: 'Till 1' }));
  await load(async () => new Response('{"error":"address not allowed"}', { status: 403 }));
  const away = document.getElementById('away')!;
  await vi.advanceTimersByTimeAsync(4 * 60_000);
  expect(away.hidden).toBe(true); // still plays its list
  await vi.advanceTimersByTimeAsync(90_000);
  expect([away.hidden, away.querySelector('small')!.textContent]).toEqual([false, 'Till 1']);
  expect(JSON.parse(localStorage.getItem(`promoreel-screen-list ${M}`)!).ads).toEqual([]);
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBe('T');
});

test('a clock set just before reconnecting re-times the offline period before it is sent', async () => {
  vi.setSystemTime(new Date('2000-01-01T00:00:00Z')); // a Fire TV after a power cut
  let up = false;
  const sent: { start_age: number }[] = [];
  await load(async (url, init) => {
    if (!up) throw new TypeError('offline');
    if (url.endsWith('/screen/events')) return stream();
    if (url.endsWith('/screen/offline')) { sent.push(...JSON.parse(String(init!.body)).periods); return Response.json({ accepted: 1 }); }
    return Response.json({ accepted: 0 });
  });
  vi.setSystemTime(new Date('2026-12-07T03:00:00Z')); // online again: the clock is set
  up = true;
  await vi.advanceTimersByTimeAsync(1000); // the reconnect, before any 30 s tick
  expect(sent).toHaveLength(1);
  expect(sent[0].start_age).toBeLessThan(60);
});

test('a failed list fetch while online is tried again', async () => {
  let calls = 0;
  await load(async url => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\n');
    if (url.endsWith('/screen/state')) return ++calls === 1 ? new Response('', { status: 500 }) : state();
    return Response.json({ accepted: 0 });
  });
  expect(calls).toBe(1);
  await vi.advanceTimersByTimeAsync(30_000);
  expect(calls).toBe(2);
});

test('a restart whose first connection hangs still stops advertiser ads when their hours end', async () => {
  const booked = { videoUrl: 'https://cdn.example/v.mp4', creative: fixture(), adParameters: '{}', booking: 'b1' };
  const now = Date.now();
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [booked], at: now, until: now + 5000, name: 'Till 1' }));
  await load(() => new Promise<Response>(() => {})); // a network that neither answers nor fails
  expect(document.getElementById('idle')!.hidden).toBe(true);
  await vi.advanceTimersByTimeAsync(7000);
  expect(document.getElementById('idle')!.hidden).toBe(false);
});

/** A fake Promoreel for an unpaired screen: each ask gives the next code; a wait is answered once `claimed`. */
function asking(codes: string[], claimed: () => boolean, gone = () => false): Route {
  return async (url, init) => {
    if (url.endsWith('/screen/pair')) { const code = codes.shift()!; return Response.json({ code, secret: `S${code}`, seconds: 900 }); }
    if (url.endsWith('/screen/pair/wait')) {
      expect(JSON.parse(String(init?.body))).toHaveProperty('secret');
      if (gone()) return Response.json({ error: 'expired' }, { status: 410 });
      return claimed() ? Response.json({ token: 'U', name: 'Till 2 · ABCD', org: 'Mart', slot_name: 'Checkout' }) : Response.json({ waiting: true }, { status: 202 });
    }
    throw new TypeError('offline');
  };
}

test('an unpaired screen shows a code and its QR, waits, and keeps nothing of a screen it was once claimed', async () => {
  localStorage.removeItem(`promoreel-screen-token ${M}`);
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [], at: 0, until: 1, name: 'Till 1' }));
  localStorage.setItem(`promoreel-screen-outbox ${M}`, JSON.stringify([{ event: 'start', at: 0 }]));
  let claimed = false;
  await load(asking(['ABCD-EFGH'], () => claimed));
  const reload = vi.spyOn(location, 'reload').mockImplementation(() => {});
  expect(document.getElementById('pair')!.hidden).toBe(false);
  expect(document.getElementById('code')!.textContent).toBe('ABCD-EFGH');
  await vi.waitFor(() => expect(document.querySelector('#qr svg')).not.toBeNull()); // for a phone to claim it with
  await vi.advanceTimersByTimeAsync(5000);
  expect(reload).not.toHaveBeenCalled(); // still waiting
  claimed = true;
  await vi.advanceTimersByTimeAsync(1000);
  expect(reload).toHaveBeenCalled();
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBe('U');
  expect(JSON.parse(sessionStorage.getItem('promoreel-screen-just-paired')!)).toEqual({ org: 'Mart', slot: 'Checkout' }); // said after the reload
  expect(JSON.parse(localStorage.getItem(`promoreel-screen-list ${M}`)!)).toBeNull();
  expect(JSON.parse(localStorage.getItem(`promoreel-screen-outbox ${M}`)!)).toEqual([]);
});

test('a code that ran out is replaced by a new one', async () => {
  localStorage.removeItem(`promoreel-screen-token ${M}`);
  let gone = true;
  await load(asking(['ABCD-EFGH', 'WXYZ-2345'], () => false, () => { const g = gone; gone = false; return g; }));
  expect(document.getElementById('code')!.textContent).toBe('ABCD-EFGH'); // a pause first: never a tight loop
  await vi.advanceTimersByTimeAsync(1000);
  expect(document.getElementById('code')!.textContent).toBe('WXYZ-2345');
});

test('a removed screen forgets its token and shows a code', async () => {
  await load(async url => {
    if (url.endsWith('/screen/events')) return new Response('{"error":"not paired"}', { status: 401 });
    return asking(['ABCD-EFGH'], () => false)(url, { body: '{"secret":"x"}' });
  });
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBeNull();
  expect(document.getElementById('pair')!.hidden).toBe(false);
  expect(document.getElementById('code')!.textContent).toBe('ABCD-EFGH');
});

test('which screen this is shows in a corner for 10 s on start and on a touch, never for good', async () => {
  await load(async url => (url.endsWith('/screen/events') ? stream('event: changed\ndata: \n\n') : state()));
  const which = document.getElementById('which')!;
  expect([which.textContent, which.hidden]).toEqual(['Till 1', false]);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(which.hidden).toBe(true);
  document.dispatchEvent(new Event('pointermove'));
  expect(which.hidden).toBe(false);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(which.hidden).toBe(true);
});

test('a widget is drawn over the player and its turn is recorded as own content’s plays', async () => {
  const sent: { booking?: string; event: string }[] = [];
  await load(async (url, init) => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\n');
    if (url.endsWith('/screen/state')) return Response.json({ ads: [widget(new Date().toISOString().slice(0, 10))], until: '', seconds: 3600, name: 'Till 1' });
    if (url.endsWith('/screen/plays')) sent.push(...JSON.parse(String(init!.body)).events);
    return Response.json({ accepted: 0 });
  });
  expect(document.querySelector('.ew-place')!.textContent).toBe('東京都の天気');
  expect(document.querySelector<HTMLElement>('cuelay-video')!.style.visibility).toBe('hidden');
  await vi.advanceTimersByTimeAsync(60_000); // the turn, then the next upload
  expect(sent.slice(0, 8).map(e => e.event)).toEqual(['attempt', 'progress', 'progress', 'progress', 'progress', 'progress', 'progress', 'complete']);
  expect(sent.every(e => e.booking === undefined)).toBe(true);
});

test('a list fetched again mid-loop carries on, so its first ad is not played more than the others', async () => {
  let push!: () => void;
  const day = new Date().toISOString().slice(0, 10);
  const booked = (booking: string) => ({ video: `https://cdn.example/${booking}.mp4`, clickThrough: null, adParameters: '{}', creative: fixture(), booking });
  await load(async url => {
    if (url.endsWith('/screen/events')) return new Response(new ReadableStream({ start(c) { push = () => c.enqueue(new TextEncoder().encode('event: changed\ndata: \n\n')); push(); } }));
    if (url.endsWith('/screen/state')) return Response.json({ ads: [booked('a'), widget(day), booked('b'), widget(day)], until: '', seconds: 3600, name: 'Till 1' });
    return Response.json({ accepted: 0 });
  });
  const player = document.querySelector<HTMLElement>('cuelay-video')!;
  const started: (string | undefined)[] = [];
  player.addEventListener('cuelay-play', e => { const d = (e as CustomEvent<{ event: string; booking?: string }>).detail; if (d.event === 'attempt') started.push(d.booking); });
  await vi.advanceTimersByTimeAsync(0);
  player.shadowRoot!.querySelector('video')!.dispatchEvent(new Event('error')); // `a`, up since the list came, is over
  await vi.advanceTimersByTimeAsync(2000);
  expect(document.querySelector('.ew')).not.toBeNull(); // the widget after it
  push();
  await vi.advanceTimersByTimeAsync(0);
  expect(started).toEqual(['b']);
});

/** The screen online with ads of `now()`; `push` is Promoreel's `changed`. Counts the times it asked. */
async function listed(now: () => string[], answer: (r: Response, signal?: AbortSignal | null) => Promise<Response> = async r => r) {
  let push!: () => void, asked = 0;
  await load(async (url, init) => {
    if (url.endsWith('/screen/events')) return new Response(new ReadableStream({ start(c) {
      const write = (t: string) => c.enqueue(new TextEncoder().encode(t));
      setInterval(() => write(': ping\n\n'), 25_000);
      push = () => write('event: changed\ndata: {}\n\n');
      push();
    } }));
    if (url.endsWith('/screen/state')) {
      asked++;
      return answer(Response.json({ ads: now().map(booking => ({ video: `https://cdn.example/${booking}.mp4`, clickThrough: null, adParameters: '{}', creative: fixture(), booking })), until: '', seconds: 36_000, name: 'Till 1' }), init?.signal);
    }
    return Response.json({ accepted: 0 });
  });
  await vi.advanceTimersByTimeAsync(10);
  const player = document.querySelector('cuelay-video') as HTMLElement & { playlist?: { booking?: string }[] };
  return { push: async () => { push(); await vi.advanceTimersByTimeAsync(10); }, asked: () => asked, list: () => player.playlist, bookings: () => player.playlist?.map(a => a.booking) };
}

test('a change it was never told of plays within 5 minutes', async () => {
  let ads = ['a'];
  const s = await listed(() => ads);
  ads = ['a', 'b'];
  await vi.advanceTimersByTimeAsync(4 * 60_000);
  expect([s.bookings(), s.asked()]).toEqual([['a'], 1]);
  await vi.advanceTimersByTimeAsync(60_000);
  expect([s.bookings(), s.asked()]).toEqual([['a', 'b'], 2]);
});

test('asked every 5 minutes with nothing changed, the list playing is not started over', async () => {
  const s = await listed(() => ['a', 'b']);
  const playing = s.list();
  await vi.advanceTimersByTimeAsync(16 * 60_000);
  expect(s.asked()).toBe(4);
  expect(s.list()).toBe(playing);
});

test('told of a change while it is asking, it asks again after that answer: two at once could each renew its token, and it keep the dead one', async () => {
  let ads = ['a'], held: (() => void) | undefined, hold = false;
  const s = await listed(() => ads, r => (hold ? new Promise(done => { held = () => done(r); }) : Promise.resolve(r)));
  hold = true;
  ads = ['old'];
  await vi.advanceTimersByTimeAsync(5 * 60_000); // asked on its own, answered late
  hold = false;
  ads = ['new'];
  await s.push();
  expect(s.asked()).toBe(2);
  held!();
  await vi.advanceTimersByTimeAsync(10);
  expect([s.asked(), s.bookings()]).toEqual([3, ['new']]);
});

test('asking in vain, it asks again without starting the list over', async () => {
  let down = false;
  const s = await listed(() => ['a', 'b'], async r => (down ? new Response('', { status: 500 }) : r));
  const playing = s.list();
  down = true;
  await vi.advanceTimersByTimeAsync(5 * 60_000);
  down = false;
  await vi.advanceTimersByTimeAsync(30_000);
  expect(s.asked()).toBe(3);
  expect(s.list()).toBe(playing);
});

test('an answer that never comes is given up on, and it asks again', async () => {
  vi.stubGlobal('AbortSignal', class { static timeout = undefined; }); // the page's own timer, which this clock moves
  let ads = ['a'], hang = false;
  const s = await listed(() => ads, (r, signal) => (hang ? new Promise((_, no) => signal?.addEventListener('abort', () => no(new Error('aborted')))) : Promise.resolve(r)));
  hang = true;
  await vi.advanceTimersByTimeAsync(5 * 60_000);
  hang = false;
  ads = ['b'];
  await vi.advanceTimersByTimeAsync(61_000);
  expect(s.bookings()).toEqual(['b']);
});

/** A screen whose list is answered when the test says, after an ad's attempt that has not mounted yet. */
async function attemptedThenWidget(): Promise<HTMLElement> {
  vi.useRealTimers();
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'] });
  let answer!: (r: Response) => void;
  await load(async url => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\n');
    if (url.endsWith('/screen/state')) return new Promise<Response>(r => { answer = r; });
    return Response.json({ accepted: 0 });
  });
  const player = document.querySelector<HTMLElement>('cuelay-video')!;
  player.dispatchEvent(new CustomEvent('cuelay-play', { detail: { play: 'p1', index: 0, event: 'attempt' }, bubbles: true }));
  answer(Response.json({ ads: [widget(new Date().toISOString().slice(0, 10))], until: '', seconds: 3600, name: 'Till 1' }));
  await vi.advanceTimersByTimeAsync(1000);
  expect(document.querySelector('.ew')).toBeNull();
  return player;
}

test('a widget waits for an ad that has attempted but not yet mounted', async () => {
  const player = await attemptedThenWidget();
  player.dispatchEvent(new CustomEvent('cuelay-play', { detail: { play: 'p1', index: 0, event: 'error' }, bubbles: true }));
  await vi.advanceTimersByTimeAsync(1000);
  expect(document.querySelector('.ew')).not.toBeNull();
});

test('an ad that never mounts holds a widget back only for its length and some', async () => {
  await attemptedThenWidget(); // no list in the player: a length of 0, so 3 s
  await vi.advanceTimersByTimeAsync(3000);
  expect(document.querySelector('.ew')).not.toBeNull();
});

test('an extended ad keeps the widget waiting until it ends', () => {
  const p = document.createElement('div');
  const box = p.attachShadow({ mode: 'open' }).appendChild(document.createElement('div'));
  Object.defineProperty(box.appendChild(document.createElement('video')), 'ended', { value: true }); // over, its overlay still up
  expect(playing(p)).toBe(true);
  box.remove(); // Cuelay takes the ad down
  expect(playing(p)).toBe(false);
});

test('an ad’s events while a widget is up are not recorded, only its error', async () => {
  const sent: { play: string; event: string }[] = [];
  await load(async (url, init) => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\n');
    if (url.endsWith('/screen/state')) return Response.json({ ads: [widget(new Date().toISOString().slice(0, 10))], until: '', seconds: 3600, name: 'Till 1' });
    if (url.endsWith('/screen/plays')) sent.push(...JSON.parse(String(init!.body)).events);
    return Response.json({ accepted: 0 });
  });
  expect(document.querySelector('.ew')).not.toBeNull();
  const player = document.querySelector<HTMLElement>('cuelay-video')!;
  for (const event of ['attempt', 'progress', 'error']) { // a paid ad mounting late, hidden under the widget
    player.dispatchEvent(new CustomEvent('cuelay-play', { detail: { play: 'late', booking: 'b1', index: 0, event }, bubbles: true }));
  }
  await vi.advanceTimersByTimeAsync(60_000);
  expect(sent.filter(e => e.play === 'late').map(e => e.event)).toEqual(['error']);
});

test('offline past midnight in Tokyo, yesterday’s widget stops and the screen shows its name', async () => {
  vi.setSystemTime(new Date('2026-12-17T14:59:00Z')); // 23:59 in Tokyo
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [widget('2026-12-17')], at: Date.now() - 2, until: Date.now() - 1, name: 'Till 1' }));
  await load(async () => { throw new TypeError('offline'); });
  expect(document.querySelector('.ew')).not.toBeNull();
  await vi.advanceTimersByTimeAsync(62_000);
  expect(document.querySelector('.ew')).toBeNull();
  expect(document.getElementById('idle')!.hidden).toBe(false);
});

test('just paired, it says where it joined and offers Disconnect, for a minute', async () => {
  sessionStorage.setItem('promoreel-screen-just-paired', JSON.stringify({ org: 'Mart', slot: 'Checkout' }));
  await load(async url => (url.endsWith('/screen/events') ? stream() : state()));
  const paired = document.getElementById('paired')!;
  expect([paired.hidden, paired.querySelector('span')!.textContent]).toEqual([false, 'Connected to Mart · Checkout.']);
  expect(document.activeElement).toBe(paired.querySelector('button')); // a remote's Enter presses it
  await vi.advanceTimersByTimeAsync(59_000);
  expect(paired.hidden).toBe(false);
  await vi.advanceTimersByTimeAsync(1000);
  expect(paired.hidden).toBe(true); // nothing left over the ads
  expect(sessionStorage.getItem('promoreel-screen-just-paired')).toBeNull(); // once: not after the next restart
});

test.each([
  ['Promoreel removes it', () => new Response(null, { status: 204 })],
  ['its token was already removed', () => Response.json({ error: 'not paired' }, { status: 401 })],
  ['it is offline', () => { throw new TypeError('offline'); }],
])('Disconnect forgets the token and shows a new code: %s', async (_, answer) => {
  sessionStorage.setItem('promoreel-screen-just-paired', JSON.stringify({ org: 'Mart', slot: 'Checkout' }));
  const sent: (string | null)[] = [];
  await load(async (url, init) => {
    if (url.endsWith('/screen/unpair')) { sent.push(`${init?.method} ${new Headers(init?.headers).get('Authorization')}`); return answer(); }
    if (url.endsWith('/screen/events')) return stream();
    if (url.endsWith('/screen/state')) return state();
    return asking(['WXYZ-2345'], () => false)(url, init);
  });
  document.querySelector<HTMLButtonElement>('#paired button')!.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(sent).toEqual(['POST Bearer T']); // as the screen it was
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBeNull();
  expect(document.getElementById('paired')!.hidden).toBe(true);
  expect(document.getElementById('pair')!.hidden).toBe(false);
  expect(document.getElementById('code')!.textContent).toBe('WXYZ-2345');
});

test('refused a code (too many from its address), it says so and asks again a minute later, not at once', async () => {
  localStorage.removeItem(`promoreel-screen-token ${M}`);
  let asked = 0;
  await load(async (url, init) => {
    if (url.endsWith('/screen/pair') && ++asked === 1) return Response.json({ error: 'too many codes, ask later' }, { status: 429 });
    return asking(['ABCD-EFGH'], () => false)(url, init);
  });
  expect((document.getElementById('message') as HTMLOutputElement).value).toContain('HTTP 429');
  await vi.advanceTimersByTimeAsync(59_000);
  expect(asked).toBe(1);
  await vi.advanceTimersByTimeAsync(1000);
  expect(document.getElementById('code')!.textContent).toBe('ABCD-EFGH');
});

/** A fake Promoreel whose slot `waits()`; each stream opens with `changed`, as Promoreel's does. */
function waitingSlot(waits: () => string | undefined, rest: Route = async () => { throw new TypeError('offline'); }): Route {
  return async (url, init) => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\n');
    if (!url.endsWith('/screen/state')) return rest(url, init);
    const w = waits();
    return Response.json({ ads: w ? [] : [widget(new Date().toISOString().slice(0, 10))], until: '', seconds: 3600, name: 'Till 1', ...(w ? { waiting: w, slot_name: 'Front' } : {}) });
  };
}

test('its slot waiting for approval, it says so with Disconnect until the slot is approved, then plays', async () => {
  sessionStorage.setItem('promoreel-screen-just-paired', JSON.stringify({ org: 'Mart', slot: 'Front' }));
  let waits: string | undefined = 'pending';
  await load(waitingSlot(() => waits));
  const paired = document.getElementById('paired')!;
  expect([paired.hidden, paired.querySelector('span')!.textContent]).toEqual([false, "Front · Waiting for the operator's approval"]);
  expect(document.activeElement).toBe(paired.querySelector('button'));
  expect(document.getElementById('idle')!.hidden).toBe(true); // not "nothing to play" under it
  await vi.advanceTimersByTimeAsync(60_000); // the just-paired minute is over: it still waits
  expect([paired.hidden, document.getElementById('idle')!.hidden]).toEqual([false, true]);
  waits = undefined; // approved: the stream's next `changed`
  await vi.advanceTimersByTimeAsync(5000);
  expect(paired.hidden).toBe(true);
  expect(document.querySelector('.ew')).not.toBeNull(); // playing
});

test('its slot not approved, it says so; Disconnect forgets the token and shows a new code', async () => {
  const sent: (string | null)[] = [];
  await load(waitingSlot(() => 'rejected', async (url, init) => {
    if (url.endsWith('/screen/unpair')) { sent.push(`${init?.method} ${new Headers(init?.headers).get('Authorization')}`); return new Response(null, { status: 204 }); }
    return asking(['WXYZ-2345'], () => false)(url, init);
  }));
  const paired = document.getElementById('paired')!;
  expect([paired.hidden, paired.querySelector('span')!.textContent]).toEqual([false, 'Front · Not approved']);
  paired.querySelector('button')!.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(sent).toEqual(['POST Bearer T']);
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBeNull();
  expect([paired.hidden, document.getElementById('pair')!.hidden, document.getElementById('idle')!.hidden]).toEqual([true, false, true]);
  expect(document.getElementById('code')!.textContent).toBe('WXYZ-2345');
});

test('Disconnect pressed while a state fetch is in flight: its answer, late, changes nothing', async () => {
  let asked = 0;
  let release = (): void => {};
  await load(async (url, init) => {
    if (url.endsWith('/screen/events')) return stream('event: changed\ndata: \n\nevent: changed\ndata: \n\n'); // the second's state fetch is held
    if (url.endsWith('/screen/unpair')) return new Response(null, { status: 204 });
    if (!url.endsWith('/screen/state')) return asking(['WXYZ-2345'], () => false)(url, init);
    const waits = { ads: [], until: '', seconds: 3600, name: 'Till 1', waiting: 'pending', slot_name: 'Front', token: 'R' };
    return ++asked === 1 ? Response.json(waits) : new Promise<Response>(r => { release = () => r(Response.json(waits)); });
  });
  const paired = document.getElementById('paired')!;
  expect(paired.hidden).toBe(false);
  expect(asked).toBe(2);
  paired.querySelector('button')!.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(document.getElementById('code')!.textContent).toBe('WXYZ-2345');
  release();
  await vi.advanceTimersByTimeAsync(0);
  expect([paired.hidden, document.getElementById('pair')!.hidden]).toEqual([true, false]);
  expect(document.getElementById('code')!.textContent).toBe('WXYZ-2345');
  expect(localStorage.getItem(`promoreel-screen-token ${M}`)).toBeNull(); // not the renewed one
  expect(localStorage.getItem(`promoreel-screen-list ${M}`)).toBe('null'); // forgotten, not saved again
});

test('just paired to an approved slot, its state leaves where it joined up for its minute', async () => {
  sessionStorage.setItem('promoreel-screen-just-paired', JSON.stringify({ org: 'Mart', slot: 'Front' }));
  await load(waitingSlot(() => undefined));
  const paired = document.getElementById('paired')!;
  expect([paired.hidden, paired.querySelector('span')!.textContent]).toEqual([false, 'Connected to Mart · Front.']);
});

const booked = { videoUrl: 'https://cdn.example/v.mp4', creative: fixture(), adParameters: '{}', booking: 'b1' };
const sent = (over: Record<string, unknown> = {}) => ({ id: 'm1', from: 'operator', kind: 'danger', text: 'Quake', full: true, seconds: 600, by: '', at: '14:32', ...over });
const MINUTE = 60_000;

/** The screen online with one ad and `messages`; `push` sends it another state. Counts the ads started. */
async function online(messages: unknown[]) {
  let now = messages, control!: ReadableStreamDefaultController<Uint8Array>, attempts = 0, down = false;
  const say = () => control.enqueue(new TextEncoder().encode('event: changed\ndata: {}\n\n'));
  document.addEventListener('cuelay-play', e => { if ((e as CustomEvent<{ event: string }>).detail.event === 'attempt') attempts++; });
  await load(async url => {
    if (down) throw new TypeError('offline');
    if (url.endsWith('/screen/events')) return new Response(new ReadableStream({ start(c) { control = c; say(); } }));
    if (url.endsWith('/screen/state')) return Response.json({ ads: [{ ...booked, video: booked.videoUrl }], until: 'x', seconds: 86_400, name: 'Till 1', messages: now });
    return Response.json({});
  });
  await vi.advanceTimersByTimeAsync(10);
  return {
    push: async (m: unknown[]) => { now = m; say(); await vi.advanceTimersByTimeAsync(10); },
    cut: async () => { down = true; control.close(); await vi.advanceTimersByTimeAsync(10); },
    attempts: () => attempts,
  };
}
const video = () => document.querySelector('cuelay-video');
const over = () => document.getElementById('message-full')!;
const strip = () => document.getElementById('message-strip')!;
const said = (el: Element) => [...el.querySelectorAll('.words')].map(w => w.textContent);

test('a full-screen message takes the player off the page and shows its text; no ad starts, also on a new list', async () => {
  const s = await online([sent({ text: '<b>Quake</b>' })]);
  expect([over().hidden, said(over())[0], over().querySelector('.words b')]).toEqual([false, '<b>Quake</b>', null]);
  await s.push([sent()]);
  expect([said(over())[0], strip().hidden, video(), s.attempts()]).toEqual(['Quake', true, null, 0]);
});

test('a message coming while an ad plays stops it; taken down, the ads start again', async () => {
  const s = await online([]);
  expect([video() !== null, s.attempts(), over().hidden]).toEqual([true, 1, true]);
  await s.push([sent()]);
  expect([video(), over().hidden]).toEqual([null, false]);
  await s.push([]);
  expect([video() !== null, over().hidden, s.attempts()]).toEqual([true, true, 2]);
});

test('it ends on time without a connection, and the ads start again', async () => {
  const s = await online([sent()]);
  await s.cut();
  await vi.advanceTimersByTimeAsync(9 * MINUTE);
  expect([over().hidden, video()]).toEqual([false, null]);
  await vi.advanceTimersByTimeAsync(2 * MINUTE);
  expect([over().hidden, video() !== null]).toEqual([true, true]);
  expect(s.attempts()).toBeGreaterThan(0);
});

test('a strip leaves the ads playing, and makes room under them', async () => {
  const s = await online([]);
  await s.push([sent({ full: false }), sent({ id: 'm2', from: 'owner', text: 'Heat', full: false })]);
  expect([strip().hidden, said(strip()), over().hidden]).toEqual([false, ['Quake', 'Heat'], true]);
  expect([video() !== null, document.body.classList.contains('with-strip')]).toEqual([true, true]);
  await s.push([]);
  expect([strip().hidden, document.body.classList.contains('with-strip')]).toEqual([true, false]);
});

test("beside the ad, a strip's more serious message has its type; a full-screen one has no side", async () => {
  const s = await online([sent({ kind: 'info', full: false }), sent({ id: 'm2', from: 'owner', kind: 'danger', text: 'Fire', full: false })]);
  const side = () => strip().querySelector('.side')!;
  expect([side().className, side().textContent, strip().children.length]).toEqual(['side danger-ground', 'danger', 3]);
  await s.push([sent({ kind: 'info', full: false })]);
  expect([side().className, said(strip())]).toEqual(['side info-ground', ['Quake']]);
  await s.push([sent()]);
  expect(over().querySelector('.side')).toBeNull();
});

test('a restart with no network shows a message it had, not one that has ended', async () => {
  const list = (until: number, at = Date.now()) => localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({
    ads: [booked], at, until: at + 86_400_000, name: 'Till 1', messages: [{ id: 'm', from: 'operator', kind: 'danger', text: 'Quake', full: true, until, by: '', at: '' }] }));
  const off = () => load(async () => { throw new TypeError('offline'); });
  list(Date.now() + MINUTE);
  await off();
  expect([over().hidden, said(over())[0], video()]).toEqual([false, 'Quake', null]);
  await vi.advanceTimersByTimeAsync(MINUTE + 1000);
  expect([over().hidden, video() !== null]).toEqual([true, true]);
  list(Date.now() - 1);
  await off();
  expect(over().hidden).toBe(true);
  list(Date.now() + 366 * 86_400_000, Date.now() + 365 * 86_400_000); // its clock was reset: how long is left can't be told
  await off();
  expect(over().hidden).toBe(true);
});

test('unpaired, it shows no message, and its code', async () => {
  let paired = true;
  await load(async url => {
    if (!paired) return url.includes('/screen/pair') ? new Promise<Response>(() => {}) : new Response('{}', { status: 401 });
    if (url.endsWith('/screen/events')) return new Response('event: changed\ndata: {}\n\n');
    return Response.json({ ads: [], until: 'x', seconds: 3600, name: 'Till 1', messages: [sent()] });
  });
  await vi.advanceTimersByTimeAsync(10);
  expect(over().hidden).toBe(false);
  paired = false;
  await vi.advanceTimersByTimeAsync(5000);
  expect([over().hidden, document.getElementById('pair')!.hidden, video() !== null]).toEqual([true, false, true]);
});

test('refused where it is for 5 minutes with no ads saved, its message goes too', async () => {
  const now = Date.now();
  localStorage.setItem(`promoreel-screen-list ${M}`, JSON.stringify({ ads: [], at: now, until: now + 86_400_000, name: 'Till 1',
    messages: [{ id: 'm', from: 'owner', kind: 'danger', by: '', at: '', text: 'Fire', full: true, until: now + 60 * MINUTE }] }));
  await load(async () => new Response('{"error":"address not allowed"}', { status: 403 }));
  expect(over().hidden).toBe(false);
  await vi.advanceTimersByTimeAsync(6 * MINUTE);
  expect(over().hidden).toBe(true);
});

test('each message has its own type, its first line large, and who sent it when', async () => {
  await online([sent(), sent({ id: 'm2', from: 'owner', kind: 'caution', text: 'Fire on floor 2\n\nUse the stairs.\nNo lift.', by: 'Shibuya', at: '14:40' })]);
  const [quake, fire] = over().children;
  expect([quake.className, fire.className]).toEqual(['bulletin danger', 'bulletin caution']);
  expect([fire.querySelector('strong')!.textContent, fire.querySelector('.words span')!.textContent]).toEqual(['Fire on floor 2', 'Use the stairs.\nNo lift.']);
  expect(quake.querySelector('.words span')).toBeNull();
  expect([quake, fire].map(n => n.querySelector('small')!.textContent)).toEqual(['Operator 14:32', 'Shibuya 14:40']);
});

test('a browser without container units keeps the "too old" message: no pairing, no playing', async () => {
  const route = vi.fn(async () => state());
  vi.stubGlobal('CSS', { supports: (_: string, value: string) => !value.includes('cq') });
  document.body.innerHTML = '<p id="old"></p>';
  const old = document.getElementById('old')!;
  vi.stubGlobal('fetch', route);
  vi.resetModules();
  await expect(import('./screen')).rejects.toThrow('too old');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(old.isConnected).toBe(true);
  expect(route).not.toHaveBeenCalled();
});

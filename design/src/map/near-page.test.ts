// @vitest-environment happy-dom
import type L from 'leaflet';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

type Give = (r: unknown) => void;
const asked = vi.hoisted(() => [] as { text: string; give: Give }[]);
vi.mock('@geolonia/normalize-japanese-addresses', () => ({
  config: {}, normalize: (text: string) => new Promise(give => asked.push({ text, give })),
}));

const NONE = {};
const found = (level: number, lat = 35.66) => ({ city: '渋谷区', town: level > 2 ? '道玄坂一丁目' : '', point: { lat, lng: 139.7, level } });
const card = (name: string, group: number, lat?: number) =>
  `<li class="card" data-group="${group}"${lat ? ` data-lat="${lat}" data-lng="139.7"` : ''}><a href="/book"><b>${name}</b><span>Mart</span></a></li>`;
const results = (...cards: string[]) => `<div id="venue-map" class="map" data-book="予約"></div><ul class="cards">${cards.join('')}</ul>`;
const LIST = results(card('遠い', 0, 35.76), card('近い', 0, 35.67), card('印なし', 0), card('ページ', 0), card('月なし', 1, 35.661), card('満枠', 2, 35.6601));

const box = () => document.querySelector<HTMLInputElement>('#near')!;
const says = () => document.querySelector('#near-says')!.textContent;
const names = () => [...document.querySelectorAll('.cards b')].map(b => b.textContent);
const fars = () => [...document.querySelectorAll('.cards li')].map(c => c.querySelector('.far')?.textContent ?? '');
const shown = () => [...document.querySelectorAll('.cards li:not([hidden]) b')].map(b => b.textContent);
const pins = () => [...document.querySelectorAll<HTMLElement>('.pin')].map(p => p.title).sort();
const farther = () => document.querySelector<HTMLButtonElement>('#farther');
const settle = (ms = 20) => new Promise(r => setTimeout(r, ms));
const swap = async (html = LIST) => {
  document.querySelector('#find')!.innerHTML = html;
  document.dispatchEvent(new Event('htmx:after:swap'));
  await settle();
};
const search = async (text: string, answer?: unknown) => {
  box().value = text;
  await swap();
  if (answer) { asked.at(-1)!.give(answer); await settle(); }
};
const body = (html: string) => `<form><input id="near" list="places"><datalist id="places"></datalist></form>
    <p id="near-says" data-addresses="/a" data-far="約{d}" data-near="{place}から近い順" data-lot="入力した住所から近い順" data-centre="{place}の中心から近い順" data-missing="missing"
      data-farther="{d}より遠い設置場所も表示（{n}件）" data-none="{d}以内に設置場所はありません。"></p>
    <div id="find">${html}</div>`;
const open = async (html = LIST) => {
  document.body.innerHTML = body(html);
  vi.resetModules();
  for (const [kind, heard] of listening.splice(0)) document.removeEventListener(kind, heard); // the last load's
  await import('./main');
  await settle();
};
const listening: [string, EventListener][] = [];
const add = document.addEventListener.bind(document);
document.addEventListener = (kind: string, heard: EventListener, ...rest: unknown[]) => {
  listening.push([kind, heard]);
  add(kind, heard, ...rest as []);
};
let files: Record<string, unknown>;
let held: Promise<void> | undefined; // the server's answer waits for it
let sent: string; // the results the server has now
const streams: Stream[] = [];
class Stream extends EventTarget {
  static CLOSED = 2;
  readyState = 1;
  constructor(public url: string) { super(); streams.push(this); }
  close() { this.readyState = 2; }
}
const hear = async (kind: string) => { streams.at(-1)!.dispatchEvent(new Event(kind)); await settle(); };
const look = async (hidden: boolean) => {
  Object.defineProperty(document, 'hidden', { value: hidden, configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
  await settle();
};

beforeEach(async () => {
  asked.length = 0;
  sessionStorage.clear();
  files = {
    '/static/stations.json': [['渋谷', 35.659, 139.702], ['新渋谷', 35.6, 139.6]],
    '/a.json': { data: [{ pref: '東京都', cities: [{ city: '渋谷区', point: [139.7, 35.66] }, { city: '横浜市', ward: '西区', point: [139.6, 35.4] }] }] },
  };
  sent = LIST;
  held = undefined;
  streams.length = 0;
  vi.stubGlobal('EventSource', Stream);
  vi.stubGlobal('fetch', async (url: string) => {
    if (url === location.href && held) await held;
    if (url === location.href) return new Response(`<html><body>${body(sent)}</body></html>`);
    const file = files[new URL(url, location.origin).pathname];
    return new Response(JSON.stringify(file ?? null), { status: file ? 200 : 404 });
  });
  vi.stubGlobal('ResizeObserver', class {
    constructor(private seen: (e: unknown[]) => void) {}
    observe(target: Element) { this.seen([{ target, contentRect: { width: 300 } }]); }
    unobserve() {}
  });
  await open();
});
afterEach(() => vi.unstubAllGlobals());

test('nearest first in each group; no pin, then pages, end theirs', async () => {
  await search('渋谷区道玄坂1-12-1', found(8));
  expect(names()).toEqual(['近い', '遠い', '印なし', 'ページ', '月なし', '満枠']);
  expect(fars()).toEqual(['約1.1 km', '約11 km', '', '', '約100 m', '約50 m']);
  expect(says()).toBe('入力した住所から近い順');
  expect(document.querySelectorAll('.here')).toHaveLength(1);
});

test('the line says what the distances are from', async () => {
  await search('渋谷区道玄坂', found(3));
  expect(says()).toBe('渋谷区道玄坂一丁目の中心から近い順');
  await search('渋谷区', found(2));
  expect(says()).toBe('渋谷区の中心から近い順');
  await search('渋谷', NONE);
  expect(says()).toBe('渋谷駅から近い順');
  await search('スターバックス', NONE);
  expect([says(), names()[0], fars().join('')]).toEqual(['missing', '遠い', '']);
  expect(document.querySelector('.here')).toBeNull();
});

test('no line over results that have no pin, nor for an empty box', async () => {
  await search('渋谷区', found(2));
  await swap(`<ul class="cards">${card('印なし', 0)}</ul>`); // the server draws no map without a pin
  expect(says()).toBe('');
  await search('');
  expect([says(), names()[0], fars().join('')]).toEqual(['', '遠い', '']);
  expect(document.querySelector('.here')).toBeNull();
});

test('new results are ordered without asking again', async () => {
  await search('渋谷区', found(2));
  await swap();
  expect([asked.length, names()[0], document.querySelectorAll('.cards .far').length]).toEqual([1, '近い', 4]);
  document.dispatchEvent(new Event('htmx:after:swap')); // the same results again, as Back may bring them
  await settle();
  expect(document.querySelectorAll('.cards .far')).toHaveLength(4);
});

test('the last search wins', async () => {
  await search('渋谷区');
  await search('流山市', found(2, 35.8));
  asked[0]!.give(found(2));
  await settle();
  expect(names()[0]).toBe('遠い');
  expect(document.querySelectorAll('.here')).toHaveLength(1);
});

test('files that do not load: the usual order, and the next search tries again', async () => {
  const stations = files['/static/stations.json'];
  files = {};
  await search('渋谷', NONE);
  expect([says(), names()[0]]).toEqual(['missing', '遠い']);
  files = { '/static/stations.json': stations };
  await search('渋谷', NONE);
  expect(says()).toBe('渋谷駅から近い順');
});

test('the tab keeps the place, and a tab that keeps nothing still searches', async () => {
  await search('渋谷区', found(2));
  await open();
  expect(box().value).toBe('渋谷区');
  asked.at(-1)!.give(found(2));
  await settle();
  expect(names()[0]).toBe('近い');
  vi.stubGlobal('sessionStorage', { getItem() { throw new Error('no'); }, setItem() { throw new Error('no'); } });
  await open();
  await search('渋谷区', found(2));
  expect(names()[0]).toBe('近い');
});

test("a pin's box says how far it is", async () => {
  await search('渋谷区', found(2));
  const pin = [...document.querySelectorAll<HTMLElement>('.pin')].find(p => p.title === '近い')!;
  pin.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  expect(document.querySelector('.leaflet-popup-content')!.textContent).toContain('約1.1 km');
});

test('Back between searches brings a new page body: the place stays, and still suggests', async () => {
  await search('渋谷区', found(2));
  document.body.innerHTML = body(LIST);
  document.dispatchEvent(new Event('htmx:after:swap'));
  await settle();
  expect([box().value, names()[0], sessionStorage.getItem('near')]).toEqual(['渋谷区', '近い', '渋谷区']);
  box().dispatchEvent(new Event('focus'));
  await settle();
  box().value = '新渋';
  box().dispatchEvent(new Event('input'));
  expect(document.querySelectorAll('#places option')).toHaveLength(1);
});

test('names are suggested while typing', async () => {
  box().dispatchEvent(new Event('focus'));
  await settle();
  const typed = (text: string) => {
    box().value = text;
    box().dispatchEvent(new Event('input'));
    return [...document.querySelectorAll<HTMLOptionElement>('#places option')].map(o => o.value);
  };
  expect(typed('渋谷')).toEqual(['渋谷駅', '渋谷区', '新渋谷駅']);
  expect(typed('横浜')).toEqual(['横浜市西区']);
  expect(typed('')).toEqual([]);
});

test('venues farther than 5 km from a station or an address wait behind a button, on the map too', async () => {
  await search('渋谷', NONE);
  expect(shown()).toEqual(['近い', '印なし', 'ページ', '月なし', '満枠']);
  expect(pins()).toEqual(['月なし', '満枠', '近い'].sort());
  expect(farther()!.textContent).toBe('5 kmより遠い設置場所も表示（1件）');
  await swap(); // another month, before the button is pressed
  expect(pins()).toEqual(['月なし', '満枠', '近い'].sort());
  const fit = vi.spyOn((await import('leaflet')).default.Map.prototype, 'fitBounds');
  farther()!.click();
  expect((fit.mock.lastCall![0] as L.LatLngBounds).contains([35.76, 139.7])).toBe(true); // in sight, not only drawn
  expect(shown()).toEqual(names());
  expect(pins()).toContain('遠い');
  expect(farther()).toBeNull();
  expect(document.activeElement!.textContent).toContain('遠い'); // the button had the focus
  await swap(); // another month
  expect([shown().includes('遠い'), farther()]).toEqual([true, null]);
  await open(); // back from a booking page
  asked.at(-1)!.give(NONE);
  await settle();
  expect([box().value, shown().includes('遠い'), farther()]).toEqual(['渋谷', true, null]);
  await search('新渋谷', NONE); // another place
  await search('渋谷', NONE);
  expect(shown()).not.toContain('遠い');
});

test("10 km from a city's name", async () => {
  const at = results(card('八', 0, 35.732), card('十一', 0, 35.76)); // 8 and 11.1 km
  await open(at);
  box().value = '渋谷区';
  await swap(at);
  asked.at(-1)!.give(found(2));
  await settle();
  expect([shown(), farther()!.textContent]).toEqual([['八'], '10 kmより遠い設置場所も表示（1件）']);
  box().value = '渋谷区道玄坂';
  await swap(at);
  asked.at(-1)!.give(found(3)); // a town: 5 km, and nothing is
  await settle();
  expect([shown(), farther(), says()]).toEqual([['八', '十一'], null, '5 km以内に設置場所はありません。 渋谷区道玄坂一丁目の中心から近い順']);
});

test('an emptied box, or a place not found, shows every venue', async () => {
  for (const text of ['', 'スターバックス']) {
    await search('渋谷', NONE);
    expect(shown()).not.toContain('遠い');
    box().value = text;
    document.dispatchEvent(new Event('htmx:after:swap')); // the same results, as Back may bring them
    await settle();
    if (text) { asked.at(-1)!.give(NONE); await settle(); }
    expect([shown().includes('遠い'), pins().includes('遠い'), farther()]).toEqual([true, true, null]);
  }
});

const FULL = results(card('遠い', 0, 35.76), card('印なし', 0), card('ページ', 0), card('月なし', 1, 35.661), card('近い', 2, 35.67), card('満枠', 2, 35.6601));

test('a venue filling up moves on an open search; the map and the place stay', async () => {
  await search('渋谷', NONE);
  const map = document.querySelector('#venue-map');
  const { default: L } = await import('leaflet');
  const fit = vi.spyOn(L.Map.prototype, 'fitBounds').mockClear();
  document.querySelector<HTMLElement>('.cards a')!.focus();
  box().value = '新渋'; // half typed: nobody pressed Search
  sent = FULL;
  await hear('changed');
  expect(shown()).toEqual(['印なし', 'ページ', '月なし', '満枠', '近い']);
  expect(says()).toBe('渋谷駅から近い順');
  expect(farther()).not.toBeNull();
  expect(document.querySelector('#venue-map')).toBe(map);
  expect(pins()).toEqual(['月なし', '満枠', '近い']);
  expect(document.querySelectorAll('.here')).toHaveLength(1);
  expect(fit).not.toHaveBeenCalled(); // where the advertiser left it
  expect(document.activeElement!.closest('.cards')).not.toBeNull();
  expect(box().value).toBe('新渋');
});

test('nothing moves when the results are the same', async () => {
  await search('渋谷', NONE);
  const cards = [...document.querySelectorAll('.cards li')];
  await hear('changed');
  expect([...document.querySelectorAll('.cards li')]).toEqual(cards);
  expect(cards.every(c => c.isConnected)).toBe(true);
});

test('with no place, the order is the server\'s', async () => {
  sent = FULL;
  await hear('changed');
  expect(names()).toEqual(['遠い', '印なし', 'ページ', '月なし', '近い', '満枠']);
  sent = '<p>none</p>';
  await hear('changed');
  expect(document.querySelector('#find')!.innerHTML).toBe('<p>none</p>');
});

test('a search looks again after its connection was away, and has none in a hidden tab', async () => {
  sent = FULL;
  await hear('open'); // the first: the page is new
  expect(names()[1]).toBe('近い');
  await hear('error');
  await hear('open');
  expect(names()[1]).toBe('印なし');
  await look(true);
  expect(streams.map(s => s.readyState)).toEqual([2]);
  sent = LIST;
  await look(false);
  expect(streams).toHaveLength(2);
  await hear('open');
  expect(names()[1]).toBe('近い');
});

test('the button and a pin keep the focus when the results move', async () => {
  await search('渋谷', NONE);
  farther()!.focus();
  sent = FULL;
  await hear('changed');
  expect(document.activeElement).toBe(farther());
  document.querySelector<HTMLElement>('.pin[title="近い"]')!.focus();
  sent = LIST;
  await hear('changed');
  expect((document.activeElement as HTMLElement).title).toBe('近い');
});

test('a change heard while the place is looked up still shows the place', async () => {
  await search('渋谷区道玄坂1-12-1');
  const { default: L } = await import('leaflet');
  const fit = vi.spyOn(L.Map.prototype, 'fitBounds').mockClear();
  sent = FULL;
  await hear('changed');
  asked.at(-1)!.give(found(8));
  await settle();
  expect(fit).toHaveBeenCalledOnce();
  expect(shown().at(-1)).toBe('近い');
});

test('the line is not said again when it stays the same', async () => {
  await search('渋谷', NONE);
  const said: unknown[] = [];
  const watch = new MutationObserver(m => said.push(...m));
  watch.observe(document.querySelector('#near-says')!, { childList: true, characterData: true, subtree: true });
  sent = FULL;
  await hear('changed');
  watch.disconnect();
  expect([shown()[0], said]).toEqual(['印なし', []]);
});

test('an answer older than a search is dropped', async () => {
  let give = () => {};
  held = new Promise(r => { give = r; });
  sent = FULL;
  await hear('changed');
  await swap(results(card('別の月', 0, 35.67)));
  give();
  await settle();
  expect(names()).toEqual(['別の月']);
});

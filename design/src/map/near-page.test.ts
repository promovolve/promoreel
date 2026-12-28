// @vitest-environment happy-dom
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
    <p id="near-says" data-addresses="/a" data-far="約{d}" data-near="{place}から近い順" data-lot="入力した住所から近い順" data-centre="{place}の中心から近い順" data-missing="missing"></p>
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

beforeEach(async () => {
  asked.length = 0;
  sessionStorage.clear();
  files = {
    '/static/stations.json': [['渋谷', 35.659, 139.702], ['新渋谷', 35.6, 139.6]],
    '/a.json': { data: [{ pref: '東京都', cities: [{ city: '渋谷区', point: [139.7, 35.66] }, { city: '横浜市', ward: '西区', point: [139.6, 35.4] }] }] },
  };
  vi.stubGlobal('fetch', async (url: string) => {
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

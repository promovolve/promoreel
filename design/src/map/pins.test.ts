// @vitest-environment happy-dom
import type { NormalizeResult } from '@geolonia/normalize-japanese-addresses';
import { expect, test, vi } from 'vitest';
import { addressOf, locate, placeAt, spots, tidy } from './pins';

test('venues at the same spot share a pin', () => {
  document.body.innerHTML = `<ul>
    <li data-lat="35.1" data-lng="139.1"></li><li data-lat="35.1" data-lng="139.1"></li>
    <li data-lat="35.2" data-lng="139.2"></li><li></li></ul>`;
  expect(spots(document).map(s => [s.lat, s.lng, s.cards.length])).toEqual([[35.1, 139.1, 2], [35.2, 139.2, 1]]);
});

test('an address needs its prefecture and city', () => {
  document.body.innerHTML = `<form><select name="prefecture"><option value=""></option><option value="12" selected>千葉県</option></select>
    <input name="city" value=" 流山市 "><input name="street" value="1-2-3"></form>`;
  const form = document.querySelector('form')!;
  expect(addressOf(form)).toBe('千葉県流山市1-2-3');
  form.querySelector<HTMLInputElement>('[name=city]')!.value = ' ';
  expect(addressOf(form)).toBe('');
});

const at = (level: number) => async () => ({ city: '流山市', town: '加一丁目', point: { lat: 35.8, lng: 139.9, level } }) as NormalizeResult;

test('a lot, a town and a city are told apart', async () => {
  expect(await locate('a', at(8))).toEqual({ lat: 35.8, lng: 139.9, kind: 'lot', name: '流山市加一丁目' });
  expect(await locate('a', at(3))).toEqual({ lat: 35.8, lng: 139.9, kind: 'town', name: '流山市加一丁目' });
  expect(await locate('a', at(2))).toEqual({ lat: 35.8, lng: 139.9, kind: 'city', name: '流山市加一丁目' });
  expect(await locate('a', at(1))).toBeNull();
});

test('a failed lookup, or one with no position, is not found', async () => {
  expect(await locate('a', async () => { throw new Error('down'); })).toBeNull();
  expect(await locate('a', async () => ({}) as NormalizeResult)).toBeNull();
});

test('a lookup gives up after 5 seconds', async () => {
  vi.useFakeTimers();
  const found = locate('a', () => new Promise(() => {}));
  await vi.advanceTimersByTimeAsync(5000);
  expect(await found).toBeNull();
  vi.useRealTimers();
});

test.each([
  ['流山市', '千葉県流山市おおたかの森東1-3-1', '流山市', 'おおたかの森東1-3-1'],
  ['流山市', '〒270-0138　千葉県 流山市 おおたかの森東1-3-1', '流山市', 'おおたかの森東1-3-1'],
  ['千葉県流山市', '流山市加1-1', '流山市', '加1-1'],
  ['流山市', '２７０−０１３８ 流山市加1-1', '流山市', '加1-1'],
  ['成田市川上', '245-1234 コーポ101', '成田市川上', '245-1234 コーポ101'], // a lot's number and a building
  ['流山市', '流山2-100', '流山市', '流山2-100'], // a town named as its city
  ['流山市', '100-1234', '流山市', '100-1234'], // a lot's number
  ['流山市', '100-1234番地', '流山市', '100-1234番地'],
  ['流山市', '東京都渋谷区1-1', '流山市', '東京都渋谷区1-1'], // another place: the owner's to put right
])('%s + %s is tidied', (city, street, wantCity, wantStreet) => {
  document.body.innerHTML = `<form><select name="prefecture"><option value="12" selected>千葉県</option></select>
    <input name="city"><input name="street"></form>`;
  const form = document.querySelector('form')!;
  const box = (n: string) => form.querySelector<HTMLInputElement>(`[name=${n}]`)!;
  box('city').value = city; box('street').value = street;
  tidy(form);
  expect([box('city').value, box('street').value]).toEqual([wantCity, wantStreet]);
});

// two towns: 東's centre is the nearer, but the lot at the pin is 西's
const lots = '地番,東\n番,枝\n1,1,,139.93,35.87\n2,,,,\n西\n番,枝\n5,1,,139.9201,35.87\n';
const cut = lots.indexOf('西');
const bytes = (t: string) => new TextEncoder().encode(t).length;
const files: Record<string, unknown> = {
  '/a.json': { data: [{ pref: '千葉県', cities: [{ county: '印旛郡', city: '栄町', point: [139.92, 35.87] }, { city: '遠市', point: [130, 33] }] }] },
  '/a/千葉県/印旛郡栄町.json': { data: [
    { oaza_cho: '東', chome: '一丁目', point: [139.921, 35.87], csv_ranges: { 地番: { start: 0, length: bytes(lots.slice(0, cut)) } } },
    { oaza_cho: '西', chome: '二丁目', point: [139.925, 35.87], csv_ranges: { 地番: { start: bytes(lots.slice(0, cut)), length: bytes(lots.slice(cut)) } } },
    { oaza_cho: '無', csv_ranges: {} }] },
  '/a/千葉県/遠市.json': { data: [] },
};
const server = (whole: boolean) => async (url: string, init?: RequestInit) => {
  const path = decodeURI(url);
  if (path.endsWith('.txt')) {
    const [from, to] = new Headers(init!.headers).get('Range')!.match(/\d+/g)!.map(Number);
    const all = new TextEncoder().encode(lots);
    return whole ? new Response(all) : new Response(all.slice(from, to! + 1), { status: 206 });
  }
  return files[path] ? Response.json(files[path]) : new Response('', { status: 404 });
};

test.each([false, true])("a pin's town is its nearest lot's (whole file sent: %s)", async whole => {
  vi.stubGlobal('fetch', server(whole));
  expect(await placeAt(35.87, 139.92, '/a')).toEqual({ prefecture: '千葉県', city: '印旛郡栄町', town: '西二丁目' });
  vi.unstubAllGlobals();
});

test('no lot near, or no files: no town', async () => {
  const asked = vi.fn(server(false));
  vi.stubGlobal('fetch', asked);
  expect(await placeAt(35.80, 139.92, '/a')).toBeNull();
  expect(asked.mock.calls.filter(([url]) => url.endsWith('.txt'))).toEqual([]);
  vi.stubGlobal('fetch', async () => { throw new Error('down'); });
  expect(await placeAt(35.87, 139.92, '/a')).toBeNull();
  vi.unstubAllGlobals();
});

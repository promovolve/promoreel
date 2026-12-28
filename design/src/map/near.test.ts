import type { NormalizeResult } from '@geolonia/normalize-japanese-addresses';
import { expect, test, vi } from 'vitest';
import { far, findNear, metres, suggest, type Station } from './near';

const STATIONS: Station[] = [['府中', 34.56, 133.23], ['府中', 35.67, 139.48], ['柏', 35.862, 139.971], ['渋谷', 35.659, 139.702],
  ['西鉄福岡（天神）', 33.59, 130.4], ['富山駅', 36.7, 137.21], ['霞ケ関', 35.67, 139.75], ['大井町', 35.606, 139.735], ['川越市', 35.914, 139.48], ['中央区役所前', 43.05, 141.34]];
const TOKYO = [{ lat: 35.7, lng: 139.7 }];
const KNOWN: Record<string, [number, string, string]> = {
  '東京都渋谷区道玄坂1-12-1': [8, '渋谷区', '道玄坂一丁目'], '流山市おおたかの森西1-1': [3, '流山市', 'おおたかの森西一丁目'], '柏市': [2, '柏市', ''],
  // the library drops 郡, and what it can't read after a city
  '大井町': [2, '足柄上郡大井町', ''], '大井町駅': [2, '足柄上郡大井町', ''], '川越市': [2, '川越市', ''], '川越市駅': [2, '川越市', ''], '中央区役所前': [2, '中央区', ''],
};
const normalize = vi.fn(async (a: string) => {
  const k = KNOWN[a];
  return (k ? { city: k[1], town: k[2], point: { lat: 35.8, lng: 139.9, level: k[0] } } : { point: undefined }) as NormalizeResult;
});
const find = (text: string, venues = TOKYO) => findNear(text, normalize, STATIONS, venues);

test.each([
  ['東京都渋谷区道玄坂1-12-1', 'lot', '渋谷区道玄坂一丁目'],
  ['〒150-0043　東京都渋谷区道玄坂1-12-1', 'lot', '渋谷区道玄坂一丁目'],
  ['流山市おおたかの森西1-1', 'town', '流山市おおたかの森西一丁目'],
  ['柏市', 'city', '柏市'],
  ['柏', 'station', '柏駅'],
  [' 渋谷駅　', 'station', '渋谷駅'],
  ['渋谷', 'station', '渋谷駅'],
  ['西鉄福岡', 'station', '西鉄福岡（天神）駅'],
  ['富山', 'station', '富山駅'],
  ['霞ヶ関駅', 'station', '霞ケ関駅'],
  ['霞が関', 'station', '霞ケ関駅'],
  ['大井町', 'station', '大井町駅'],
  ['大井町駅', 'station', '大井町駅'],
  ['川越市駅', 'station', '川越市駅'],
  ['川越市', 'city', '川越市'],
  ['中央区役所前', 'station', '中央区役所前駅'],
])('%s is a %s', async (text, kind, name) => {
  expect(await find(text)).toMatchObject({ kind, name });
});

test('of two stations with one name, the one nearest a venue; with no venues, the first', async () => {
  expect(await find('府中')).toMatchObject({ lat: 35.67 });
  expect(await find('府中', [])).toMatchObject({ lat: 34.56 });
});

test('nothing found, and nothing asked for an empty box', async () => {
  expect(await find('スターバックス')).toBeNull();
  normalize.mockClear();
  for (const empty of ['', ' 　', '150-0043', '駅']) expect(await find(empty)).toBeNull();
  expect(normalize.mock.calls.flat().filter(a => !a || /^150/.test(a))).toEqual([]);
});

test('a failed address lookup still finds a station', async () => {
  const broken = async () => { throw new Error('offline'); };
  expect(await findNear('渋谷', broken, STATIONS, TOKYO)).toMatchObject({ name: '渋谷駅' });
});

test('distances', () => {
  expect(metres({ lat: 35.659, lng: 139.702 }, { lat: 35.659, lng: 139.713 })).toBeCloseTo(992, -1);
  expect([20, 349, 974, 976, 1234, 9960, 14300].map(far)).toEqual(['50 m', '350 m', '950 m', '1.0 km', '1.2 km', '10 km', '14 km']);
});

test('suggestions: those that start so, then those that have it, 20 at most', () => {
  const names = ['新渋谷駅', '渋谷駅', '渋谷区', '柏駅'];
  expect(suggest('渋', names)).toEqual(['渋谷駅', '渋谷区', '新渋谷駅']);
  expect(suggest(' ', names)).toEqual([]);
  expect(suggest('駅', Array.from({ length: 50 }, (_, i) => `${i}駅`))).toHaveLength(20);
});

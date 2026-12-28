// @vitest-environment happy-dom
import type { NormalizeResult } from '@geolonia/normalize-japanese-addresses';
import { expect, test, vi } from 'vitest';
import { addressOf, latest, locate, spots } from './pins';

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

const at = (level: number) => async () => ({ point: { lat: 35.8, lng: 139.9, level } }) as NormalizeResult;

test('a town or a building is a pin; a city only moves the map', async () => {
  expect(await locate('a', at(8))).toEqual({ lat: 35.8, lng: 139.9, exact: true });
  expect(await locate('a', at(3))).toEqual({ lat: 35.8, lng: 139.9, exact: true });
  expect(await locate('a', at(2))).toEqual({ lat: 35.8, lng: 139.9, exact: false });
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

test('the last address wins', async () => {
  const done: Record<string, (v: string) => void> = {};
  const look = latest((a: string) => new Promise<string>(r => (done[a] = r)));
  const [first, second] = [look('1'), look('2')];
  done['2']!('two'); done['1']!('one');
  expect([await first, await second]).toEqual([undefined, 'two']);
});

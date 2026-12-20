import { expect, test } from 'vitest';
import { Clock, retime } from './clock';

test('a drift of a minute or less is no jump; more is, once', () => {
  let wall = 1_000_000, mono = 0;
  const c = new Clock(() => wall, () => mono, 'S');
  mono = 10_000; wall += 10_000 + 59_000;
  expect(c.jumped()).toBeUndefined();
  wall += 2_000; // 61 s off now
  expect(c.jumped()).toBe(wall - mono);
  expect(c.jumped()).toBeUndefined();
});

test('a stamp carries the wall clock, the steady clock and the page', () => {
  const c = new Clock(() => 5, () => 2, 'S');
  expect(c.session).toBe('S');
  expect(c.stamp()).toEqual({ at: 5, m: 2, s: 'S' });
});

test('retime moves only this page’s stamps', () => {
  expect(retime({ at: 5, m: 2, s: 'S' }, 'S', 100)).toEqual({ at: 102, m: 2, s: 'S' });
  expect(retime({ at: 5, m: 2, s: 'T' }, 'S', 100)).toEqual({ at: 5, m: 2, s: 'T' });
});

test('a page without crypto.randomUUID (plain http, an older browser) still gets a session', () => {
  const had = crypto.randomUUID;
  Object.defineProperty(crypto, 'randomUUID', { value: undefined, configurable: true });
  try {
    expect(new Clock().session).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  } finally {
    Object.defineProperty(crypto, 'randomUUID', { value: had, configurable: true });
  }
});

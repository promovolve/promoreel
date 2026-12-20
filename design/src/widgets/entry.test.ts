import { expect, test } from 'vitest';
import { fresh, isWidget, localToday, parseWidget } from './entry';
import { news, widget } from './fixture';

test('parseWidget accepts the server shapes: weather with a null next, and news', () => {
  const w = parseWidget(widget());
  expect(w.widget === 'weather' && w.place).toBe('東京都');
  const n = parseWidget(news());
  expect(n.widget === 'news' && n.items[1].title).toBe('見出し2');
  expect(isWidget(w) && isWidget(n)).toBe(true);
});

test('parseWidget rejects news without items or titles', () => {
  expect(() => parseWidget(news(undefined, { items: [] }))).toThrow();
  expect(() => parseWidget(news(undefined, { items: [{ at: '2026-12-17T00:00:00Z' }] }))).toThrow();
  expect(() => parseWidget(news(undefined, { source: 1 }))).toThrow();
});

test('parseWidget rejects a missing forecast, an unknown widget, bad seconds', () => {
  expect(() => parseWidget(widget('2026-12-17', { forecast: undefined }))).toThrow();
  expect(() => parseWidget(widget('2026-12-17', { widget: 'clock' }))).toThrow();
  expect(() => parseWidget(widget('2026-12-17', { seconds: 'x' }))).toThrow();
  expect(() => parseWidget(null)).toThrow();
});

test('fresh is today\'s forecast only, and news from the last 24 hours', () => {
  const noon = Date.parse('2026-12-17T12:00:00+09:00');
  expect(fresh(parseWidget(widget('2026-12-17')), noon)).toBe(true);
  expect(fresh(parseWidget(widget('2026-12-16')), noon)).toBe(false);
  expect(fresh(parseWidget(news('2026-12-16T12:00:00+09:00')), noon)).toBe(true);
  expect(fresh(parseWidget(news('2026-12-16T11:59:59+09:00')), noon)).toBe(false);
});

test('localToday is the date in Tokyo', () => {
  expect(localToday(Date.parse('2026-12-16T15:30:00Z'))).toBe('2026-12-17');
  expect(localToday(Date.parse('2026-12-16T14:30:00Z'))).toBe('2026-12-16');
});

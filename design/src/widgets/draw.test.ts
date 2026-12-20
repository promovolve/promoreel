// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { draw } from './draw';
import { parseWidget } from './entry';
import { news, widget } from './fixture';

beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] }); });
afterEach(() => { vi.useRealTimers(); });

function turn(over: Record<string, unknown> = {}) {
  const host = document.body.appendChild(document.createElement('div'));
  const events: [string, number][] = [];
  const done = vi.fn();
  const stop = draw(host, parseWidget(widget('2026-12-17', over)), (e, p) => events.push([e, p]), done, () => Date.now());
  return { host, events, done, stop };
}
const heading = (host: HTMLElement) => host.querySelector('.ew-place')!.textContent;

test('a turn steps through three segments and raises play events', async () => {
  const { host, events, done } = turn();
  expect(heading(host)).toBe('東京都の天気');
  expect(host.textContent).toContain('最高');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(host.textContent).toContain('今日の降水確率');
  expect(host.textContent).toContain('18–24時');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(heading(host)).toBe('東京都の週間天気');
  expect(host.textContent).toContain('出典：気象庁');
  expect(done).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(events).toEqual([['attempt', 0], ['progress', 5], ['progress', 10], ['progress', 15], ['progress', 20], ['progress', 25], ['progress', 30], ['complete', 30]]);
  expect(done).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(done).toHaveBeenCalledOnce();
});

test('the evening turn says 明日, never 今日 over tomorrow', () => {
  const lead = { day: 'tomorrow', date: '2026-12-18', code: '300', words: '雨', high: 9, low: 5 };
  const w = widget();
  const { host } = turn({ forecast: { ...w.forecast, lead } });
  expect(host.textContent).toContain('明日');
  expect(host.textContent).not.toContain('今日');
});

test('a null number leaves its spot empty', async () => {
  const { host } = turn(); // the fixture's low is null and its third 6-hour 降水確率 too
  expect(host.textContent).not.toContain('最低');
  expect(host.textContent).not.toContain('null');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(host.querySelectorAll('.ew-pct')[2].textContent).toBe('');
});

test('a news turn shows one headline as text, nothing more, the next item next turn', async () => {
  vi.setSystemTime(new Date('2026-12-17T12:00:00+09:00'));
  const items = [
    { title: '見出し<b>', at: '2026-12-17T09:00:00+09:00' },
    { title: '古い', at: '2026-12-16T09:00:00+09:00' }, // over a day old: never shown
    { title: '見出し3', at: '2026-12-17T10:30:00+09:00' },
  ];
  const seen: string[] = [];
  for (let k = 0; k < 3; k++) {
    const host = document.body.appendChild(document.createElement('div'));
    const done = vi.fn();
    draw(host, parseWidget(news(undefined, { items })), () => {}, done, () => Date.now());
    expect(host.querySelector('.ew-place')!.textContent).toBe('ニュース');
    expect(host.textContent).toContain('出典：NHK');
    seen.push(host.querySelector('.ew-story h3')!.textContent!);
    if (k === 0) expect(host.querySelector('.ew-story h3 b')).toBeNull(); // text, never markup
    expect(host.querySelector('.ew-story')!.children.length).toBe(1); // the headline alone
    await vi.advanceTimersByTimeAsync(15_000);
    expect(host.querySelector('.ew-story h3')!.textContent).toBe(seen[k]); // still for the whole turn
    await vi.advanceTimersByTimeAsync(15_000);
    expect(done).toHaveBeenCalledOnce();
  }
  expect(seen.slice(0, 2).sort()).toEqual(['見出し3', '見出し<b>']);
  expect(seen[2]).toBe(seen[0]);
});

test("a news item's time is the slot's zone", () => {
  vi.setSystemTime(new Date('2026-12-17T12:00:00Z'));
  const host = document.body.appendChild(document.createElement('div'));
  const items = [{ title: 'h', at: '2026-12-17T10:17:00Z' }];
  draw(host, parseWidget(news(undefined, { items, zone: 'America/New_York' })), () => {}, () => {}, () => Date.now());
  expect(host.querySelector('.ew-date')!.textContent).toBe('12月17日 5:17');
});

test('stopped, a turn raises nothing more', async () => {
  const { events, done, stop } = turn();
  stop();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(events).toEqual([['attempt', 0]]);
  expect(done).not.toHaveBeenCalled();
});

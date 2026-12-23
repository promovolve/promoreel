import { expect, test } from 'vitest';
import { fixture } from '../../../../cuelay/src/creative/fixture';
import { widget } from '../widgets/fixture';
import type { Ad } from '../../../../cuelay/src/player/slot';
import { parseScanned, parseScreenState } from './state';

const ad = (video: string, over: Record<string, unknown> = {}) => ({
  booking: video, video, clickThrough: 'https://advertiser.example/', adParameters: '{"skipOffset":5}', creative: fixture(), ...over,
});

test('parseScreenState skips a bad ad and keeps the rest', () => {
  const s = parseScreenState({ slot: 's', until: '2026-11-22T00:00:00+09:00', seconds: 3600, ads: [ad('https://cdn.example/a.mp4'), ad('javascript:x')] });
  expect(s.ads.map(a => (a as Ad).videoUrl)).toEqual(['https://cdn.example/a.mp4']);
  expect(s.until).toBe('2026-11-22T00:00:00+09:00');
  expect(s.seconds).toBe(3600); // left until then by the server's clock, so a screen's own clock can be off
  expect(s.skipped).toHaveLength(1);
  expect(() => parseScreenState({ ads: [] })).toThrow(/^screen: /);
  expect(() => parseScreenState({ until: 'x' })).toThrow(/^screen: /);
  expect(() => parseScreenState({ until: 'x', ads: [] })).toThrow(/^screen: no seconds/);
  expect(() => parseScreenState({ until: 'x', seconds: -1, ads: [] })).toThrow(/^screen: no seconds/);
});

test('a scanned event gives its booking and how long ago the scan was', () => {
  expect(parseScanned('{"booking":"b1","age":42.5}')).toEqual({ booking: 'b1', age: 42.5 });
  for (const bad of ['nope', '{"age":1}', '{"booking":"b1"}', '{"booking":"b1","age":-1}', '{"booking":"b1","age":"3"}', '{"booking":7,"age":1}']) {
    expect(() => parseScanned(bad)).toThrow();
  }
});

test('parseScreenState carries the screen\'s name, empty when the server sends none', () => {
  const base = { slot: 's', until: '2026-11-22T00:00:00+09:00', seconds: 60, ads: [] };
  expect(parseScreenState({ ...base, name: 'Till 1' }).name).toBe('Till 1');
  expect(parseScreenState(base).name).toBe('');
});

test('parseScreenState carries a new token when the server sends one', () => {
  const base = { slot: 's', until: '2026-11-22T00:00:00+09:00', seconds: 60, ads: [] };
  expect(parseScreenState({ ...base, token: 'abc' }).token).toBe('abc');
  expect(parseScreenState(base).token).toBeUndefined();
});

test('a widget entry is kept in its place', () => {
  const s = parseScreenState({ until: 'x', seconds: 60, ads: [ad('https://cdn.example/a.mp4'), widget(), ad('https://cdn.example/b.mp4')] });
  expect(s.ads).toHaveLength(3);
  expect('widget' in s.ads[1]).toBe(true);
  expect(s.skipped).toEqual([]);
});

test('parseScreenState carries why a slot waits and the slot\'s name; an unknown reason is ignored', () => {
  const base = { slot: 's', until: '2026-11-22T00:00:00+09:00', seconds: 60, ads: [] };
  const s = parseScreenState({ ...base, waiting: 'pending', slot_name: 'Front' });
  expect([s.waiting, s.slotName]).toEqual(['pending', 'Front']);
  expect(parseScreenState({ ...base, waiting: 'rejected' }).waiting).toBe('rejected');
  expect(parseScreenState({ ...base, waiting: 'other' }).waiting).toBeUndefined();
  expect([parseScreenState(base).waiting, parseScreenState(base).slotName]).toEqual([undefined, '']);
});

test('parseScreenState carries the messages up, without a malformed one', () => {
  const base = { slot: 's', until: '2026-11-22T00:00:00+09:00', seconds: 60, ads: [] };
  const good = { id: 'm', from: 'operator', kind: 'danger', text: 'Quake', full: true, seconds: 3600, by: '', at: '14:32' };
  expect(parseScreenState(base).messages).toEqual([]);
  expect(parseScreenState({ ...base, messages: 'x' }).messages).toEqual([]);
  const bad = [null, 7, { ...good, text: 1 }, { ...good, seconds: -1 }, { ...good, from: 'x' }, { ...good, full: 'yes' }, { ...good, id: 0 }, { ...good, kind: 'x' }, { ...good, by: 1 }, { ...good, at: undefined }];
  expect(parseScreenState({ ...base, messages: [...bad, good] }).messages).toEqual([good]);
});

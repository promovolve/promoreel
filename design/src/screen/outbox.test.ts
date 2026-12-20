import { expect, test } from 'vitest';
import { Outbox, nextLoop, record, restart, uploadAll, type LoopState, type Wire } from './outbox';

const mem = () => { let v: string | null = null; return { get: () => v, set: (s: string) => { v = s; } }; };
const ev = (event: string, at = 0): Wire => ({ event, at });

test('events survive a reload', () => {
  const s = mem();
  new Outbox(s).add({ ...ev('view', 1000), play: 'p1', loop: 'L1' });
  expect(new Outbox(s).batch(10, 1000)).toEqual([{ event: 'view', play: 'p1', loop: 'L1', age: 0 }]);
});

test('age is counted at send', () => {
  const o = new Outbox(mem());
  o.add(ev('view', 1000));
  expect(o.batch(10, 4000)[0].age).toBe(3);
  expect(o.batch(10, 500)[0].age).toBe(0); // a clock that went back is not a negative age
});

test('only confirmed events go', () => {
  const o = new Outbox(mem());
  o.add(ev('a')); o.add(ev('b')); o.add(ev('c'));
  expect(o.batch(2, 0).map(e => e.event)).toEqual(['a', 'b']);
  expect(o.batch(2, 0).map(e => e.event)).toEqual(['a', 'b']); // unconfirmed: still there
  o.confirm(2);
  expect(o.batch(2, 0).map(e => e.event)).toEqual(['c']);
});

test('over the cap, the oldest go', () => {
  const o = new Outbox(mem(), 2);
  o.add(ev('a')); o.add(ev('b')); o.add(ev('c'));
  expect(o.batch(10, 0).map(e => e.event)).toEqual(['b', 'c']);
});

test('a storage failure keeps events in memory', () => {
  const o = new Outbox({ get: () => null, set: () => { throw new Error('quota'); } });
  o.add(ev('a'));
  expect(o.batch(10, 0).map(e => e.event)).toEqual(['a']);
});

test('garbage in storage is an empty outbox', () => {
  expect(new Outbox({ get: () => '{nope', set: () => {} }).batch(10, 0)).toEqual([]);
});

test('clear empties it, for good', () => {
  const s = mem();
  const o = new Outbox(s);
  o.add(ev('a')); o.clear();
  expect(new Outbox(s).batch(10, 0)).toEqual([]);
});

test('the same list finishes the previous loop', () => {
  const a = nextLoop(undefined, 'x,y', true, () => 'L1');
  expect(a.events).toEqual([{ event: 'loop_start', loop: 'L1' }]);
  const b = nextLoop(a.state, 'x,y', true, () => 'L2');
  expect(b.events).toEqual([{ event: 'loop_end', loop: 'L1' }, { event: 'loop_start', loop: 'L2' }]);
});

test('a changed list leaves the cut-off loop unfinished', () => {
  const a = nextLoop(undefined, 'x,y', true, () => 'L1');
  expect(nextLoop(a.state, 'z', true, () => 'L2').events).toEqual([{ event: 'loop_start', loop: 'L2' }]);
});

test('a later ad starts no loop', () => {
  const a = nextLoop(undefined, 'x,y', true, () => 'L1');
  const b = nextLoop(a.state, 'x,y', false, () => 'L2');
  expect(b.events).toEqual([]);
  expect(b.state).toBe(a.state);
});

test('an attempt that starts a loop yields loop_start, then the attempt with that loop id', () => {
  const o = new Outbox(mem());
  const state = record(o, undefined, 'x,y', true, { play: 'p1', booking: 'x', event: 'attempt' }, { at: 5000, m: 0, s: 'S' }, () => 'L1');
  expect(state).toEqual({ id: 'L1', key: 'x,y' });
  expect(o.batch(10, 5000).map(({ age, ...e }) => e)).toEqual([
    { event: 'loop_start', loop: 'L1' },
    { play: 'p1', booking: 'x', event: 'attempt', loop: 'L1' },
  ]);
});

test('a loop cut off by an empty list is not finished when the same list returns', () => {
  const a = nextLoop(undefined, 'A', true, () => 'L1');
  const afterEmpty = undefined; // the list went to [] (or the screen unpaired): screen.ts drops the loop state
  expect(nextLoop(afterEmpty, 'A', true, () => 'L2').events).toEqual([{ event: 'loop_start', loop: 'L2' }]);
  expect(a.state).toBeDefined();
});

test('trims during an in-flight batch do not make confirm remove unsent events', () => {
  const o = new Outbox(mem(), 3);
  o.add(ev('a')); o.add(ev('b')); o.add(ev('c'));
  const sent = o.batch(2, 0); // a, b in flight
  o.add(ev('d')); o.add(ev('e')); // cap 3: a and b are trimmed
  o.confirm(sent.length);
  expect(o.batch(10, 0).map(e => e.event)).toEqual(['c', 'd', 'e']);
});

const filled = (n: number) => { const o = new Outbox(mem(), 10_000); for (let i = 0; i < n; i++) o.add(ev('e' + i)); return o; };
const run = (o: Outbox, statuses: number[], same = () => true) => {
  const calls: number[] = []; const logs: string[] = [];
  const p = uploadAll(o, async evs => {
    calls.push(evs.length);
    const status = statuses.shift() ?? 200;
    if (status === 401) throw new Error('not paired');
    return { status, ok: status >= 200 && status < 300 };
  }, same, () => 0, l => logs.push(l));
  return { p, calls, logs };
};
const left = (o: Outbox) => o.batch(10_000, 0).length;

test('200 confirms; a short batch stops', async () => {
  const o = filled(3); const r = run(o, [200]);
  await r.p;
  expect(r.calls).toEqual([3]); expect(left(o)).toBe(0);
});

test('a full batch continues until a short one', async () => {
  const o = filled(1100); const r = run(o, []);
  await r.p;
  expect(r.calls).toEqual([500, 500, 100]); expect(left(o)).toBe(0);
});

test.each([400, 413, 422])('%i drops the batch and logs it', async status => {
  const o = filled(2); const r = run(o, [status]);
  await r.p;
  expect(left(o)).toBe(0); expect(r.logs[0]).toMatch(String(status));
});

test.each([403, 500, 503, 504])('%i keeps the events', async status => {
  const o = filled(2); const r = run(o, [status]);
  await expect(r.p).rejects.toThrow(String(status));
  expect(left(o)).toBe(2);
});

test('a bad token propagates and keeps the events', async () => {
  const o = filled(2); const r = run(o, [401]);
  await expect(r.p).rejects.toThrow('not paired');
  expect(left(o)).toBe(2);
});

test('a pairing changed during the upload confirms nothing', async () => {
  const o = filled(2); const r = run(o, [200], () => false);
  await r.p;
  expect(left(o)).toBe(2);
});

test('a list set while idle keeps the loop its first ad opens; a loop cut off by the refresh is dropped', () => {
  const box = new Outbox(mem());
  let loop: LoopState;
  const idle = { // like the player: set while idle, the first ad's attempt is raised at once
    set playlist(_: unknown) { loop = record(box, loop, 'b1', true, { play: 'p', booking: 'b1', event: 'attempt' }, { at: 0, m: 0, s: 'S' }, () => 'L-new'); },
  };
  loop = { id: 'L-old', key: 'b1' };
  restart(idle, [], () => { loop = undefined; });
  expect(loop).toEqual({ id: 'L-new', key: 'b1' }); // opened by the attempt, not wiped after it
  expect(box.batch(10, 0).map(e => e.event)).toEqual(['loop_start', 'attempt']); // L-old never ended
});

test('events this page recorded are re-timed when its clock jumps; m and s are never sent', () => {
  const o = new Outbox(mem());
  record(o, undefined, 'x', false, { play: 'p1', event: 'view' }, { at: 1_000, m: 1_000, s: 'S' }, () => 'L');
  o.add({ ...ev('view', 1_000), play: 'p0' }); // another page's
  o.retime('S', 500_000);
  const b = o.batch(10, 501_000);
  expect(b.map(e => e.age)).toEqual([0, 500]);
  for (const e of b) { expect(e).not.toHaveProperty('m'); expect(e).not.toHaveProperty('s'); }
});

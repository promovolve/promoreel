import { beforeEach, expect, test } from 'vitest';
import { Periods } from './periods';

const mem = () => { let v: string | null = null; return { get: () => v, set: (x: string) => { v = x; } }; };
const st = (at: number, s = 'S') => ({ at, m: at, s });
let n = 0;
const id = () => `P${++n}`;
beforeEach(() => { n = 0; });

test('a change of kind ends one period and begins the next; an open one is not sent', () => {
  const p = new Periods(mem());
  p.begin('saved', st(0), id);
  p.begin('saved', st(5_000), id); // same kind: no new period
  p.begin('own', st(10_000), id);
  expect(p.batch(20_000)).toEqual([{ id: 'P1', kind: 'saved', start_age: 20, end_age: 10 }]);
  p.end(st(15_000));
  expect(p.batch(20_000)).toEqual([
    { id: 'P1', kind: 'saved', start_age: 20, end_age: 10 },
    { id: 'P2', kind: 'own', start_age: 10, end_age: 5 },
  ]);
});

test('a period left open by a power cut ends at its last touch', () => {
  const s = mem();
  const p = new Periods(s);
  p.begin('saved', st(0), id);
  p.touch(st(30_000));
  const after = new Periods(s);
  after.reopen();
  expect(after.batch(60_000)).toEqual([{ id: 'P1', kind: 'saved', start_age: 60, end_age: 30 }]);
});

test('confirm removes only the periods named', () => {
  const p = new Periods(mem());
  p.begin('saved', st(0), id);
  p.begin('own', st(1_000), id);
  p.begin('none', st(2_000), id);
  p.end(st(3_000));
  p.confirm(['P2']);
  expect(p.batch(3_000).map(x => x.id)).toEqual(['P1', 'P3']);
});

test('retime moves this page’s times; clear forgets everything', () => {
  const p = new Periods(mem());
  p.begin('saved', st(0), id);
  p.end(st(1_000));
  p.retime('S', 100_000);
  expect(p.batch(102_000)).toEqual([{ id: 'P1', kind: 'saved', start_age: 2, end_age: 1 }]);
  p.clear();
  expect(p.batch(0)).toEqual([]);
});

test('a reload during an outage continues its period rather than splitting it', () => {
  const s = mem();
  new Periods(s).begin('saved', st(0), id); // dropped, then reloaded before the first touch
  const after = new Periods(s);
  after.reopen();
  after.begin('saved', st(5_000), id);
  after.end(st(9_000));
  expect(after.batch(9_000)).toEqual([{ id: 'P1', kind: 'saved', start_age: 9, end_age: 0 }]);
});

test('once sent, or after a long gap, the next outage is a period of its own', () => {
  const s = mem();
  new Periods(s).begin('saved', st(0), id);
  const sent = new Periods(s);
  sent.reopen();
  sent.batch(1_000); // handed to an upload: confirming it must not drop a continued period
  sent.begin('saved', st(2_000), id);
  const late = new Periods(mem());
  late.begin('own', st(0), id);
  late.reopen();
  late.begin('own', st(120_000), id);
  expect([sent.batch(3_000).length, late.batch(130_000).length]).toEqual([1, 1]);
});

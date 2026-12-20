import { expect, test, vi } from 'vitest';
import type { Ad } from '../../../../cuelay/src/player/slot';
import { fixture } from '../../../../cuelay/src/creative/fixture';
import { parseWidget, type Entry, type Widget } from './entry';
import { widget } from './fixture';
import { Sequence } from './sequence';

const ad = (booking: string): Ad => ({ videoUrl: `https://cdn.example/${booking}.mp4`, creative: fixture(), adParameters: '{}', booking });
const W = parseWidget(widget());

/** A fake screen: what the sequence asked for, a widget's `done` to call, and timers run by hand. */
function screen(entries: Entry[]) {
  const calls: unknown[] = [];
  let done: (() => void) | undefined;
  const timers = new Map<number, () => void>();
  let n = 0;
  const state = { playing: false };
  const s = new Sequence(entries, {
    playing: () => state.playing,
    setPlaylist: ads => calls.push(ads.map(a => a.booking)),
    showWidget: (w: Widget, d) => { calls.push(w.widget); done = d; return () => calls.push('stopped'); },
    hidePlayer: h => calls.push(h ? 'hide' : 'show'),
    setTimer: (f, ms) => { timers.set(++n, f); calls.push(`timer ${ms}`); return n; },
    clearTimer: t => { timers.delete(t as number); },
  });
  return { s, calls, state, done: () => done!(), fire: () => { const f = [...timers.values()]; timers.clear(); f.forEach(g => g()); } };
}

test('no widgets: the whole list goes to the player once', () => {
  const { s, calls } = screen([ad('a'), ad('b')]);
  s.start();
  s.onPlay({ index: 1, event: 'attempt' });
  s.onPlay({ index: 1, event: 'complete' });
  expect(calls).toEqual([['a', 'b']]);
});

test('a widget comes after its run ends', () => {
  const { s, calls, done } = screen([ad('a'), ad('b'), W]);
  s.start();
  s.onPlay({ index: 0, event: 'attempt' });
  s.onPlay({ index: 0, event: 'complete' });
  s.onPlay({ index: 1, event: 'attempt' });
  expect(calls).toEqual([['a', 'b'], [], 'timer 33000']);
  s.onPlay({ index: 1, event: 'complete' });
  expect(calls.slice(3)).toEqual(['hide', 'weather']);
  done();
  expect(calls.slice(5)).toEqual(['show', ['a', 'b']]);
});

test('an ad that ends without complete still hands over', () => {
  const { s, calls, fire } = screen([ad('a'), W]);
  s.start();
  s.onPlay({ index: 0, event: 'attempt' });
  fire();
  expect(calls).toEqual([['a'], [], 'timer 33000', 'hide', 'weather']);
  s.onPlay({ index: 0, event: 'complete' }); // late: already handed over
  expect(calls).toHaveLength(5);
});

test('only widgets repeat without the player', () => {
  const { s, calls, done } = screen([W]);
  s.start();
  done();
  done();
  expect(calls).toEqual(['hide', 'weather', 'show', 'hide', 'weather', 'show', 'hide', 'weather']);
});

test('the runs either side of going round play as one', () => {
  const { s, calls, done } = screen([ad('a'), W, ad('b')]);
  s.start();
  s.onPlay({ index: 0, event: 'attempt' });
  s.onPlay({ index: 0, event: 'error' });
  done();
  expect(calls.slice(-1)).toEqual([['b', 'a']]);
  s.onPlay({ index: 1, event: 'attempt' });
  s.onPlay({ index: 1, event: 'complete' });
  done();
  expect(calls.slice(-1)).toEqual([['b', 'a']]);
});

test('stopped, the widget is taken down and the player shown', () => {
  const { s, calls } = screen([W]);
  s.start();
  s.stop();
  expect(calls).toEqual(['hide', 'weather', 'stopped', 'show']);
});

test('a widget waits for the ad still playing when a new list arrives', () => {
  const { s, calls, state, fire } = screen([W, ad('a')]);
  state.playing = true;
  s.start();
  fire();
  expect(calls).toEqual(['timer 1000', 'timer 1000']);
  state.playing = false;
  fire();
  expect(calls.slice(2)).toEqual(['hide', 'weather']);
});

test('the timer waits while the ad still plays', () => {
  const { s, calls, state, fire } = screen([ad('a'), W]);
  s.start();
  s.onPlay({ index: 0, event: 'attempt' });
  state.playing = true;
  fire();
  fire();
  expect(calls).toEqual([['a'], [], 'timer 33000', 'timer 1000', 'timer 1000']);
  s.onPlay({ index: 0, event: 'complete' }); // the awaited play ends: at once
  expect(calls.slice(5)).toEqual(['hide', 'weather']);
  fire(); // its re-check was cleared
  expect(calls).toHaveLength(7);
});

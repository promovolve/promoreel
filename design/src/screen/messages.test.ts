import { expect, test } from 'vitest';
import { showing, type Message } from './messages';

const texts = (all: Message[], now: number) => { const { up, ...rest } = showing(all, now); return { ...rest, texts: up.map(u => u.text) }; };
const m = (text: string, from: Message['from'], full: boolean, until = 1000): Message => ({ id: text, from, kind: 'danger', text, full, until, by: '', at: '' });

test('nothing up', () => {
  expect(showing([], 0)).toEqual({ full: false, up: [], next: undefined });
});

test('a full-screen message hides every strip, whoever sent it', () => {
  expect(texts([m('op', 'operator', false), m('fire', 'owner', true)], 0)).toEqual({ full: true, texts: ['fire'], next: 1000 });
});

test('the operator’s and the owner’s shown the same way are both up, the operator’s first', () => {
  expect(texts([m('quake', 'operator', true), m('fire', 'owner', true)], 0).texts).toEqual(['quake', 'fire']);
});

test('of an owner’s two, the first (its venue’s)', () => {
  expect(texts([m('venue', 'owner', false), m('all', 'owner', false)], 0).texts).toEqual(['venue']);
});

test('one that ended is gone and the next takes over', () => {
  const all = [m('venue', 'owner', true, 500), m('all', 'owner', true, 900), m('op', 'operator', false, 2000)];
  expect(texts(all, 0)).toEqual({ full: true, texts: ['venue'], next: 500 });
  expect(texts(all, 500)).toEqual({ full: true, texts: ['all'], next: 900 });
  expect(texts(all, 900)).toEqual({ full: false, texts: ['op'], next: 2000 });
  expect(showing(all, 2000)).toEqual({ full: false, up: [], next: undefined });
});

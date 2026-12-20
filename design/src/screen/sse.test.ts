import { expect, test } from 'vitest';
import { parseSse, readSse } from './sse';

const changed = { name: 'changed', data: '{}' };

test('a complete event is named, with its data', () => {
  expect(parseSse('event: changed\ndata: {}\n\n')).toEqual({ events: [changed], rest: '' });
  expect(parseSse('event: scanned\ndata: {"booking":"b1"}\n\n').events).toEqual([{ name: 'scanned', data: '{"booking":"b1"}' }]);
});

test('an event split across chunks waits for its end', () => {
  const first = parseSse('event: changed\ndata: {}\n\nevent: chan');
  expect(first).toEqual({ events: [changed], rest: 'event: chan' });
  expect(parseSse(first.rest + 'ged\ndata: {}\n\n')).toEqual({ events: [changed], rest: '' });
});

test('a heartbeat is no event, an unnamed one is a message, and data lines join', () => {
  expect(parseSse(': ping\n\n').events).toEqual([]);
  expect(parseSse('data: x\ndata:y\n\n').events).toEqual([{ name: 'message', data: 'x\ny' }]);
});

test('CRLF line ends work too', () => {
  expect(parseSse('event: changed\r\ndata: {}\r\n\r\n')).toEqual({ events: [changed], rest: '' });
});

const body = (chunks: string[], hang: boolean) => new ReadableStream<Uint8Array<ArrayBuffer>>({
  start(c) { for (const s of chunks) c.enqueue(new TextEncoder().encode(s)); if (!hang) c.close(); },
});

test('readSse hands over each event and ends with the stream', async () => {
  const seen: [string, string][] = [];
  await readSse(body(['event: scanned\ndata: {"booking":"b1"}\n\n', ': ping\n\n'], false), 1000, (n, d) => { seen.push([n, d]); });
  expect(seen).toEqual([['scanned', '{"booking":"b1"}']]);
});

test('readSse gives up on a stream that goes silent', async () => {
  const seen: string[] = [];
  await expect(readSse(body(['event: changed\ndata: {}\n\n'], true), 50, n => { seen.push(n); })).rejects.toThrow(/no data/);
  expect(seen).toEqual(['changed']);
});

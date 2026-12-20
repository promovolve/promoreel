// Server-sent events read through fetch, so the screen's token can travel in a header: EventSource can't send one.

export type SseEvent = { name: string; data: string };

/** The complete events in `buffer`, each with its name ('message' when unnamed) and its data lines joined by
 *  newlines; heartbeat comments are none. `rest` is the unfinished tail to prepend to the next chunk. */
export function parseSse(buffer: string): { events: SseEvent[]; rest: string } {
  const blocks = buffer.replace(/\r\n/g, '\n').split('\n\n');
  const rest = blocks.pop() ?? '';
  const events: SseEvent[] = [];
  for (const block of blocks) {
    const lines = block.split('\n').filter(l => l && !l.startsWith(':'));
    if (!lines.length) continue;
    const field = (l: string, f: string) => l.slice(f.length + 1).replace(/^ /, '');
    const name = lines.filter(l => l.startsWith('event:')).map(l => field(l, 'event')).pop();
    const data = lines.filter(l => l.startsWith('data:')).map(l => field(l, 'data')).join('\n');
    events.push({ name: name || 'message', data });
  }
  return { events, rest };
}

/** Reads an event stream to its end, handing each event's name and data to `onEvent`. Throws when nothing, not even a
 *  heartbeat, arrives for `idleMs`: a half-open connection after a network blip never ends on its own. */
export async function readSse(
  body: ReadableStream<Uint8Array<ArrayBuffer>>, idleMs: number, onEvent: (name: string, data: string) => Promise<void> | void,
): Promise<void> {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = '', silent = false, timer: ReturnType<typeof setTimeout> | undefined;
  try {
    for (;;) {
      timer = setTimeout(() => { silent = true; void reader.cancel(); }, idleMs);
      const { done, value } = await reader.read();
      clearTimeout(timer);
      if (silent) throw new Error(`no data for ${idleMs / 1000} s`);
      if (done) return;
      const parsed = parseSse(rest + value);
      rest = parsed.rest;
      for (const e of parsed.events) await onEvent(e.name, e.data);
    }
  } finally {
    clearTimeout(timer);
  }
}

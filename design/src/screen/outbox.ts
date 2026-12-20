// Play events a screen has raised and not yet had confirmed. Kept in storage so a reload or an outage loses none.
import { retime, type Stamp } from './clock';

/** `m`, `s`: the steady clock and page an event was recorded with, so a jump of the wall clock re-times it; never sent. */
export type Wire = { play?: string; booking?: string; loop?: string; event: string; position?: number; reason?: string; at: number; m?: number; s?: string };

export class Outbox {
  private list: Wire[];
  private trimmed = 0; // oldest events the cap dropped since the last batch: that batch's front is gone
  constructor(private store: { get(): string | null; set(v: string): void }, private cap = 20_000) {
    try { const v = JSON.parse(store.get() ?? '[]'); this.list = Array.isArray(v) ? v : []; } catch { this.list = []; }
  }
  private save(): void {
    try { this.store.set(JSON.stringify(this.list)); } catch { /* storage full or private: memory still holds them */ }
  }
  add(e: Wire): void {
    this.list.push(e);
    if (this.list.length > this.cap) { const k = this.list.length - this.cap; this.list.splice(0, k); this.trimmed += k; }
    this.save();
  }
  /** The oldest `max` events, each with its age in whole seconds at `now`. Nothing leaves until confirmed. */
  batch(max: number, now: number): (Omit<Wire, 'at'> & { age: number })[] {
    this.trimmed = 0;
    return this.list.slice(0, max).map(({ at, m: _m, s: _s, ...e }) => ({ ...e, age: Math.max(0, Math.round((now - at) / 1000)) }));
  }
  confirm(n: number): void { this.list.splice(0, Math.max(0, n - this.trimmed)); this.trimmed = 0; this.save(); }
  clear(): void { this.list = []; this.trimmed = 0; this.save(); }
  /** This page's events, timed again from its steady clock and the corrected offset. */
  retime(session: string, offset: number): void {
    this.list = this.list.map(e => (e.m === undefined || e.s === undefined ? e : { ...e, at: retime({ at: e.at, m: e.m, s: e.s }, session, offset).at }));
    this.save();
  }
}

export type LoopState = { id: string; key: string } | undefined;

/** An ad start: the list's first ad opens a loop, and closes the previous one if it ran the same list through. */
export function nextLoop(state: LoopState, key: string, isFirst: boolean, newId: () => string):
  { state: LoopState; events: { event: 'loop_start' | 'loop_end'; loop: string }[] } {
  if (!isFirst) return { state, events: [] };
  const events: { event: 'loop_start' | 'loop_end'; loop: string }[] = [];
  if (state && state.key === key) events.push({ event: 'loop_end', loop: state.id });
  const id = newId();
  events.push({ event: 'loop_start', loop: id });
  return { state: { id, key }, events };
}

/** What the player raised: an attempt may open a loop first, and goes out with that loop's id like any other event. */
export function record(box: Outbox, state: LoopState, key: string, isFirst: boolean,
  d: { play: string; booking?: string; event: string; position?: number; reason?: string }, st: Stamp, newId: () => string): LoopState {
  const { at, m, s } = st;
  let next = state;
  if (d.event === 'attempt') {
    const r = nextLoop(state, key, isFirst, newId);
    next = r.state;
    for (const l of r.events) box.add({ ...l, at, m, s });
  }
  box.add({ play: d.play, booking: d.booking, event: d.event, position: d.position, reason: d.reason, loop: next?.id, at, m, s });
  return next;
}

/**
 * Sends batches until one comes back short. `send` resolves with the HTTP status and throws for a bad token.
 * 200 confirms; 400/413/422 confirm and log (a poison batch must not block the queue); anything else throws and keeps them.
 * `same` says whether this is still the pairing the upload began under: if not, the batch is no longer the outbox's to confirm.
 */
export async function uploadAll(box: Outbox, send: (events: ReturnType<Outbox['batch']>) => Promise<{ status: number; ok: boolean }>,
  same: () => boolean, now: () => number, log: (line: string) => void, max = 500): Promise<void> {
  for (;;) {
    const events = box.batch(max, now());
    if (!events.length) return;
    const r = await send(events);
    if (!same()) return;
    if (r.status === 400 || r.status === 413 || r.status === 422) log(`upload refused (HTTP ${r.status}), ${events.length} event(s) dropped`);
    else if (!r.ok) throw new Error(`/screen/plays: HTTP ${r.status}`);
    box.confirm(events.length);
    if (events.length < max) return;
  }
}

/** A new list takes over: the player starts over, so a loop cut off here is never finished, however alike the list.
 *  The reset goes first: set while idle, the player raises its first attempt at once, and that opens a loop `reset` must not wipe. */
export function restart(player: { playlist: unknown }, ads: unknown, reset: () => void): void {
  reset();
  player.playlist = ads;
}

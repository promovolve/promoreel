// When a screen had no connection and what it played meanwhile, kept until Promoreel confirms it: the スクリーン tab shows
// them. An open period's end moves on with each touch, so one a power cut left open ends where it was last seen.
import { retime, type Stamp } from './clock';
import type { Kind } from './saved';

export type Period = { id: string; kind: Kind; start: Stamp; end: Stamp; open?: boolean };

export class Periods {
  private list: Period[];
  private reopened?: Period; // the outage a reload cut into: the next begin continues it, until it is sent
  constructor(private store: { get(): string | null; set(v: string): void }) {
    try { const v = JSON.parse(store.get() ?? '[]'); this.list = Array.isArray(v) ? v : []; } catch { this.list = []; }
  }
  private save(): void { try { this.store.set(JSON.stringify(this.list)); } catch { /* full: memory keeps them */ } }
  private get current(): Period | undefined { const p = this.list[this.list.length - 1]; return p?.open ? p : undefined; }

  /** Opens a period of `kind`; an open one of another kind ends here first. The same kind: nothing changes. */
  begin(kind: Kind, at: Stamp, newId: () => string): void {
    const c = this.current;
    if (c?.kind === kind) return;
    if (c) { c.end = at; delete c.open; }
    const r = this.reopened;
    this.reopened = undefined;
    if (!c && r?.kind === kind && at.at >= r.end.at && at.at - r.end.at < 60_000) { r.open = true; r.end = at; this.save(); return; }
    this.list.push({ id: newId(), kind, start: at, end: at, open: true });
    this.save();
  }
  touch(at: Stamp): void { const c = this.current; if (c) { c.end = at; this.save(); } }
  end(at: Stamp): void { const c = this.current; if (c) { c.end = at; delete c.open; this.save(); } }
  /** On a page's start: a period an earlier page left open ends at its last touch. */
  reopen(): void { const c = this.current; if (c) { delete c.open; this.reopened = c; this.save(); } }
  retime(session: string, offset: number): void {
    for (const p of this.list) { p.start = retime(p.start, session, offset); p.end = retime(p.end, session, offset); }
    this.save();
  }
  /** The ended periods, ages in whole seconds at `now`. */
  batch(now: number): { id: string; kind: Kind; start_age: number; end_age: number }[] {
    this.reopened = undefined;
    const age = (st: Stamp) => Math.max(0, Math.round((now - st.at) / 1000));
    return this.list.filter(p => !p.open).map(p => ({ id: p.id, kind: p.kind, start_age: age(p.start), end_age: age(p.end) }));
  }
  confirm(ids: string[]): void { const gone = new Set(ids); this.list = this.list.filter(p => !gone.has(p.id)); this.save(); }
  clear(): void { this.list = []; this.save(); }
}

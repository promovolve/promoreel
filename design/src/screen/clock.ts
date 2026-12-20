// A screen's two clocks. The wall clock may be wrong after a power cut (a Fire TV has no time until it is online)
// and jump when it is set; the steady clock (performance.now) never jumps but starts over with the page. Each
// thing a screen records keeps both, so when the wall clock jumps what this page recorded is re-timed from it.
import { newPlayId } from '../../../../cuelay/src/player/play-events'; // randomUUID is missing on plain http

export type Stamp = { at: number; m: number; s: string };

const JUMP_MS = 60_000;

export class Clock {
  private offset: number;
  constructor(private wall = Date.now, private mono = () => performance.now(), readonly session: string = newPlayId()) {
    this.offset = wall() - mono();
  }
  stamp(): Stamp { return { at: this.wall(), m: this.mono(), s: this.session }; }
  /** The new offset (wall − steady) when the wall clock moved by over a minute since the last; else undefined. */
  jumped(): number | undefined {
    const o = this.wall() - this.mono();
    if (Math.abs(o - this.offset) <= JUMP_MS) return undefined;
    this.offset = o;
    return o;
  }
}

/** The stamp's wall time from the steady clock and the corrected offset, if this page made it. */
export function retime(st: Stamp, session: string, offset: number): Stamp {
  return st.s === session ? { ...st, at: st.m + offset } : st;
}

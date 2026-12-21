// What a list with widgets plays in turn: Cuelay plays each run of ads between widgets, the screen draws each widget.
// Cuelay is told only lists: the run, and, once the run's last ad is up, an empty one, so it goes idle after that ad.
import { nextIndex, type Ad } from '../../../../cuelay/src/player/slot';
import { isWidget, type Entry, type Widget } from './entry';

type Io = {
  setPlaylist(ads: Ad[]): void;
  showWidget(w: Widget, done: () => void): () => void;
  hidePlayer(hidden: boolean): void;
  playing(): boolean; // the player still has an ad up
  setTimer(f: () => void, ms: number): unknown;
  clearTimer(t: unknown): void;
};

const GRACE_S = 3; // an ad that stops itself raises no complete: its run ends this long after the ad's length
const RECHECK_MS = 1000; // a widget waiting for an ad still up looks again this often

export class Sequence {
  /** The entry last up. The list fetched after this one carries on from it: started over each time, its first ad
   *  would play more than the others. */
  last: { index: number; booking: string | undefined } | undefined;
  private steps: (Ad[] | Widget)[] = [];
  private from: number[] = []; // each step's first entry
  private run: Ad[] = []; // what the player was last given to play,
  private base = 0; // and the entry it starts at
  private wrap = 0; // where the steps start again
  private i = 0;
  private ending = false; // the run's last ad is up
  private timer: unknown;
  private hide: (() => void) | undefined; // takes the widget on screen down
  private widgets: boolean;

  constructor(private entries: Entry[], private io: Io, last?: Sequence['last']) {
    this.last = entries.length ? last : undefined;
    this.widgets = entries.some(isWidget);
    entries.forEach((e, i) => {
      const step = this.steps.at(-1);
      if (!isWidget(e) && Array.isArray(step)) { step.push(e); return; }
      this.steps.push(isWidget(e) ? e : [e]);
      this.from.push(i);
    });
    // Going round, the last run and the first are one: Cuelay starts a list at its first ad only when idle
    const first = this.steps[0], end = this.steps.at(-1);
    if (this.steps.length > 1 && Array.isArray(first) && Array.isArray(end)) { end.push(...first); this.wrap = 1; }
  }

  start(): void {
    if (!this.widgets) { this.run = this.entries as Ad[]; this.io.setPlaylist(this.run); return; } // no widget: Cuelay loops the list itself, as ever
    const at = nextIndex(this.entries as Ad[], this.last); // as Cuelay carries on in a new list; a widget has no booking, like own videos
    const step = this.from.filter(f => f <= at).length - 1;
    this.unplayed(() => this.go(step, at - this.from[step])); // a new list waits for the ad the player has up
  }

  /** What the player raised, for the ad at `index` of the list it was last given. */
  onPlay(d: { index?: number; event: string }): void {
    const { run } = this;
    if (d.index === undefined || !run[d.index]) return;
    if (d.event === 'attempt') this.last = { index: (this.base + d.index) % this.entries.length, booking: run[d.index].booking };
    if (!this.widgets || !Array.isArray(this.steps[this.i]) || d.index !== run.length - 1) return;
    if (d.event === 'attempt' && !this.ending) {
      this.ending = true;
      this.io.setPlaylist([]);
      this.timer = this.io.setTimer(() => this.unplayed(() => this.next()), (run[run.length - 1].creative.duration + GRACE_S) * 1000);
    } else if (this.ending && (d.event === 'complete' || d.event === 'error')) this.next();
  }

  stop(): void {
    this.io.clearTimer(this.timer);
    if (this.hide) { this.hide(); this.hide = undefined; this.io.hidePlayer(false); }
    this.steps = [];
  }

  /** `f` once the player has no ad up: a widget never covers an ad, which would be recorded as played unseen. */
  private unplayed(f: () => void): void {
    if (this.io.playing()) this.timer = this.io.setTimer(() => this.unplayed(f), RECHECK_MS);
    else f();
  }

  private next(): void { this.go(this.i + 1 < this.steps.length ? this.i + 1 : this.wrap); }

  /** Step `i`, a run from its ad `skip` on. */
  private go(i: number, skip = 0): void {
    this.i = i;
    this.ending = false;
    this.io.clearTimer(this.timer);
    const step = this.steps[i];
    if (!step) return; // stopped
    this.base = this.from[i] + skip;
    if (Array.isArray(step)) { this.run = step.slice(skip); return this.io.setPlaylist(this.run); }
    this.last = { index: this.base, booking: undefined };
    this.io.hidePlayer(true);
    this.hide = this.io.showWidget(step, () => { this.hide = undefined; this.io.hidePlayer(false); this.next(); });
  }
}

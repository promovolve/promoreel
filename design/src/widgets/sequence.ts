// What a list with widgets plays in turn: Cuelay plays each run of ads between widgets, the screen draws each widget.
// Cuelay is told only lists: the run, and, once the run's last ad is up, an empty one, so it goes idle after that ad.
import type { Ad } from '../../../../cuelay/src/player/slot';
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
  private steps: (Ad[] | Widget)[] = [];
  private wrap = 0; // where the steps start again
  private i = 0;
  private ending = false; // the run's last ad is up
  private timer: unknown;
  private hide: (() => void) | undefined; // takes the widget on screen down
  private widgets: boolean;

  constructor(private entries: Entry[], private io: Io) {
    this.widgets = entries.some(isWidget);
    for (const e of entries) {
      const last = this.steps.at(-1);
      if (isWidget(e)) this.steps.push(e);
      else if (Array.isArray(last)) last.push(e);
      else this.steps.push([e]);
    }
    // Going round, the last run and the first are one: Cuelay starts a list at its first ad only when idle
    const first = this.steps[0], end = this.steps.at(-1);
    if (this.steps.length > 1 && Array.isArray(first) && Array.isArray(end)) { end.push(...first); this.wrap = 1; }
  }

  start(): void {
    if (!this.widgets) this.io.setPlaylist(this.entries as Ad[]); // no widget: Cuelay loops the list itself, as ever
    else if (Array.isArray(this.steps[0])) this.go(0);
    else this.unplayed(() => this.go(0)); // a new list's widget waits for the ad the player has up
  }

  /** What the player raised, for the ad at `index` of the list it was last given. */
  onPlay(d: { index?: number; event: string }): void {
    const run = this.steps[this.i];
    if (!this.widgets || !Array.isArray(run) || d.index !== run.length - 1) return;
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

  private go(i: number): void {
    this.i = i;
    this.ending = false;
    this.io.clearTimer(this.timer);
    const step = this.steps[i];
    if (!step) return; // stopped
    if (Array.isArray(step)) return this.io.setPlaylist(step);
    this.io.hidePlayer(true);
    this.hide = this.io.showWidget(step, () => { this.hide = undefined; this.io.hidePlayer(false); this.next(); });
  }
}

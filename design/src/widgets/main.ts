// The 番組表's preview: a list played as a screen plays it, widgets drawn into `host` between the ads, nothing recorded.
import type { Ad } from '../../../../cuelay/src/player/slot';
import { draw } from './draw';
import type { Entry } from './entry';
import { Sequence } from './sequence';

/** Whether Cuelay has an ad up: its open shadow root holds the ad's video until the ad is taken down (an ad that
 *  lengthened itself stays up past its video's end). */
export const playing = (player: HTMLElement): boolean => !!player.shadowRoot?.querySelector('video');

/** Plays `entries` until the returned stop is called. `host`: a positioned box over the player. */
export function playEntries(player: HTMLElement & { playlist: Ad[] | undefined }, host: HTMLElement, entries: Entry[]): () => void {
  const sequence = new Sequence(entries, {
    setPlaylist: ads => { player.playlist = ads; },
    showWidget: (w, done) => draw(host, w, () => {}, done),
    // hidden, not taken out of the layout: an ad still running under a widget plays on to its end
    hidePlayer: hidden => { player.style.visibility = hidden ? 'hidden' : ''; },
    playing: () => playing(player),
    setTimer: (f, ms) => setTimeout(f, ms),
    clearTimer: t => clearTimeout(t as ReturnType<typeof setTimeout>),
  });
  const heard = (e: Event) => sequence.onPlay((e as CustomEvent<{ index?: number; event: string }>).detail);
  player.addEventListener('cuelay-play', heard);
  sequence.start();
  return () => { player.removeEventListener('cuelay-play', heard); sequence.stop(); player.playlist = []; };
}

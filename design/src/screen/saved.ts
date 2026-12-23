// A venue screen's last list, kept so a restart with no network still plays: what of it may play depends on
// whether it is still current. Advertisers booked the hours it was for, so once those are over only the owner's own
// videos (no booking) play.
import type { Message } from './messages';
import { fresh, isWidget, type Entry } from '../widgets/entry';

/** A list this old plays nothing: a screen gone a week (offline, or where it isn't allowed) stops, as its files go. */
export const MAX_AGE_MS = 7 * 86_400_000;

/** `at`: when it came, by this device's clock; `until`: `at` plus the seconds the server said it lasts. */
export type Saved = { ads: Entry[]; at: number; until: number; name?: string; messages?: Message[] }; // name: shown when nothing plays
/** What a screen plays with no connection: its saved list, only its own videos, or nothing. */
export type Kind = 'saved' | 'own' | 'none';

/** A clock before `at` (a device that lost power and its time) counts as out of date too. */
export function playable(s: Saved | undefined, now: number): { ads: Entry[]; kind: Kind } {
  if (!s || now - s.at >= MAX_AGE_MS) return { ads: [], kind: 'none' };
  const current = s.ads.filter(a => !isWidget(a) || fresh(a, now)); // today's forecast, the last day's news
  if (s.at <= now && now < s.until) return { ads: current, kind: 'saved' };
  const own = current.filter(a => isWidget(a) || a.booking === undefined);
  return own.length ? { ads: own, kind: 'own' } : { ads: [], kind: 'none' };
}

export class SavedList {
  constructor(private store: { get(): string | null; set(v: string): void }) {}
  get(): Saved | undefined {
    try {
      const v = JSON.parse(this.store.get() ?? 'null') as Saved | null;
      return v && Array.isArray(v.ads) && typeof v.at === 'number' && typeof v.until === 'number' ? v : undefined;
    } catch { return undefined; }
  }
  put(s: Saved): void { try { this.store.set(JSON.stringify(s)); } catch { /* full or private: memory still plays it */ } }
  clear(): void { try { this.store.set('null'); } catch { /* as put */ } }
}

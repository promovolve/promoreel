// Promoreel's side of a screen's GET /screen/state and of its `scanned` events. No DOM here, so it is tested in Node.
import { checkAd } from '../../../../cuelay/src/player/slot';
import { parseWidget, type Entry } from '../widgets/entry';

/** A screen's state: its ads (widgets too; a bad one is skipped, with why), and when to fetch it again: the slot's midnight,
 *  `seconds` from now by the server's clock. `waiting`: its slot (`slotName`) isn't approved yet, or was not approved. */
export function parseScreenState(json: unknown): { ads: Entry[]; until: string; seconds: number; skipped: string[]; name: string; token?: string;
  waiting?: 'pending' | 'rejected'; slotName: string } {
  const s = json as { ads?: unknown; until?: unknown; seconds?: unknown; name?: unknown; token?: unknown; waiting?: unknown; slot_name?: unknown } | null;
  if (!Array.isArray(s?.ads)) throw new Error('screen: not a screen state (no ads list)');
  if (typeof s.until !== 'string') throw new Error('screen: no until');
  if (typeof s.seconds !== 'number' || !(s.seconds >= 0)) throw new Error('screen: no seconds');
  const ads: Entry[] = [], skipped: string[] = [];
  for (const a of s.ads) {
    try { ads.push(a && typeof a === 'object' && 'widget' in a ? parseWidget(a) : checkAd(a)); } catch (e) { skipped.push(e instanceof Error ? e.message : String(e)); }
  }
  return { ads, until: s.until, seconds: s.seconds, skipped, name: typeof s.name === 'string' ? s.name : '',
    token: typeof s.token === 'string' ? s.token : undefined, // a new one, once a day
    waiting: s.waiting === 'pending' || s.waiting === 'rejected' ? s.waiting : undefined,
    slotName: typeof s.slot_name === 'string' ? s.slot_name : '' };
}

/** A `scanned` event's data from the server: the booking scanned, and the seconds from the scan to its claim. */
export function parseScanned(data: string): { booking: string; age: number } {
  const d = JSON.parse(data) as { booking?: unknown; age?: unknown };
  if (typeof d.booking !== 'string') throw new Error('no booking');
  if (typeof d.age !== 'number' || !(d.age >= 0)) throw new Error('no age');
  return { booking: d.booking, age: d.age };
}

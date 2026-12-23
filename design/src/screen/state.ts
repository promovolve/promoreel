// Promoreel's side of a screen's GET /screen/state and of its `scanned` events. No DOM here, so it is tested in Node.
import { checkAd } from '../../../../cuelay/src/player/slot';
import { parseWidget, type Entry } from '../widgets/entry';
import { KINDS, type Message } from './messages';

export type Sent = Omit<Message, 'until'> & { seconds: number };
const isSent = (v: unknown): v is Sent => {
  const m = v as Partial<Record<keyof Sent, unknown>> | null;
  return typeof m?.id === 'string' && (m.from === 'operator' || m.from === 'owner') && typeof m.text === 'string'
    && KINDS.some(k => k === m.kind) && typeof m.by === 'string' && typeof m.at === 'string'
    && typeof m.full === 'boolean' && typeof m.seconds === 'number' && m.seconds >= 0;
};

/** A screen's state: its ads (widgets too; a bad one is skipped, with why), and when to fetch it again: the slot's midnight,
 *  `seconds` from now by the server's clock. `waiting`: its slot (`slotName`) isn't approved yet, or was not approved. */
export function parseScreenState(json: unknown): { ads: Entry[]; until: string; seconds: number; skipped: string[]; name: string; token?: string;
  waiting?: 'pending' | 'rejected'; slotName: string; messages: Sent[] } {
  const s = json as { ads?: unknown; until?: unknown; seconds?: unknown; name?: unknown; token?: unknown; waiting?: unknown; slot_name?: unknown; messages?: unknown } | null;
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
    slotName: typeof s.slot_name === 'string' ? s.slot_name : '',
    messages: Array.isArray(s.messages) ? s.messages.filter(isSent) : [] };
}

/** A `scanned` event's data from the server: the booking scanned, and the seconds from the scan to its claim. */
export function parseScanned(data: string): { booking: string; age: number } {
  const d = JSON.parse(data) as { booking?: unknown; age?: unknown };
  if (typeof d.booking !== 'string') throw new Error('no booking');
  if (typeof d.age !== 'number' || !(d.age >= 0)) throw new Error('no age');
  return { booking: d.booking, age: d.age };
}

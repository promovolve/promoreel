// The operator's and the owner's messages on a screen: which are up now. Decided here, not by Promoreel, so each
// ends on time without a connection too.

export const KINDS = ['danger', 'caution', 'info'] as const;
/** What one shows. `by`: its place or its owner, '' the operator's; `at`: when it was sent, HH:MM there. */
export type Bulletin = { kind: typeof KINDS[number]; text: string; by: string; at: string };

/** `until`: by this device's clock. */
export type Message = Bulletin & { id: string; from: 'operator' | 'owner'; full: boolean; until: number };

/** Of all sent, highest first (the operator's, then an owner's for the venue, then its for all): a full-screen one
 *  hides every strip, and each sender has one up. `next`: when to look again. */
export function showing(all: Message[], now: number): { full: boolean; up: Message[]; next: number | undefined } {
  const live = all.filter(m => m.until > now);
  const full = live.some(m => m.full);
  const up = live.filter((m, i) => m.full === full && live.findIndex(o => o.full === full && o.from === m.from) === i);
  return { full, up, next: live.length ? Math.min(...live.map(m => m.until)) : undefined };
}

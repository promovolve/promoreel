// The place an advertiser types, and how far the venues are from it. All in the browser: the page's server never sees it.
import { locate, metres, POSTCODE, type At, type Found, type Normalizer } from './pins';
export { metres };

export type Station = [name: string, lat: number, lng: number];
export type Near = At & { kind: Found['kind'] | 'station'; name: string };

/** A station's name as compared: one width, ヶ and が as ケ, no 駅 and no （by-name）. */
const plain = (name: string) => name.normalize('NFKC').replace(/\s/g, '').replace(/[ヶが]/g, 'ケ').replace(/\(.*/, '').replace(/駅$/, '');
export const stationName = (name: string) => (name.endsWith('駅') ? name : `${name}駅`);

/** A station, unless it is an address or a city's whole name: the address files read 大井町駅 as a town
 *  far off. Of several with the name, the one nearest any of `venues`. */
export async function findNear(text: string, normalize: Normalizer, stations: Station[], venues: At[]): Promise<Near | null> {
  const typed = text.trim().replace(POSTCODE, '');
  const name = plain(typed);
  if (!name) return null;
  const nearest = (at: At) => Math.min(...venues.map(v => metres(at, v)));
  const [found] = stations.filter(s => plain(s[0]) === name)
    .map(([name, lat, lng]) => ({ lat, lng, kind: 'station' as const, name: stationName(name) }))
    .map(at => ({ at, off: nearest(at) })).sort((a, b) => (a.off === b.off ? 0 : a.off - b.off));
  const address = await locate(typed, normalize);
  return address && (!found || address.name === typed) ? address : found?.at ?? null;
}

/** A distance as read: to 50 m, then to 100 m, then to a kilometre. */
export function far(m: number): string {
  const near = Math.max(50, Math.round(m / 50) * 50);
  return near < 1000 ? `${near} m` : `${(m / 1000).toFixed(m < 9950 ? 1 : 0)} km`;
}

export function suggest(text: string, names: string[]): string[] {
  const typed = text.trim();
  if (!typed) return [];
  const has = names.filter(n => n.includes(typed));
  return [...has.filter(n => n.startsWith(typed)), ...has.filter(n => !n.startsWith(typed))].slice(0, 20);
}

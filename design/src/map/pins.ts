// What the maps need from the page, without Leaflet.
import type { NormalizeResult } from '@geolonia/normalize-japanese-addresses';

export type Spot = { lat: number; lng: number; cards: HTMLElement[] };

/** The listed venues that have a pin; those at the same spot share one. */
export function spots(root: ParentNode): Spot[] {
  const at = new Map<string, Spot>();
  for (const card of root.querySelectorAll<HTMLElement>('li[data-lat]')) {
    const { lat, lng } = card.dataset;
    const key = `${lat},${lng}`;
    const spot = at.get(key) ?? { lat: Number(lat), lng: Number(lng), cards: [] };
    spot.cards.push(card);
    at.set(key, spot);
  }
  return [...at.values()];
}

type Normalizer = (address: string) => Promise<NormalizeResult>;
/** Where an address is; not `exact` when only its city was found. */
export type Found = { lat: number; lng: number; exact: boolean };
const LOOKUP_MS = 5000;

/** A venue form's address, prefecture first; '' until it has a prefecture and a city. */
export function addressOf(form: HTMLFormElement): string {
  const pref = form.querySelector<HTMLSelectElement>('[name=prefecture]')!;
  const [city, street] = ['city', 'street'].map(n => form.querySelector<HTMLInputElement>(`[name=${n}]`)!.value.trim());
  return pref.value && city ? pref.selectedOptions[0]!.text.trim() + city + street : '';
}

/** `address` on the map; null when it isn't found, the lookup fails or it takes too long. */
export async function locate(address: string, normalize: Normalizer): Promise<Found | null> {
  let timer: ReturnType<typeof setTimeout>;
  const slow = new Promise<null>(r => (timer = setTimeout(r, LOOKUP_MS, null)));
  try {
    const point = (await Promise.race([normalize(address), slow]))?.point;
    if (!point || point.level < 2) return null; // 1: the prefecture's capital
    return { lat: point.lat, lng: point.lng, exact: point.level > 2 };
  } catch {
    return null;
  } finally {
    clearTimeout(timer!);
  }
}

/** `run`, whose answer is undefined once a later call was made. */
export function latest<A, T>(run: (arg: A) => Promise<T>): (arg: A) => Promise<T | undefined> {
  let last = 0;
  return async arg => {
    const mine = ++last;
    const answer = await run(arg);
    return mine === last ? answer : undefined;
  };
}

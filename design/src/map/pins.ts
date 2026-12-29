// What the maps need from the page, without Leaflet.
import type { NormalizeResult } from '@geolonia/normalize-japanese-addresses';

export type Spot = { lat: number; lng: number; cards: HTMLElement[] };

/** The venues in sight that have a pin; those at the same spot share one. */
export function spots(root: ParentNode): Spot[] {
  const at = new Map<string, Spot>();
  for (const card of root.querySelectorAll<HTMLElement>('li[data-lat]:not([hidden])')) {
    const { lat, lng } = card.dataset;
    const key = `${lat},${lng}`;
    const spot = at.get(key) ?? { lat: Number(lat), lng: Number(lng), cards: [] };
    spot.cards.push(card);
    at.set(key, spot);
  }
  return [...at.values()];
}

export type Normalizer = (address: string) => Promise<NormalizeResult>;
export type At = { lat: number; lng: number };
/** Where an address is, and how closely: its own lot, or the middle of its town or city, by `name`. */
export type Found = At & { kind: 'lot' | 'town' | 'city'; name: string };
const LOOKUP_MS = 5000;

const box = (form: HTMLFormElement, name: string) => form.querySelector<HTMLInputElement>(`[name=${name}]`)!;
const prefectureOf = (form: HTMLFormElement) => {
  const pref = form.querySelector<HTMLSelectElement>('[name=prefecture]')!;
  return pref.value && pref.selectedOptions[0]!.text.trim();
};

/** A venue form's address, prefecture first; '' until it has a prefecture and a city. */
export function addressOf(form: HTMLFormElement): string {
  const [pref, city, street] = [prefectureOf(form), box(form, 'city').value.trim(), box(form, 'street').value.trim()];
  return pref && city ? pref + city + street : '';
}

export const POSTCODE = /^〒?\s*[\d０-９]{3}[-‐−―ー－][\d０-９]{4}\s*/;

/** Takes a postcode, and a prefecture or city already in its own box, off the front of the boxes after it. */
export function tidy(form: HTMLFormElement): void {
  const said = [prefectureOf(form)];
  for (const name of ['city', 'street']) {
    const field = box(form, name);
    let text = field.value.trim();
    // without its 〒 it may be a lot's number (245-1234 コーポ101), unless a prefecture or city follows
    const rest = text.replace(POSTCODE, '');
    if (text.startsWith('〒') || said.some(part => part && rest.startsWith(part))) text = rest;
    for (const part of said) if (part && text.startsWith(part) && text !== part) text = text.slice(part.length).trim();
    if (text !== field.value.trim()) field.value = text;
    said.push(text);
  }
}

/** `work`'s answer; null when it fails or takes too long. */
async function within<T>(work: Promise<T>): Promise<T | null> {
  let timer: ReturnType<typeof setTimeout>;
  const slow = new Promise<null>(r => (timer = setTimeout(r, LOOKUP_MS, null)));
  try {
    return await Promise.race([work, slow]);
  } catch {
    return null;
  } finally {
    clearTimeout(timer!);
  }
}

/** `address` on the map; null when it isn't found, the lookup fails or it takes too long. */
export async function locate(address: string, normalize: Normalizer): Promise<Found | null> {
  const found = await within(normalize(address));
  const point = found?.point;
  if (!point || point.level < 2) return null; // 1: the prefecture's capital
  const kind = point.level > 3 ? 'lot' : point.level > 2 ? 'town' : 'city';
  return { lat: point.lat, lng: point.lng, kind, name: (found.city ?? '') + (found.town ?? '') };
}

/** Metres between two spots, straight: a flat Earth is close enough for a city. */
export const metres = (a: At, b: At) => Math.hypot((b.lat - a.lat) * 111_000, (b.lng - a.lng) * 111_000 * Math.cos(a.lat * Math.PI / 180));

type Point = [lng: number, lat: number];
type City = { county?: string; city: string; ward?: string; point: Point };
type Town = { oaza_cho?: string; chome?: string; koaza?: string; point?: Point; csv_ranges?: Record<string, { start: number; length: number }> };
export type Place = { prefecture: string; city: string; town: string };
const NEAR_M = 300;
const TOWN_M = 5000; // no use asking for the lots of a town farther off: a pin at sea

/** The town at a spot, by its nearest known lot in the address files; null when none is near. The files'
 *  server learns the cities and towns around it, never the spot. Right for about 19 towns in 20. */
export function placeAt(lat: number, lng: number, base: string): Promise<Place | null> {
  const off = ([x, y]: Point) => metres({ lat, lng }, { lat: y, lng: x });
  const nearest = <T extends { point?: Point }>(all: T[], n: number) =>
    all.filter(t => t.point).sort((a, b) => off(a.point!) - off(b.point!)).slice(0, n);
  const get = async (path: string, init?: RequestInit) => {
    const r = await fetch(base + encodeURI(path), init);
    if (!r.ok) throw new Error(`${r.status}`);
    return r;
  };
  return within((async () => {
    const { data } = await (await get('.json')).json() as { data: { pref: string; cities: City[] }[] };
    const cities = nearest(data.flatMap(p => p.cities.map(c => (
      { point: c.point, prefecture: p.pref, city: (c.county ?? '') + c.city + (c.ward ?? '') }))), 3);
    const towns = nearest((await Promise.all(cities.map(async ({ prefecture, city }) => {
      const { data } = await (await get(`/${prefecture}/${city}.json`)).json() as { data: Town[] };
      return data.map(t => ({ ...t, prefecture, city, town: (t.oaza_cho ?? '') + (t.chome ?? '') + (t.koaza ?? '') }));
    }))).flat(), 8).filter(t => off(t.point!) < TOWN_M);
    const lots = (await Promise.all(towns.map(async ({ prefecture, city, town, csv_ranges = {} }) => {
      const kind = ['住居表示', '地番'].find(k => csv_ranges[k]);
      if (!kind) return [];
      const { start, length } = csv_ranges[kind]!;
      const r = await get(`/${prefecture}/${city}-${kind}.txt`, { headers: { Range: `bytes=${start}-${start + length - 1}` } });
      const sent = await r.arrayBuffer();
      const rows = new TextDecoder().decode(r.status === 206 ? sent : sent.slice(start, start + length)).split('\n');
      return rows.map(row => row.split(',')).filter(f => /^\d/.test(f[0]!) && f[3] && f[4])
        .map(f => ({ off: off([Number(f[3]), Number(f[4])]), place: { prefecture, city, town } }));
    }))).flat();
    const best = lots.reduce<typeof lots[number] | null>((a, b) => (a && a.off <= b.off ? a : b), null);
    return best && best.off <= NEAR_M ? best.place : null;
  })());
}

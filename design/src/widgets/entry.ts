// A playlist entry that is not a video: a widget, drawn by the screen from what the server sends (a forecast, a feed's news).
import type { Ad } from '../../../../cuelay/src/player/slot';

export type Day = { day: 'today' | 'tomorrow' | 'after'; date: string; code: string; words: string; high: number | null; low: number | null };
export type Forecast = {
  date: string; lead: Day; pops: (number | null)[]; next: Day | null; // next: null when the day after has no words
  week: { date: string; code: string; pop: number | null; high: number | null; low: number | null }[];
};
export type Weather = { widget: 'weather'; seconds: number; place: string; forecast: Forecast };
export type Item = { title: string; at: string }; // at: when it came out, ISO
export type News = { widget: 'news'; seconds: number; source: string; zone: string; items: Item[] };
export type Widget = Weather | News;
export type Entry = Ad | Widget;

export const isWidget = (e: Entry): e is Widget => 'widget' in e;

/** A widget from the server; throws on a bad one (the caller skips it). */
export function parseWidget(json: unknown): Widget {
  const w = json as Partial<Omit<Weather, 'widget'> & Omit<News, 'widget'>> & { widget?: unknown } | null;
  if (w?.widget !== 'weather' && w?.widget !== 'news') throw new Error('widget: unknown kind');
  if (typeof w.seconds !== 'number' || !(w.seconds > 0)) throw new Error('widget: no seconds');
  if (w.widget === 'news') {
    if (typeof w.source !== 'string' || typeof w.zone !== 'string' || !Array.isArray(w.items) || !w.items.length
      || !w.items.every(i => typeof i?.title === 'string' && typeof i.at === 'string')) {
      throw new Error('widget: no news');
    }
    return w as unknown as News;
  }
  if (typeof w.place !== 'string') throw new Error('widget: no place');
  const f = w.forecast;
  if (!f || typeof f.date !== 'string' || !f.lead || !Array.isArray(f.pops) || !Array.isArray(f.week) || (f.next !== null && !f.next)) {
    throw new Error('widget: no forecast');
  }
  return w as unknown as Weather;
}

const DAY_MS = 24 * 3600_000;

/** The items out within the last day at `now` (ms): older news is never shown. */
export const current = (items: Item[], now: number): Item[] => items.filter(i => now - Date.parse(i.at) <= DAY_MS);

/** Whether `w` may still be shown at `now` (ms): today's forecast only; news with an item from the last day. */
export const fresh = (w: Widget, now: number): boolean =>
  w.widget === 'weather' ? w.forecast.date === localToday(now) : current(w.items, now).length > 0;

/** The date (YYYY-MM-DD) in Tokyo at `now` (ms): the day the forecasts are for. */
export const localToday = (now: number): string => new Date(now + 9 * 3600_000).toISOString().slice(0, 10);

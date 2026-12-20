// A widget entry as the server sends it, for tests.
const day = (d: string) => ({ day: 'today', date: d, code: '100', words: '晴れ', high: 20, low: null });
export const widget = (date = '2026-12-17', over: Record<string, unknown> = {}) => ({
  widget: 'weather', seconds: 30, place: '東京都',
  forecast: { date, lead: day(date), pops: [0, 10, null, 20], next: null, week: [{ date, code: '100', pop: 10, high: 20, low: 8 }] }, ...over,
});
export const news = (at = '2026-12-17T09:00:00+09:00', over: Record<string, unknown> = {}) => ({
  widget: 'news', seconds: 30, source: 'NHK', zone: 'Asia/Tokyo',
  items: [1, 2, 3].map(i => ({ title: `見出し${i}`, at })), ...over,
});

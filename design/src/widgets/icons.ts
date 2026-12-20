// Weather icons drawn by Promoreel from 気象庁's weather codes: the hundreds say the main weather, and the code's
// 時々 / 一時 / 後 names a second one.
type Part = 'sun' | 'cloud' | 'rain' | 'snow';

const MAIN: Record<string, Part> = { 1: 'sun', 2: 'cloud', 3: 'rain', 4: 'snow' };
// 気象庁's code table, by the second weather each code names ("雨か雪" counts as its first)
const SECOND = new Map<string, Part>(Object.entries({
  sun: '201 210 211 223 301 311 316 320 323 324 325 361 401 411 420',
  cloud: '101 110 111 132 313 317 321 371 413 421',
  rain: '102 103 106 107 108 112 113 114 118 119 120 121 122 123 125 126 127 128 140 202 203 206 207 208 212 213 214 218 219 '
    + '220 221 222 224 225 226 240 403 409 414 422 423 426 427',
  snow: '104 105 115 116 117 124 160 170 181 204 205 215 216 217 228 229 230 250 260 270 281 303 304 309 314 315 322 326 327 329 340',
}).flatMap(([part, codes]) => codes.split(' ').map(c => [c, part as Part])));

const CLOUD = 'a11 11 0 0 0 0-22 15 15 0 0 0-29-3 12.5 12.5 0 0 0-1 25z';
const DRAWN: Record<Part, string> = {
  sun: '<g fill="none" stroke="#f5a400" stroke-width="5" stroke-linecap="round"><circle cx="32" cy="32" r="12" fill="#ffbf1f"/>'
    + '<path d="M32 6v8M32 50v8M6 32h8M50 32h8M13.6 13.6l5.7 5.7M44.7 44.7l5.7 5.7M13.6 50.4l5.7-5.7M44.7 19.3l5.7-5.7"/></g>',
  cloud: `<g><path d="M18 48h30${CLOUD}" fill="#c9d1da" stroke="#8a96a3" stroke-width="3"/></g>`,
  rain: `<g><path d="M18 38h30${CLOUD}" fill="#9aa7b5" stroke="#6b7785" stroke-width="3"/>`
    + '<path d="M22 46l-3 8M34 46l-3 8M46 46l-3 8" stroke="#2d7ff9" stroke-width="4" stroke-linecap="round"/></g>',
  snow: `<g><path d="M18 38h30${CLOUD}" fill="#dde3ea" stroke="#8a96a3" stroke-width="3"/>`
    + '<g fill="#4a9be0"><circle cx="21" cy="50" r="3.5"/><circle cx="33" cy="55" r="3.5"/><circle cx="45" cy="50" r="3.5"/></g></g>',
};

/** The main weather of a code, and the second one where the code names one. */
export function parts(code: string): Part[] {
  const second = SECOND.get(code);
  return [MAIN[code[0]] ?? 'cloud', ...(second ? [second] : [])];
}

/** One part fills the icon; two share it, the main one up left and the second in front, down right. */
export function svg(code: string): string {
  const [main, second] = parts(code);
  const body = second
    ? `<g transform="scale(.66)">${DRAWN[main]}</g><g transform="translate(22 22) scale(.66)">${DRAWN[second]}</g>`
    : DRAWN[main];
  return `<svg viewBox="0 0 64 64" aria-hidden="true">${body}</svg>`;
}

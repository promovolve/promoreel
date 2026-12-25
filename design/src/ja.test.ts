/// <reference types="node" />
// JA against Cuelay's own words: every `w('…')` the editor says has a Japanese entry, and every entry is still
// said somewhere. tags.ts and review.ts stay English (Promoreel hides tags and has no Open).
import { readdirSync, readFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { ADVERTISER_EN, JA, OWNER_EN } from './ja';

const SRC = new URL('../../../cuelay/src/', import.meta.url);
const SKIP = new Set(['tags.ts', 'review.ts', 'words.ts']); // words.ts: w's own definition
/** The Ad panel's QR URL and Click URL: Promoreel hides them (adUrls: false). */
const HIDDEN = new Set([
  'QR URL', 'Empty: each code uses its own URL, else the click-through',
  "Where every QR code goes, over each code's own URL. Export writes it into the tag's AdParameters, where ad ops can change it.",
  'Click URL', 'Empty: each layer uses its own URL, else the click-through',
  "Where every clickable layer goes (not QR codes), over each one's own URL. Export writes it into the tag's AdParameters.",
]);
const files = [
  ...readdirSync(new URL('editor/', SRC), { recursive: true, encoding: 'utf8' }).filter(f => !f.includes('node_modules') && f.endsWith('.ts') && !f.endsWith('.test.ts') && !SKIP.has(f)).map(f => `editor/${f}`),
  'export/export.ts', // its QR errors reach the editor's banner
];
const sources = files.map(f => [f, readFileSync(new URL(f, SRC), 'utf8')] as const);

/** A call of `w(`, not of `draw(` or `x.w(`. */
const CALL = /(?<![\w$.])w\(\s*/g;
const LITERAL = /^(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`)/;

const found = new Map<string, string>(); // key -> first file
const nonLiteral: string[] = [];
for (const [file, text] of sources) {
  for (const m of text.matchAll(CALL)) {
    const rest = text.slice(m.index + m[0].length);
    const lit = LITERAL.exec(rest);
    if (!lit || (lit[3] !== undefined && lit[3].includes('${'))) { nonLiteral.push(`${file}: ${rest.slice(0, 40)}`); continue; }
    const key = (lit[1] ?? lit[2] ?? lit[3]).replace(/\\(.)/g, '$1');
    if (!found.has(key) && !HIDDEN.has(key)) found.set(key, file);
  }
}

test('the sources were read', () => {
  expect(found.size).toBeGreaterThan(100);
});

test('every word the editor says has its Japanese', () => {
  expect([...found].filter(([k]) => !(k in JA)).map(([k, f]) => `${f}: ${k}`)).toEqual([]);
});

test('every Japanese entry is still said by the editor', () => {
  expect(Object.keys(JA).filter(k => !found.has(k))).toEqual([]);
});

test('every w() is given its English as a literal, so the two lists above see it', () => {
  expect(nonLiteral).toEqual([]);
});

test('a Japanese entry keeps the {names} its English fills in', () => {
  const names = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map(m => m[1]).sort();
  expect(Object.entries(JA).filter(([en, ja]) => names(en).join() !== names(ja).join()).map(([en]) => en)).toEqual([]);
});

test('an owner\'s English editor says video, never ad', () => {
  expect(OWNER_EN['Ad name']).toBe('Video name');
  expect(OWNER_EN["Pick the ad's video to preview"]).toBe('Pick the video to preview');
  expect(Object.keys(JA).map(k => OWNER_EN[k] ?? k).filter(s => /\bads?\b/i.test(s))).toEqual([]);
});

test('Japanese says 広告 for what the editor makes, on both sides: 動画 is the file under it', () => {
  expect(Object.values(JA).filter(s => s.includes('クリエイティブ') || s.includes('動画の動画'))).toEqual([]);
});

test('an advertiser\'s editor says creative: it becomes an ad only on an IO', () => {
  expect(ADVERTISER_EN['Ad name']).toBe('Creative name');
  expect(ADVERTISER_EN["Pick the ad's video to preview"]).toBe("Pick the creative's video to preview");
  expect(Object.keys(JA).map(k => ADVERTISER_EN[k] ?? k).filter(s => /\bads?\b/i.test(s))).toEqual([]);
});

import { expect, test } from 'vitest';
import { fixture } from '../../../../cuelay/src/creative/fixture';
import type { Ad } from '../../../../cuelay/src/player/slot';
import { Files, fileUrls, KEEP_MS, swapUrls, type FileCache } from './files';

const V = 'https://cdn.example/v.mp4', FONT = 'https://cdn.example/f.woff2', IMG = 'https://cdn.example/i.png';

function adWith(video = V): Ad {
  const c = fixture();
  c.fonts = [{ family: 'F', src: FONT }, { family: 'G', src: FONT }];
  c.layers = [...c.layers, { ...c.layers[0], content: { kind: 'image', src: IMG, fit: 'contain' } }];
  return { videoUrl: video, creative: c, adParameters: '{}' };
}

class MapCache implements FileCache {
  m = new Map<string, Response>();
  failPut = new Set<string>();
  async match(url: string) { return this.m.get(url)?.clone(); }
  async put(url: string, r: Response) { if (this.failPut.has(url)) throw new Error('QuotaExceededError'); this.m.set(url, r); }
  async delete(url: string) { return this.m.delete(url); }
}

function setup() {
  const cache = new MapCache();
  let v: string | null = null;
  const got: string[] = [], lines: string[] = [];
  const bad = new Map<string, 'reject' | 404>();
  const files = new Files(cache, { get: () => v, set: x => { v = x; } }, async url => {
    got.push(url);
    if (bad.get(url) === 'reject') throw new Error('offline');
    return new Response(url, { status: bad.get(url) === 404 ? 404 : 200 });
  }, l => lines.push(l));
  return { cache, files, got, lines, bad };
}

test('a list names its video, fonts and image layers, each once', () => {
  expect(fileUrls(adWith()).sort()).toEqual([FONT, IMG, V].sort());
});

test('swapUrls replaces them in a copy', () => {
  const a = adWith();
  const b = swapUrls(a, u => `blob:${u}`);
  expect(fileUrls(b).sort()).toEqual([`blob:${FONT}`, `blob:${IMG}`, `blob:${V}`].sort());
  expect(fileUrls(a).sort()).toEqual([FONT, IMG, V].sort());
});

test('save fetches only what is not saved yet', async () => {
  const { files, got } = setup();
  await files.save([adWith()], 0);
  await files.save([adWith()], 1);
  expect(got.sort()).toEqual([FONT, IMG, V].sort());
});

test('a file that fails to download or to store is skipped; the rest are saved', async () => {
  const { files, cache, lines, bad } = setup();
  bad.set(V, 'reject');
  bad.set(FONT, 404);
  cache.failPut.add(IMG);
  const other = 'https://cdn.example/w.mp4';
  await files.save([adWith(), { ...adWith(other), creative: { ...fixture(), fonts: [], layers: [] } }], 0);
  expect([...cache.m.keys()]).toEqual([other]);
  expect(lines).toHaveLength(3);
});

test('a file is kept 7 days after the last list that named it, then deleted', async () => {
  const { files, cache } = setup();
  const later = 'https://cdn.example/later.mp4';
  const bare = (v: string): Ad => ({ videoUrl: v, creative: { ...fixture(), fonts: [], layers: [] }, adParameters: '{}' });
  await files.save([bare(V)], 0);
  await files.save([bare(later)], KEEP_MS);
  expect(cache.m.has(V)).toBe(true);
  await files.save([bare(later)], KEEP_MS + 1);
  expect(cache.m.has(V)).toBe(false);
  expect(cache.m.has(later)).toBe(true);
});

test('localize gives a saved file’s blob URL, the same one each time, and the network URL for one not saved', async () => {
  const { files, bad } = setup();
  bad.set(FONT, 'reject');
  await files.save([adWith()], 0);
  const a = await files.localize(adWith());
  expect(a.videoUrl).toMatch(/^blob:/);
  expect(a.creative.fonts[0].src).toBe(FONT);
  expect((await files.localize(adWith())).videoUrl).toBe(a.videoUrl);
});

test('clear empties the cache and the record', async () => {
  const { files, cache, got } = setup();
  await files.save([adWith()], 0);
  await files.clear();
  expect(cache.m.size).toBe(0);
  await files.save([adWith()], 1);
  expect(got).toHaveLength(6);
});

test('a save running when the files are cleared stops: nothing it fetches afterwards is kept', async () => {
  const { cache, files } = setup();
  const saving = files.save([adWith()], 0);
  await files.clear(); // unpaired while the first file downloads
  await saving;
  expect(cache.m.size).toBe(0);
  await files.save([], KEEP_MS + 1); // the next pairing's first save finds no old file named
  expect(cache.m.size).toBe(0);
});

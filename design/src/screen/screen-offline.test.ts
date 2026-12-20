import { expect, test } from 'vitest';
import { fixture } from '../../../../cuelay/src/creative/fixture';
import { Files, type FileCache } from './files';
import { forget } from './forget';
import { Periods } from './periods';
import { SavedList } from './saved';

const mem = () => { let v: string | null = null; return { get: () => v, set: (x: string) => { v = x; } }; };

test('re-paired, a screen keeps nothing of the 配信面 it was: no list, no files, no periods', async () => {
  const m = new Map<string, Response>();
  const cache: FileCache = { match: async u => m.get(u), put: async (u, r) => { m.set(u, r); }, delete: async u => m.delete(u) };
  const saved = new SavedList(mem());
  const files = new Files(cache, mem(), async u => new Response(u), () => {});
  const periods = new Periods(mem());
  const ad = { videoUrl: 'https://cdn.example/v.mp4', creative: { ...fixture(), fonts: [], layers: [] }, adParameters: '{}' };
  saved.put({ ads: [ad], at: 0, until: 1 });
  await files.save([ad], 0);
  periods.begin('saved', { at: 0, m: 0, s: 'S' }, () => 'P');
  periods.end({ at: 1, m: 1, s: 'S' });
  await forget({ saved, files, periods });
  expect(saved.get()).toBeUndefined();
  expect(m.size).toBe(0);
  expect(periods.batch(5)).toEqual([]);
});

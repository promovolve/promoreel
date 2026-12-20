import { expect, test } from 'vitest';
import { freeze } from './freeze';

type Call = { method: string; url: string; type: string | null; body: unknown };
type Reply = [status: number, body?: unknown];

/** A fetch that records each call and answers from `route(method, url)`. */
function fakeFetch(route: (method: string, url: string) => Reply) {
  const calls: Call[] = [];
  const fetch = (async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET';
    const type = new Headers(init.headers).get('Content-Type');
    const body = typeof init.body === 'string' && type === 'application/json' ? JSON.parse(init.body) : init.body;
    calls.push({ method, url, type, body });
    const [status, reply] = route(method, url);
    return new Response(reply === undefined ? null : JSON.stringify(reply), { status });
  }) as typeof globalThis.fetch;
  return { calls, fetch };
}

const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 1, 2, 3]);
const font = new Uint8Array([0, 1, 0, 0, 9, 9]);
const files = (): Map<string, string | Uint8Array> => new Map<string, string | Uint8Array>([
  ['ad.json', '{"v":1}'],
  ['README.txt', 'read me'],
  ['assets/logo.png', png],
  ['assets/font-a-1234abcd.ttf', font],
  ['assets/font-a.OFL.txt', 'licence'],
]);

async function sha(bytes: Uint8Array): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes as BufferSource));
  return [...d].map(b => b.toString(16).padStart(2, '0')).join('');
}

const version = { id: 'v1', creative: 'c', tag: 't1', created_at: 'now' };

test('disk: presign then upload each asset, then the version', async () => {
  const { calls, fetch } = fakeFetch((m, url) =>
    url === '/api/assets/presign' ? [200, { upload: '/api/assets/x' }]
    : url === '/api/assets/x' ? [204]
    : [201, version]);
  const got = await freeze(files(), { adId: 'ad1', fetch });
  expect(got).toEqual({ id: 'v1', created: true });
  const [p, f] = [await sha(png), await sha(font)];
  expect(calls.map(c => [c.method, c.url])).toEqual([
    ['POST', '/api/assets/presign'], ['POST', '/api/assets/x'],
    ['POST', '/api/assets/presign'], ['POST', '/api/assets/x'],
    ['POST', '/api/ads/ad1/versions'],
  ]);
  expect(calls[0].body).toEqual({ sha256: p, ext: 'png', size: png.length });
  expect(calls[1].body).toEqual(png);
  expect(calls[2].body).toEqual({ sha256: f, ext: 'ttf', size: font.length });
  expect(calls[4].body).toEqual({
    ad_json: '{"v":1}',
    assets: { 'assets/logo.png': p, 'assets/font-a-1234abcd.ttf': f },
    licences: { 'assets/font-a-1234abcd.ttf': 'licence' },
  });
});

test('r2: PUT with the signed content type, then register', async () => {
  const { calls, fetch } = fakeFetch((m, url) =>
    url === '/api/assets/presign' ? [200, { put: 'https://r2.example/put?sig', content_type: 'image/png', upload: 'a'.repeat(32) }]
    : url.startsWith('https://r2.example/') || url === '/api/assets/register' ? [204]
    : [200, version]);
  const one = new Map([...files()].filter(([k]) => k !== 'assets/font-a-1234abcd.ttf'));
  const got = await freeze(one, { adId: 'ad1', fetch });
  expect(got).toEqual({ id: 'v1', created: false });
  expect(calls.map(c => [c.method, c.url, c.type])).toEqual([
    ['POST', '/api/assets/presign', 'application/json'],
    ['PUT', 'https://r2.example/put?sig', 'image/png'],
    ['POST', '/api/assets/register', 'application/json'],
    ['POST', '/api/ads/ad1/versions', 'application/json'],
  ]);
  expect(calls[1].body).toEqual(png);
  expect(calls[2].body).toEqual({ sha256: await sha(png), ext: 'png', upload: 'a'.repeat(32) });
});

test('an asset already registered is not sent again', async () => {
  const { calls, fetch } = fakeFetch((m, url) =>
    url === '/api/assets/presign' ? [200, { registered: true }] : [201, version]);
  await freeze(files(), { adId: 'ad1', fetch });
  expect(calls.map(c => c.url)).toEqual(['/api/assets/presign', '/api/assets/presign', '/api/ads/ad1/versions']);
  expect((calls[2].body as { ad_json: string }).ad_json).toBe('{"v":1}');
});

test('a refused step throws its error message and sends no version', async () => {
  const { calls, fetch } = fakeFetch((m, url) =>
    url === '/api/assets/presign' ? [200, { upload: '/api/assets/x' }]
    : url === '/api/assets/x' ? [400, { error: 'That file is not a PNG.' }]
    : [201, version]);
  await expect(freeze(files(), { adId: 'ad1', fetch })).rejects.toThrow('That file is not a PNG.');
  expect(calls.some(c => c.url.includes('/versions'))).toBe(false);
});

test('progress counts the assets as they go', async () => {
  const { fetch } = fakeFetch((m, url) => url === '/api/assets/presign' ? [200, { registered: true }] : [201, version]);
  const seen: [number, number][] = [];
  await freeze(files(), { adId: 'ad1', fetch, progress: (done, total) => seen.push([done, total]) });
  expect(seen).toEqual([[0, 2], [1, 2], [2, 2]]);
});

test('an upload error names the file', async () => {
  const { fetch } = fakeFetch(() => [400, { error: 'This SVG has parts an ad can\'t show.' }]);
  await expect(freeze(files(), { adId: 'a', fetch })).rejects.toThrow(/^assets\/logo\.png: This SVG has parts/);
});

test('each font goes with its licence, keyed by the font path', async () => {
  const { calls, fetch } = fakeFetch(url => url === '/api/assets/presign' ? [200, { registered: true }] : [201, version]);
  await freeze(new Map<string, string | Uint8Array>([
    ['ad.json', '{}'], ['assets/font-inter-0a1b2c3d.ttf', new Uint8Array([1])], ['assets/font-inter.OFL.txt', 'OFL text'],
  ]), { adId: 'ad1', fetch });
  const body = calls.at(-1)?.body as { assets: object; licences: object };
  expect(body.licences).toEqual({ 'assets/font-inter-0a1b2c3d.ttf': 'OFL text' });
  expect(Object.keys(body.assets)).toEqual(['assets/font-inter-0a1b2c3d.ttf']); // the .txt is not uploaded as an asset
});

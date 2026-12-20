// @vitest-environment happy-dom
import { expect, test, vi } from 'vitest';
import { addToLibrary, chooser } from './library';
import type { Strings } from './host';

const strings = new Proxy({}, { get: (_, k) => String(k) }) as Strings;
const item = (id: string, kind = 'video') => ({ id, url: `https://r2.test/${id}.mp4`, name: `${id}.mp4`, kind, width: 640, height: 360, duration: 12.5, size: 1, created_at: 'x' });
type Call = { method: string; url: string; body: any };

function setup(route: (method: string, url: string) => [number, unknown?]) {
  const calls: Call[] = [];
  const fetch = (async (url: string, init: RequestInit = {}) => {
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
    calls.push({ method: init.method ?? 'GET', url, body });
    const [status, reply] = route(init.method ?? 'GET', url);
    return new Response(reply === undefined ? null : JSON.stringify(reply), { status });
  }) as unknown as typeof globalThis.fetch;
  const dialog = document.body.appendChild(document.createElement('dialog'));
  dialog.showModal = () => dialog.setAttribute('open', '');
  dialog.close = () => { dialog.removeAttribute('open'); dialog.dispatchEvent(new Event('close')); };
  const meta = vi.fn(async () => ({ width: 640, height: 360, duration: 12.5 }));
  const choose = chooser({ fetch, dialog, open: () => dialog.showModal(), strings, meta });
  return { calls, dialog, choose, fetch };
}
const tiles = (d: HTMLElement) => d.querySelectorAll('.design-tile');
const button = (d: HTMLElement, text: string) => [...d.querySelectorAll('button')].find(b => b.textContent === text)!;

test('lists and picks', async () => {
  const { dialog, choose, calls } = setup(() => [200, { items: [item('a')], next: null }]);
  const p = choose('video');
  await vi.waitFor(() => expect(tiles(dialog)).toHaveLength(1));
  expect(calls[0].url).toBe('/api/library?kind=video');
  tiles(dialog)[0].dispatchEvent(new Event('click'));
  expect(await p).toEqual({ url: 'https://r2.test/a.mp4', name: 'a.mp4', width: 640, height: 360, duration: 12.5 });
  expect(dialog.open).toBe(false);
});

test('cancel is null', async () => {
  const { dialog, choose } = setup(() => [200, { items: [], next: null }]);
  const p = choose('image');
  dialog.close();
  expect(await p).toBeNull();
});

test('more pages', async () => {
  const { dialog, choose, calls } = setup((m, url) => url.includes('after=x') ? [200, { items: [item('b')], next: null }] : [200, { items: [item('a')], next: 'x' }]);
  void choose('video');
  await vi.waitFor(() => expect(button(dialog, 'more').hidden).toBe(false));
  button(dialog, 'more').click();
  await vi.waitFor(() => expect(tiles(dialog)).toHaveLength(2));
  expect(calls[1].url).toBe('/api/library?kind=video&after=x');
  expect(button(dialog, 'more').hidden).toBe(true);
});

function pickFile(dialog: HTMLElement, name: string) {
  const input = dialog.querySelector<HTMLInputElement>('input[type=file]')!;
  Object.defineProperty(input, 'files', { value: [new File([new Uint8Array([1, 2, 3])], name)], configurable: true });
  input.dispatchEvent(new Event('change'));
}

test('uploads then picks', async () => {
  const { dialog, choose, calls } = setup((m, url) =>
    url === '/api/library' && m === 'POST' ? [201, item('n')]
    : url === '/api/assets/presign' ? [200, { put: 'https://r2.test/put', content_type: 'video/mp4', upload: 'u' }]
    : url === '/api/library?kind=video' ? [200, { items: [], next: null }]
    : [204]);
  const p = choose('video');
  expect(dialog.querySelector('input')!.accept).toBe('video/mp4,.mp4');
  pickFile(dialog, 'film.mp4');
  expect((await p)!.url).toBe('https://r2.test/n.mp4');
  expect(calls.filter(c => c.method !== 'GET').map(c => [c.method, c.url])).toEqual([
    ['POST', '/api/assets/presign'], ['PUT', 'https://r2.test/put'], ['POST', '/api/assets/register'], ['POST', '/api/library']]);
  expect(calls.at(-1)!.body).toMatchObject({ ext: 'mp4', name: 'film.mp4', width: 640, height: 360, duration: 12.5, size: 3 });
  expect(calls.at(-1)!.body.sha256).toMatch(/^[0-9a-f]{64}$/);
});

test('a file dropped on the editor is added to the library as an upload is', async () => {
  const { calls, fetch } = setup((m, url) =>
    url === '/api/library' && m === 'POST' ? [201, item('n', 'image')]
    : url === '/api/assets/presign' ? [200, { put: 'https://r2.test/put', content_type: 'image/png', upload: 'u' }]
    : [204]);
  const take = addToLibrary({ fetch, strings: { badVideo: 'badVideo', badImage: 'badImage' }, meta: async () => ({ width: 640, height: 360 }) });
  expect(await take(new File(['abc'], 'flyer.png', { type: 'image/png' }), 'image')).toEqual({ url: 'https://r2.test/n.mp4', name: 'n.mp4', width: 640, height: 360, duration: 12.5 });
  expect(calls.map(c => [c.method, c.url])).toEqual([
    ['POST', '/api/assets/presign'], ['PUT', 'https://r2.test/put'], ['POST', '/api/assets/register'], ['POST', '/api/library']]);
  expect(calls.at(-1)!.body).toMatchObject({ ext: 'png', name: 'flyer.png', width: 640, height: 360, size: 3 });
  await expect(addToLibrary({ fetch: setup(() => [400, { error: 'Too big.' }]).fetch, strings: { badVideo: '', badImage: '' }, meta: async () => ({ width: 1, height: 1 }) })(new File(['x'], 'a.png'), 'image')).rejects.toThrow('a.png: Too big.');
});

test('a refused upload stays open', async () => {
  const { dialog, choose } = setup((m, url) =>
    url === '/api/assets/presign' ? [400, { error: 'A video is larger than 500 MB.' }] : [200, { items: [], next: null }]);
  let settled = false;
  void choose('video').then(() => { settled = true; });
  pickFile(dialog, 'film.mp4');
  await vi.waitFor(() => expect(dialog.querySelector('.design-status')!.textContent).toBe('film.mp4: A video is larger than 500 MB.'));
  expect(settled).toBe(false);
  expect(dialog.open).toBe(true);
});

test('remove', async () => {
  const { dialog, choose, calls } = setup(m => m === 'DELETE' ? [204] : [200, { items: [item('a'), item('b')], next: null }]);
  void choose('video');
  await vi.waitFor(() => expect(tiles(dialog)).toHaveLength(2));
  const remove = button(dialog, 'remove');
  remove.click(); // the first press only asks
  expect(remove.textContent).toBe('removeSure');
  expect(calls.some(c => c.method === 'DELETE')).toBe(false);
  remove.dispatchEvent(new Event('blur')); // leaving it takes the question back
  expect(remove.textContent).toBe('remove');
  remove.click();
  remove.click();
  await vi.waitFor(() => expect(tiles(dialog)).toHaveLength(1));
  expect(calls.at(-1)).toMatchObject({ method: 'DELETE', url: '/api/library/a' });
});

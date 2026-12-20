import { describe, expect, test } from 'vitest';
import { answer, handles, prune } from './sw-route';

const O = 'https://promoreel.example';
const at = (path: string, origin = O) => new URL(path, origin);

test('the worker answers the screen page and its files', () => {
  expect(handles(at('/screen'), O)).toBe(true);
  expect(handles(at('/static/design/screen.js'), O)).toBe(true);
  expect(handles(at('/static/design/assets/main-abc.js'), O)).toBe(true);
});

test('never the screen’s calls, other pages, or another site', () => {
  for (const p of ['/screen/state', '/screen/events', '/screen/plays', '/screen/offline', '/screen/pair', '/slots/x', '/screen-sw.js'])
    expect(handles(at(p), O)).toBe(false);
  expect(handles(at('/screen', 'https://other.example'), O)).toBe(false);
});

describe('the page, network first', () => {
  const req = new Request('https://m.example/screen');
  const cached = new Response('saved page');
  function cache(has: boolean) {
    const put: Response[] = [];
    return { put, c: { match: async () => (has ? cached.clone() : undefined), put: async (_: Request, r: Response) => { put.push(r); } } };
  }

  test('an OK answer is kept and returned', async () => {
    const { put, c } = cache(false);
    const r = await answer(req, async () => new Response('new page'), c, p => p);
    expect(await r.text()).toBe('new page');
    expect(put).toHaveLength(1);
  });

  test('an error page from a down Promoreel is never kept: the saved page plays instead', async () => {
    const { put, c } = cache(true);
    const r = await answer(req, async () => new Response('bad gateway', { status: 502 }), c, p => p);
    expect(await r.text()).toBe('saved page');
    expect(put).toHaveLength(0);
  });

  test('with nothing saved, the error page is shown as it came', async () => {
    const { c } = cache(false);
    expect((await answer(req, async () => new Response('', { status: 503 }), c, p => p)).status).toBe(503);
  });

  test('no network: the saved page', async () => {
    const { c } = cache(true);
    expect(await (await answer(req, async () => { throw new TypeError('offline'); }, c, p => p)).text()).toBe('saved page');
  });
});

test('prune keeps the newest entries: the files an older build loaded go first', async () => {
  const keys = ['a', 'b', 'c', 'd'].map(p => new Request(`https://m.example/static/design/${p}`));
  const gone: string[] = [];
  await prune({ keys: async () => keys, delete: async r => { gone.push(new URL(r.url).pathname); return true; } }, 2);
  expect(gone).toEqual(['/static/design/a', '/static/design/b']);
});

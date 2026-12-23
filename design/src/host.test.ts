// @vitest-environment happy-dom
import { afterEach, expect, test, vi } from 'vitest';
import { addLayer, addTag } from '../../../cuelay/src/editor/actions';
import { emptyProject, serializeProject } from '../../../cuelay/src/project/project';
import { plainSnapshot } from '../../../cuelay/src/vast/fixtures';
import { AUTOSAVE_MS, host, type Strings } from './host';
import { slideTemplates } from './templates';

const strings = new Proxy({}, { get: (_, k) => String(k) }) as Strings;
const project = serializeProject({ ...addTag(emptyProject(), plainSnapshot()).project, name: 'Spring' });
const files = () => new Map<string, string | Uint8Array>([
  ['ad.json', '{"v":1}'],
]);

let destroy = (): void => {};
/** The dialog's own button: only it makes the version. */
const confirm = (dialog: HTMLDialogElement): void => dialog.querySelector<HTMLButtonElement>('button.design-next')!.click();
afterEach(() => { destroy(); document.body.replaceChildren(); respond = undefined; });

/** How many version requests fail before one is made. */
let failVersions = 0;
/** A test's own answer to a request, before the defaults (a throw is the connection failing). */
let respond: ((url: string) => Response | undefined) | undefined;

function mount(side?: string, text = project) {
  const calls: { method: string; url: string; body: any }[] = [];
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ method: init.method ?? 'GET', url, body: init.body ? JSON.parse(String(init.body)) : undefined });
    const own = respond?.(url);
    if (own) return own;
    if (url.endsWith('/versions') && failVersions > 0 && failVersions--) return new Response(null, { status: 503 });
    return url.endsWith('/versions') ? new Response(JSON.stringify({ id: 'v1' }), { status: 201 }) : new Response(null, { status: 204 });
  }) as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project: text, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings, side }, fetch)!;
  destroy = h.app.destroy;
  return { ...h, root, calls };
}

test('while the booking dialog is open the editor is inert and no key reaches it', async () => {
  const { dialog, ready, root } = mount();
  const heard = vi.fn();
  document.addEventListener('keydown', heard);
  const closed = ready(files());
  expect(dialog.open).toBe(true);
  expect(root.hasAttribute('inert')).toBe(true);
  dialog.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true }));
  document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', metaKey: true, bubbles: true }));
  expect(heard).not.toHaveBeenCalled();
  dialog.close();
  await closed;
  expect(root.hasAttribute('inert')).toBe(false);
  document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true }));
  expect(heard).toHaveBeenCalledTimes(1);
  document.removeEventListener('keydown', heard);
});

test('the save before the freeze is the project the export was built from', async () => {
  const { app, dialog, ready, calls } = mount();
  app.store.commit(p => ({ ...p, name: 'Autumn' }));
  void ready(files());
  const before = serializeProject(app.store.state);
  confirm(dialog);
  app.store.commit(p => ({ ...p, name: 'Changed later' })); // an edit that got past the dialog
  await vi.waitFor(() => expect(calls.map(c => c.url)).toEqual(['/api/ads/ad1/project', '/api/ads/ad1/versions']));
  expect(calls[0].body).toEqual({ name: 'Autumn', project: before });
  expect(calls[1].body).toEqual({ ad_json: '{"v":1}', assets: {}, licences: {} });
});

test('unchanged, it saves through Cuelay\'s Save', async () => {
  const { app, dialog, ready, calls } = mount();
  app.store.commit(p => ({ ...p, name: 'Autumn' }));
  void ready(files());
  confirm(dialog);
  await vi.waitFor(() => expect(calls).toHaveLength(2));
  expect(calls[0].body).toEqual({ name: 'Autumn', project: serializeProject(app.store.state) });
  // Cuelay counts it saved: its Save button is no longer marked as having unsaved changes
  expect(document.querySelector('[data-action="save"]')!.classList.contains('dirty')).toBe(false);
});

const withVideo = serializeProject({ ...emptyProject(), name: 'Flyer', reference: { name: 'v.mp4', url: 'https://promoreel.test/media/assets/v.mp4', width: 1920, height: 1080, duration: 8 } });
const saveClick = () => document.querySelector<HTMLButtonElement>('[data-action="save"]')!.click();

test('Save only saves, on either side: a version is its own step', async () => {
  for (const [side, text] of [['advertiser', withVideo], ['owner', withVideo]] as const) {
    const { app, calls } = mount(side, text);
    app.store.commit(p => ({ ...p, name: 'Other' }));
    saveClick();
    await vi.waitFor(() => expect(document.querySelector('[data-action="save"]')!.classList.contains('dirty')).toBe(false));
    expect(calls.map(c => c.url)).toEqual(['/api/ads/ad1/project']);
    destroy(); document.body.replaceChildren();
  }
});

test('Put on screens on the owner side freezes once', async () => {
  const { app, dialog, ready, calls } = mount('owner', withVideo);
  app.store.commit(p => ({ ...p, name: 'Flyer 2' }));
  void ready(files());
  confirm(dialog);
  await vi.waitFor(() => expect(calls.map(c => c.url)).toEqual(['/api/ads/ad1/project', '/api/ads/ad1/versions']));
  await new Promise(r => setTimeout(r, 20));
  expect(calls).toHaveLength(2);
});

test('a project that does not open mounts no editor and saves nothing', () => {
  const fetch = vi.fn() as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project: '{"not":"a project"', origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings }, fetch);
  expect(h).toBeUndefined();
  expect(root.textContent).toContain('unopenable');
  expect(root.querySelector('a')?.getAttribute('href')).toBe('/ads');
  expect(root.querySelector('[data-action="save"]')).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

test('no tags in the editor, and the Video menu opens the library', async () => {
  const { root, dialog } = mount();
  expect(root.textContent).not.toContain('Add tag');
  expect(root.querySelector('[data-action="add-tag"]')).toBeNull();
  root.querySelector<HTMLButtonElement>('[data-action="reference-file"]')!.click();
  await vi.waitFor(() => expect(dialog.open).toBe(true));
  expect(dialog.querySelector('h2')!.textContent).toBe('videos');
});

test('without ad.json it says to pick the video first', async () => {
  const { dialog, ready, calls } = mount();
  const closed = ready(new Map());
  expect(dialog.textContent).toContain('noVideo');
  expect(calls).toEqual([]);
  dialog.close();
  await closed;
});

test('a plan-3 project with a urlless video mounts with no Tags list and a disabled Export', () => {
  const old = JSON.stringify({ ...JSON.parse(project), reference: { name: 'v.mp4', width: 640, height: 360, duration: 10 } });
  destroy();
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project: old, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings }, vi.fn() as any)!;
  destroy = h.app.destroy;
  expect(root.querySelector('[data-action="add-tag"]')).toBeNull();
  const b = root.querySelector<HTMLButtonElement>('[data-action="export"]')!;
  expect(b.disabled).toBe(true);
  expect(b.title).toBe('Pick the video again');
});

test('a rendered slide show goes to storage and comes back as the media URL for its sha', async () => {
  const bytes = new Uint8Array([1, 2, 3]);
  const sha = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');
  const calls: [string, string][] = [];
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push([init.method ?? 'GET', url]);
    return url === '/api/assets/presign'
      ? new Response(JSON.stringify({ put: 'https://r2.test/put?sig', content_type: 'video/mp4', upload: 'u1' }))
      : new Response(null, { status: 204 });
  }) as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings }, fetch)!;
  destroy = h.app.destroy;
  const c = await h.uploadVideo(bytes, 'Show.mp4', { width: 640, height: 360, duration: 6 });
  expect(calls).toEqual([['POST', '/api/assets/presign'], ['PUT', 'https://r2.test/put?sig'], ['POST', '/api/assets/register']]);
  expect(c).toEqual({ url: `https://promoreel.test/media/assets/${sha}.mp4`, name: 'Show.mp4', width: 640, height: 360, duration: 6 });
});

test('with an R2 base the slide show comes back at the CDN address', async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ registered: true }))) as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://cdn.test/', strings }, fetch)!;
  destroy = h.app.destroy;
  const c = await h.uploadVideo(new Uint8Array([9]), 'S.mp4', { width: 1, height: 1, duration: 1 });
  expect(c.url).toMatch(/^https:\/\/cdn\.test\/assets\/[0-9a-f]{64}\.mp4$/);
});

test('the version made, an advertiser is offered booking it, an owner only closing', async () => {
  for (const [side, href] of [['advertiser', '/venues'], ['owner', null]] as const) {
    const { dialog, ready, root } = mount(side);
    expect(root.querySelector('[data-menu="export"]')).toBeNull(); // one button, not a menu
    const closed = ready(files());
    confirm(dialog);
    await vi.waitFor(() => expect(dialog.textContent).toContain('done'));
    expect(dialog.textContent).not.toContain('kept'); // said before the version was made, not again after
    expect(dialog.querySelector('a.design-next')?.getAttribute('href') ?? null).toBe(href);
    if (href) expect(dialog.querySelector('a.design-next')!.textContent).toBe('next');
    dialog.close();
    await closed;
    destroy(); document.body.replaceChildren();
  }
});

test('the bar says when it was saved and, for an advertiser, whether the bookable version is behind', async () => {
  const bar = document.body.appendChild(document.createElement('span'));
  bar.dataset.state = '';
  const calls: string[] = [];
  const fetch = vi.fn(async (url: string) => {
    calls.push(url);
    return url.endsWith('/versions') ? new Response(JSON.stringify({ id: 'v2' }), { status: 201 }) : new Response(null, { status: 204 });
  }) as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings, saved: '2026-11-25T07:00:00Z', version: '2026-11-25T08:00:00Z' }, fetch)!;
  destroy = h.app.destroy;
  const button = () => root.querySelector('[data-action="export"]')!.textContent!.trim();
  expect([bar.textContent, button()]).toEqual(['autoSavedAt · versionAt', 'ready']); // the version is newer than the last save
  expect(bar.querySelector('[role="status"]')!.textContent).toBe('versionAt'); // only what bookings play is announced
  h.app.store.commit(p => ({ ...p, name: 'Autumn' }));
  // at once, not after a save; an advertiser's draft saves itself, so it is saving, not a worry; the button says it makes a new version
  expect([bar.textContent, button()]).toEqual(['autosaving · versionBehind', 'newVersion']);
  h.app.store.undo();
  expect([bar.textContent, button()]).toEqual(['autoSavedAt · versionAt', 'ready']); // back to what was saved and booked
  h.app.store.redo();
  saveClick();
  await vi.waitFor(() => expect(bar.textContent).toBe('autoSavedAt · versionBehind'));
  const closed = h.ready(files());
  confirm(h.dialog);
  await vi.waitFor(() => expect(calls.at(-1)).toBe('/api/ads/ad1/versions'));
  await vi.waitFor(() => expect(bar.textContent).toBe('autoSavedAt · versionAt'));
  h.dialog.close();
  await closed;
});

test('an ad saved since it was last frozen opens with the button saying it makes a new version', () => {
  for (const [behind, label] of [[true, 'newVersion'], [false, 'ready']] as const) {
    // saved after its newest version either way; not behind: frozen again and found the same (the server's word)
    const root = document.body.appendChild(document.createElement('div'));
    const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings, saved: '2026-11-25T09:00:00Z', version: '2026-11-25T08:00:00Z', behind }, vi.fn() as any)!;
    expect(root.querySelector('[data-action="export"]')!.textContent!.trim()).toBe(label);
    h.app.destroy(); document.body.replaceChildren();
  }
});

test('a new ad says only that it isn\'t saved: no word on a version it has never had, on either side', () => {
  for (const side of [undefined, 'owner']) {
    const bar = document.body.appendChild(document.createElement('span'));
    bar.dataset.state = '';
    mount(side);
    expect(bar.textContent).toBe('notSaved');
    destroy(); document.body.replaceChildren();
  }
});

test('the dialog\'s picture shows a slide show\'s slide, which the canvas draws without a video', () => {
  const { dialog, ready } = mount();
  const frame = document.querySelector('.cuelay-frame')!;
  const slide = frame.insertBefore(Object.assign(document.createElement('div'), { className: 'cuelay-slide' }), frame.firstChild);
  slide.style.background = 'rgb(223, 7, 7)';
  void ready(new Map([['ad.json', JSON.stringify({ creative: { layers: [] } })]]));
  expect(dialog.querySelector<HTMLElement>('.design-shot .cuelay-slide')?.style.background).toBe('rgb(223, 7, 7)');
  dialog.close();
});

test('the dialog says what freezing commits to, and only its button sends anything', async () => {
  const { dialog, ready, calls } = mount();
  const ad = { clickThrough: 'https://advertiser.test/', creative: { layers: [
    { id: 'a', name: 'Coupon', content: { kind: 'qr' } },
    { id: 'b', name: 'Shop', content: { kind: 'qr' }, click: { url: 'https://shop.test/' } },
    { id: 'c', name: 'Title', content: { kind: 'text' } },
    { id: 'd', name: 'Poll', content: { kind: 'card', question: 'Which?', choices: ['A', 'B'] } },
  ] } };
  const closed = ready(new Map([['ad.json', JSON.stringify(ad)]]));
  expect(dialog.querySelector('h2')!.textContent).toBe('ready');
  expect(dialog.getAttribute('aria-labelledby')).toBe(dialog.querySelector('h2')!.id);
  expect(dialog.textContent).toContain('readyNote');
  // name, layers, the question, then where each QR goes (the project has no video, so no video line)
  expect([...dialog.querySelectorAll('.design-summary li')].map(li => li.textContent)).toEqual(['layerCount', 'textIs', 'questionIs', 'qrToAd', 'qrTo']); // Coupon has no link: the ad's
  expect([...dialog.querySelectorAll<HTMLElement>('.design-check')].filter(c => !c.hidden)).toEqual([]); // a named ad with written words: nothing to check
  expect(dialog.querySelector('.design-poster figcaption')!.textContent).toBe('posterAt'); // a picture of the canvas, captioned
  expect(dialog.querySelector<HTMLInputElement>('input.design-name')!.value).toBe('Spring'); // the name, editable
  expect(dialog.querySelector('button.design-next')!.textContent).toBe('ready'); // the button pressed, as the heading
  expect(document.activeElement).toBe(dialog.querySelector('button:not(.design-next)')); // Enter goes back, it doesn't commit
  await new Promise(r => setTimeout(r, 20));
  expect(calls).toEqual([]); // nothing saved or made yet
  dialog.querySelector<HTMLButtonElement>('button:not(.design-next)')!.click(); // 編集に戻る
  await closed;
  expect(calls).toEqual([]);
});

test('qrsOf reads where each QR code goes: its own link, else the ad\'s, else nowhere', async () => {
  const { qrsOf } = await import('./host');
  const layers = [{ name: 'A', content: { kind: 'qr' } }, { name: 'B', content: { kind: 'qr' }, click: { url: 'https://b.test/' } }];
  expect(qrsOf(JSON.stringify({ creative: { layers } }))).toEqual([{ name: 'A', url: '', ad: false }, { name: 'B', url: 'https://b.test/', ad: false }]);
  expect(qrsOf(JSON.stringify({ clickThrough: 'https://ad.test/', creative: { layers } })).map(q => [q.url, q.ad])).toEqual([['https://ad.test/', true], ['https://b.test/', false]]);
  expect(qrsOf('not json')).toEqual([]);
});

test('shippedOf reads the length, the layer count and each question', async () => {
  const { shippedOf } = await import('./host');
  const creative = { duration: 15.2, layers: [{ name: 'Q', content: { kind: 'card', question: 'Which?', choices: ['A', 'B'] } }, { name: 'T', content: { kind: 'text' } }] };
  expect(shippedOf(JSON.stringify({ creative }))).toEqual({ seconds: 15.2, layers: 2, questions: [{ id: '', name: 'Q', question: 'Which?', choices: ['A', 'B'] }], texts: [{ id: '', name: 'T', text: '' }] });
  expect(shippedOf('nope')).toEqual({ seconds: 0, layers: 0, questions: [], texts: [] });
});

test('a new ad opens named as Promoreel named it, and leaving it untouched asks nothing', () => {
  const { app } = mount(undefined, '');
  expect(app.store.state.name).toBe('Spring');
  const leave = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(leave);
  expect(leave.defaultPrevented).toBe(false);
});

test('going back from the freeze dialog puts focus on the button that opened it', async () => {
  const { dialog, root } = mount(undefined, withVideo);
  const button = root.querySelector<HTMLButtonElement>('[data-action="export"]')!;
  expect(button.disabled).toBe(false);
  button.click();
  await vi.waitFor(() => expect(dialog.open).toBe(true));
  dialog.querySelector<HTMLButtonElement>('button:not(.design-next)')!.click(); // 編集に戻る
  await vi.waitFor(() => expect(document.activeElement).toBe(root.querySelector('[data-action="export"]')));
});

test('a version but no save says only the version; an advertiser\'s edit is saving, not a worry', () => {
  const bar = document.body.appendChild(document.createElement('span'));
  bar.dataset.state = '';
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings, saved: null, version: '2026-11-25T08:00:00Z' }, vi.fn() as any)!;
  destroy = h.app.destroy;
  expect([bar.textContent, bar.hasAttribute('data-unsaved')]).toEqual(['versionAt', false]);
  h.app.store.commit(p => ({ ...p, name: 'Autumn' }));
  expect([bar.textContent, bar.hasAttribute('data-unsaved'), bar.hasAttribute('data-behind')]).toEqual(['autosaving · versionBehind', false, true]);
});

test('a save that fails says why in words, and the bar turns to a worry until one succeeds', async () => {
  const bar = document.body.appendChild(document.createElement('span'));
  bar.dataset.state = '';
  let down = true;
  const fetch = vi.fn(async () => { if (down) throw new TypeError('Failed to fetch'); return new Response(null, { status: 204 }); }) as unknown as typeof globalThis.fetch;
  const root = document.body.appendChild(document.createElement('div'));
  const h = host(root, { adId: 'ad1', name: 'Spring', project, origin: 'https://promoreel.test', mediaBase: 'https://promoreel.test/media/', strings, saved: '2026-11-25T07:00:00Z' }, fetch)!;
  destroy = h.app.destroy;
  h.app.store.commit(p => ({ ...p, name: 'Autumn' }));
  saveClick();
  await vi.waitFor(() => expect(root.querySelector('.error')?.textContent).toContain('offline')); // not the browser's words
  expect([bar.textContent!.split(' · ')[0], bar.hasAttribute('data-unsaved')]).toEqual(['unsaved', true]);
  down = false;
  saveClick();
  await vi.waitFor(() => expect([bar.textContent!.split(' · ')[0], bar.hasAttribute('data-unsaved')]).toEqual(['autoSavedAt', false]));
});

test('a name typed in the freeze dialog is the one saved, and a first name is said to be one', async () => {
  const { dialog, ready, calls } = mount(undefined, serializeProject({ ...JSON.parse(project), name: 'Untitled' }));
  const closed = ready(files());
  const name = dialog.querySelector<HTMLInputElement>('input.design-name')!;
  const hint = [...dialog.querySelectorAll<HTMLElement>('.design-check')].find(p => p.textContent === 'nameHint')!;
  expect(hint.previousElementSibling!.contains(name)).toBe(true); // under the name it is about
  const go = dialog.querySelector<HTMLButtonElement>('button.design-next')!;
  expect([name.value, hint.hidden, go.disabled, document.activeElement === name]).toEqual(['Untitled', false, true, true]); // named first
  name.value = 'Autumn sale';
  name.dispatchEvent(new Event('input'));
  expect([hint.hidden, go.disabled]).toEqual([true, false]);
  confirm(dialog);
  await vi.waitFor(() => expect(calls.find(c => c.method === 'PUT')?.body.name).toBe('Autumn sale'));
  await vi.waitFor(() => expect(calls.at(-1)!.url).toBe('/api/ads/ad1/versions'));
  dialog.close();
  await closed;
});

test('the freeze dialog lists each text by its words and asks to check words a layer was added with and a question over the whole video', () => {
  const { dialog, ready } = mount();
  const ad = { creative: { duration: 30, layers: [
    { id: 't1', name: 'Title', content: { kind: 'text', text: 'Text' }, timing: { in: 2, out: 8 } },
    { id: 'q1', name: 'Ask', content: { kind: 'card', question: 'Pick one', choices: ['A'] }, timing: { in: 0, out: 30 } },
  ] } };
  void ready(new Map([['ad.json', JSON.stringify(ad)]]));
  // each check on the row it is about, not in a second list
  expect([...dialog.querySelectorAll('.design-summary li')].map(li => li.textContent)).toEqual(['layerCount', 'textIs（shownFor）stillFirst', 'questionIs（shownFor）coversAll']);
  expect(dialog.querySelector('.design-summary')!.previousElementSibling!.textContent).toBe('toCheck'); // counted above the list, which may scroll
  expect(dialog.querySelector<HTMLButtonElement>('button.design-next')!.disabled).toBe(false); // said, not blocked
  dialog.close();
});

test("the freeze dialog asks to check a template's example words, and only those", () => {
  const { dialog, ready } = mount();
  const subject = slideTemplates(true)[0].landscape.layers.find(l => l.name === '件名')!;
  const layer = (id: string, text: string) => ({ id, name: id, content: { kind: 'text', text }, timing: { in: 0, out: 8 } });
  const flagged = (...layers: object[]) => {
    void ready(new Map([['ad.json', JSON.stringify({ creative: { duration: 16, layers } })]]));
    const n = [...dialog.querySelectorAll('.design-summary li')].filter(li => li.textContent!.includes('stillFirst')).length;
    dialog.close();
    return n;
  };
  expect(flagged(layer(subject.id, '排水管清掃'), layer('text-1', '20%OFF'))).toBe(1);
  expect(flagged(layer(subject.id, '消防設備点検'))).toBe(0);
});

test('a slide show is offered from the templates', async () => {
  const { root } = mount(undefined, serializeProject(emptyProject()));
  expect(root.querySelector('.canvas-start')).not.toBeNull();
  await vi.waitFor(() => expect(root.querySelector('[data-action="start-slides"]')).not.toBeNull());
  root.querySelector<HTMLButtonElement>('[data-action="start-slides"]')!.disabled = false; // no video encoder here
  root.querySelector<HTMLButtonElement>('[data-action="start-slides"]')!.click();
  expect([...root.querySelectorAll('[data-template] .template-name')].map(b => b.textContent)).toEqual(['Blank', ...slideTemplates(false).map(t => t.name)]);
  expect([...root.querySelectorAll('[data-group]')].map(b => b.textContent)).toEqual(['All', 'Buildings', 'Restaurants', 'Shops', 'Jobs and events']);
});

test('a failed freeze keeps its heading, says why where focus is, and tries the same project again without asking again', async () => {
  failVersions = 1;
  const { dialog, ready, calls } = mount();
  void ready(files());
  confirm(dialog);
  const status = dialog.querySelector<HTMLElement>('.design-status')!;
  expect(status.getAttribute('role')).toBe('status');
  expect(dialog.querySelector('h2')!.textContent).toBe('ready'); // the dialog keeps its name in every state
  const retry = await vi.waitFor(() => { const b = [...dialog.querySelectorAll('button')].find(b => b.textContent === 'retry'); expect(b).toBeTruthy(); return b!; });
  expect(status.textContent).toContain('failed');
  expect(document.activeElement).toBe(retry);
  retry.click();
  await vi.waitFor(() => expect(status.textContent).toBe('done'));
  expect(calls.filter(c => c.url.endsWith('/versions')).map(c => c.body)).toEqual([calls.at(-1)!.body, calls.at(-1)!.body]); // the same files twice
  // made: said in the heading, with the picture and the name of what was made still in view
  expect([dialog.querySelector('h2')!.textContent, dialog.querySelector('.design-made')!.textContent, !!dialog.querySelector('.design-poster')]).toEqual(['madeTitle', 'Spring', true]);
  dialog.close();
});

test('a QR code with no link of its own says it opens the ad\'s', () => {
  const { dialog, ready } = mount();
  const ad = { clickThrough: 'https://advertiser.test/', creative: { layers: [
    { id: 'a', name: 'Coupon', content: { kind: 'qr' } },
    { id: 'b', name: 'Shop', content: { kind: 'qr' }, click: { url: 'https://shop.test/' } },
  ] } };
  void ready(new Map([['ad.json', JSON.stringify(ad)]]));
  expect([...dialog.querySelectorAll('.design-summary li')].map(li => li.textContent)).toEqual(['layerCount', 'qrToAd', 'qrTo']);
  dialog.close();
});

test('a failed freeze names the kind of file or the connection, never a hashed path or the browser\'s words', async () => {
  const run = async (font: boolean) => {
    const { dialog, ready } = mount();
    const f = files();
    if (font) f.set('assets/font-noto-sans-jp-0123abcd.woff2', new Uint8Array([1]));
    void ready(f);
    confirm(dialog);
    const status = dialog.querySelector<HTMLElement>('.design-status')!;
    await vi.waitFor(() => expect(status.textContent).toContain('failed'));
    const text = status.textContent!;
    dialog.close();
    destroy();
    return text;
  };
  respond = url => (url.endsWith('/presign') ? new Response(null, { status: 500 }) : undefined);
  const font = await run(true);
  expect(font).toContain('fontFailed');
  expect(font).not.toContain('assets/');
  respond = url => { if (url.endsWith('/versions')) throw new TypeError('Failed to fetch'); return undefined; };
  const offline = await run(false);
  expect(offline).toContain('offline');
  expect(offline).not.toContain('Failed to fetch');
});

test('the freeze dialog lists a layer with a check before the rest, so the list\'s scroll never hides one', () => {
  const { dialog, ready } = mount();
  const ad = { creative: { duration: 30, layers: [
    { id: 't1', name: 'Done', content: { kind: 'text', text: 'Spring sale' } },
    { id: 't2', name: 'Left', content: { kind: 'text', text: 'Text' } },
  ] } };
  void ready(new Map([['ad.json', JSON.stringify(ad)]]));
  expect([...dialog.querySelectorAll('.design-summary li')].map(li => li.textContent)).toEqual(['layerCount', 'textIsstillFirst', 'textIs']);
  dialog.close();
});

test('a freeze refused for an ended sign-in says to sign in in another tab, links there, and the retry sends the same files', async () => {
  respond = url => (url.endsWith('/versions') ? new Response(JSON.stringify({ error: 'signIn' }), { status: 401 }) : undefined);
  const { dialog, ready, calls } = mount();
  void ready(files());
  confirm(dialog);
  const status = dialog.querySelector<HTMLElement>('.design-status')!;
  await vi.waitFor(() => expect(status.textContent).toContain('signedOut'));
  const login = status.querySelector<HTMLAnchorElement>('a')!;
  expect([login.getAttribute('href'), login.target, login.textContent]).toEqual(['/login', '_blank', 'signInTab']);
  respond = undefined; // signed in again, in the other tab
  [...dialog.querySelectorAll('button')].find(b => b.textContent === 'retry')!.click();
  await vi.waitFor(() => expect(status.textContent).toBe('done'));
  const made = calls.filter(c => c.url.endsWith('/versions')).map(c => c.body);
  expect(made).toEqual([made[1], made[1]]);
  dialog.close();
});

test('a draft saves itself after an edit, on either side', async () => {
  vi.useFakeTimers();
  try {
    const puts = async (side: string | undefined) => {
      const { app, calls } = mount(side, project);
      app.store.commit(p => ({ ...p, name: 'Autumn' }));
      await vi.advanceTimersByTimeAsync(AUTOSAVE_MS);
      const sent = calls.filter(c => c.method === 'PUT').map(c => c.body.name);
      destroy();
      return sent;
    };
    expect(await puts(undefined)).toEqual(['Autumn']);
    expect(await puts('owner')).toEqual(['Autumn']); // nothing goes on screens until Put on screens
  } finally {
    vi.useRealTimers();
  }
});


test('both sides\' editors say 広告 in Japanese', () => {
  document.documentElement.lang = 'ja';
  try {
    expect(mount('owner').root.textContent).toContain('広告の設定');
    destroy?.();
    document.body.innerHTML = '';
    expect(mount('advertiser').root.textContent).toContain('広告の設定');
  } finally {
    document.documentElement.lang = '';
  }
});

/** The editor's own handlers for kept templates, as Cuelay calls them. */
const KEPT = { id: 't1', name: '昼', project: '{}' };
const button = (dialog: HTMLElement, text: string) => [...dialog.querySelectorAll('button')].find(b => b.textContent === text)!;

test('a slide show is kept under a name', async () => {
  const { dialog, savedTemplates, calls } = mount();
  respond = () => new Response(JSON.stringify(KEPT), { status: 201 });
  const done = savedTemplates.save('{"p":1}');
  const name = dialog.querySelector<HTMLInputElement>('input')!, save = button(dialog, 'keepSave');
  expect(document.activeElement).toBe(name);
  expect(save.disabled).toBe(true);
  name.value = ' ';
  name.dispatchEvent(new Event('input'));
  dialog.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true })); // Enter
  expect(calls).toEqual([]);
  name.value = ' 夜のおすすめ ';
  name.dispatchEvent(new Event('input'));
  expect(save.disabled).toBe(false);
  dialog.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
  dialog.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true })); // twice, sent once
  await done;
  expect(dialog.open).toBe(false);
  expect(calls).toEqual([{ method: 'POST', url: '/api/slide-templates', body: { name: '夜のおすすめ', project: '{"p":1}' } }]);
});

test('a refusal is said and the name stays', async () => {
  const { dialog, savedTemplates } = mount();
  const answers = [() => new Response(JSON.stringify({ error: 'full' }), { status: 409 }), () => new Response(null, { status: 401 }), () => { throw new TypeError('Failed to fetch'); }];
  respond = () => answers.shift()!();
  void savedTemplates.save('{}');
  const name = dialog.querySelector<HTMLInputElement>('input')!;
  name.value = '夜';
  name.dispatchEvent(new Event('input'));
  for (const said of ['full', 'signedOut', 'offline']) {
    button(dialog, 'keepSave').click();
    dialog.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
    await vi.waitFor(() => expect(dialog.querySelector('[role="alert"]')!.textContent).toBe(said));
    expect([dialog.open, name.value, button(dialog, 'keepSave').disabled]).toEqual([true, '夜', false]);
  }
});

test('deleting one asks first', async () => {
  const { dialog, savedTemplates, calls } = mount();
  let gone = savedTemplates.remove(KEPT);
  expect(document.activeElement).toBe(button(dialog, 'cancel'));
  button(dialog, 'cancel').click();
  expect(await gone).toBe(false);
  expect(calls).toEqual([]);
  for (const status of [204, 404]) { // 404: someone else deleted it
    respond = () => new Response(null, { status });
    gone = savedTemplates.remove(KEPT);
    button(dialog, 'keepDeleteIt').click();
    expect(await gone).toBe(true);
    expect(dialog.open).toBe(false);
  }
  expect(calls.map(c => `${c.method} ${c.url}`)).toEqual(Array(2).fill('DELETE /api/slide-templates/t1'));
});

test('a delete that fails is said, and closing it then keeps the template', async () => {
  const { dialog, savedTemplates } = mount();
  respond = () => new Response(null, { status: 500 });
  const gone = savedTemplates.remove(KEPT);
  button(dialog, 'keepDeleteIt').click();
  await vi.waitFor(() => expect(dialog.querySelector('[role="alert"]')!.textContent).toBe('refused'));
  button(dialog, 'cancel').click();
  expect(await gone).toBe(false);
});

test('the kept templates are the server\'s, and signed out says so', async () => {
  const { savedTemplates } = mount();
  respond = () => new Response(JSON.stringify({ items: [KEPT] }));
  expect(await savedTemplates.list()).toEqual([KEPT]);
  respond = () => new Response(null, { status: 401 });
  await expect(savedTemplates.list()).rejects.toThrow('signedOut');
});

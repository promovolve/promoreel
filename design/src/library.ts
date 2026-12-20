// The advertiser's library as a modal: Cuelay's `chooseFile` hook. Videos and images are listed 60 a page, and
// a file uploaded here is added to the library and picked. Everything shown is text or a property of an
// element, never HTML: file names and server messages come as they are.
import type { Chosen } from '../../../cuelay/src/editor/app';
import type { Strings } from './host';
import { ok, upload } from './upload';

export type Meta = { width: number; height: number; duration?: number };
type Kind = 'video' | 'image';
type Item = { id: string; url: string; name: string; kind: Kind; width: number; height: number; duration: number | null };

/** A video's size and length from its metadata, or an image's natural size (0 x 0 for an SVG without one). */
type Unreadable = { badVideo: string; badImage: string };
function readMeta(file: File, kind: Kind, s: Unreadable): Promise<Meta> {
  const url = URL.createObjectURL(file);
  return new Promise<Meta>((resolve, reject) => {
    const done = (f: () => void) => { URL.revokeObjectURL(url); f(); };
    if (kind === 'video') {
      const v = document.createElement('video');
      v.preload = 'metadata';
      v.onloadedmetadata = () => done(() => resolve({ width: v.videoWidth, height: v.videoHeight, duration: v.duration }));
      v.onerror = () => done(() => reject(new Error(s.badVideo)));
      v.src = url;
    } else {
      const i = new Image();
      i.onload = () => done(() => resolve({ width: i.naturalWidth, height: i.naturalHeight }));
      i.onerror = () => done(() => reject(new Error(s.badImage)));
      i.src = url;
    }
  });
}

const chosen = (i: Item): Chosen => ({ url: i.url, name: i.name, width: i.width, height: i.height, ...(i.duration === null ? {} : { duration: i.duration }) });

/** Uploads a file, adds it to the library and returns it as chosen: the modal's upload, and Cuelay's `takeFile` (a drop). */
export function addToLibrary(deps: { fetch: typeof fetch; strings: Unreadable; meta?: (file: File, kind: Kind) => Promise<Meta> }): (file: File, kind: Kind) => Promise<Chosen> {
  const meta = deps.meta ?? ((file: File, kind: Kind) => readMeta(file, kind, deps.strings));
  return async (file, kind) => {
    try {
      const m = await meta(file, kind);
      const ext = file.name.slice(file.name.lastIndexOf('.') + 1).toLowerCase();
      const bytes = new Uint8Array(await file.arrayBuffer());
      const sha256 = await upload(bytes, ext, deps.fetch);
      const r = await deps.fetch('/api/library', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sha256, ext, name: file.name, width: m.width, height: m.height, ...(m.duration === undefined ? {} : { duration: m.duration }), size: bytes.length }),
      });
      return chosen(await ok(r));
    } catch (e) {
      throw new Error(`${file.name}: ${e instanceof Error ? e.message : e}`);
    }
  };
}

const clock = (s: number): string => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

export function chooser(deps: {
  fetch: typeof fetch;
  dialog: HTMLDialogElement;
  open(): void;
  strings: Strings;
  meta?: (file: File, kind: Kind) => Promise<Meta>;
}): (kind: Kind) => Promise<Chosen | null> {
  const { dialog, strings: s } = deps;
  const add = addToLibrary(deps);
  const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text = '', className = ''): HTMLElementTagNameMap[K] => {
    const e = document.createElement(tag);
    e.textContent = text;
    if (className) e.className = className;
    return e;
  };
  return kind => new Promise<Chosen | null>(resolve => {
    let settled = false;
    const finish = (c: Chosen | null): void => { if (settled) return; settled = true; resolve(c); dialog.close(); };
    dialog.addEventListener('close', () => { if (!settled) { settled = true; resolve(null); } }, { once: true });

    const status = el('p', '', 'design-status');
    const grid = el('div', '', 'design-library');
    const more = el('button', s.more);
    more.hidden = true;
    const close = el('button', s.close);
    close.addEventListener('click', () => finish(null));
    const input = el('input');
    input.type = 'file';
    input.hidden = true;
    input.accept = kind === 'video' ? 'video/mp4,.mp4' : 'image/png,image/jpeg,image/webp,image/svg+xml';
    const choose = el('button', kind === 'video' ? s.uploadVideo : s.uploadImage);
    choose.addEventListener('click', () => input.click());

    let next: string | null = null;
    const base = `/api/library?kind=${kind}`;

    function tile(item: Item): HTMLElement {
      const pick = el('button', '', 'design-tile');
      if (item.kind === 'video') {
        const v = el('video');
        v.src = item.url;
        v.preload = 'metadata';
        v.muted = true;
        pick.append(v, el('span', item.name), el('span', item.duration === null ? '' : clock(item.duration), 'design-note'));
      } else {
        const img = el('img');
        img.src = item.url;
        img.alt = '';
        pick.append(img, el('span', item.name));
      }
      pick.addEventListener('click', () => finish(chosen(item)));
      const remove = el('button', s.remove, 'design-remove');
      remove.setAttribute('aria-label', `${s.remove}: ${item.name}`);
      // Removing can't be undone: the first press asks, the second removes.
      remove.addEventListener('blur', () => { delete remove.dataset.sure; remove.textContent = s.remove; });
      remove.addEventListener('click', async () => {
        if (remove.dataset.sure === undefined) {
          remove.dataset.sure = '';
          remove.textContent = s.removeSure;
          return;
        }
        try {
          const r = await deps.fetch(`/api/library/${item.id}`, { method: 'DELETE' });
          await ok(r);
          li.remove();
          if (!grid.children.length) status.textContent = s.empty;
        } catch (e) {
          status.textContent = `${item.name}: ${e instanceof Error ? e.message : e}`;
        }
      });
      const li = el('div', '', 'design-item');
      li.append(pick, remove);
      return li;
    }

    async function load(after?: string): Promise<void> {
      try {
        let r = await deps.fetch(after ? `${base}&after=${encodeURIComponent(after)}` : base);
        if (after && r.status === 400) { // the cursor's item was removed: start again from the first page
          grid.replaceChildren();
          r = await deps.fetch(base);
        }
        const page = await ok(r);
        grid.append(...(page.items as Item[]).map(tile));
        next = page.next ?? null;
        more.hidden = next === null;
        status.textContent = grid.children.length ? '' : s.empty;
      } catch (e) {
        status.textContent = e instanceof Error ? e.message : String(e);
      }
    }
    more.addEventListener('click', () => { if (next) void load(next); });

    input.addEventListener('change', async () => {
      const file = input.files?.[0];
      input.value = '';
      if (!file) return;
      choose.disabled = true;
      status.textContent = s.uploadingFile.replace('{name}', file.name);
      try {
        finish(await add(file, kind));
      } catch (e) {
        status.textContent = e instanceof Error ? e.message : String(e);
        choose.disabled = false;
      }
    });

    dialog.replaceChildren(el('h2', kind === 'video' ? s.videos : s.images), choose, input, status, grid, more, close);
    deps.open();
    void load();
  });
}

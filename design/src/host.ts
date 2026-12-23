// The plugin: Cuelay's editor on Promoreel's /design/{id}. Save (and autosave) goes to the ad; "Ready to book"
// ("Put on screens" for an owner) saves, then freezes the ad as a version. Videos and images come from the advertiser's library. Its own strings come from the page, in the advertiser's language.
import { mountApp, type SavedTemplate } from '../../../cuelay/src/editor/app';
import { emptyProject, parseProject, serializeProject } from '../../../cuelay/src/project/project';
import { freeze } from './freeze';
import { ADVERTISER_EN, JA, OWNER_EN } from './ja';
import { addToLibrary, chooser } from './library';
import { isExample, slideTemplates } from './templates';
import { upload } from './upload';

export type Strings = Record<
  'ready' | 'readyNote' | 'kept' | 'cancel' | 'untitled' | 'nameHint' | 'nameLabel' | 'shownFor' | 'posterAt' | 'toCheck' | 'stillFirst' | 'coversAll' | 'madeTitle' | 'signedOut' | 'signInTab' | 'textIs' | 'videoIs' | 'layerCount' | 'questionIs' | 'qrTo' | 'qrToAd' | 'qrNowhere' | 'retry' | 'refused' | 'offline' | 'fontFailed' | 'imageFailed' | 'badVideo' | 'badImage' | 'noVideo' | 'saving' | 'uploading' | 'making' | 'done' | 'already' | 'next' | 'failed' | 'close' | 'signIn' | 'dropCuelay' | 'unopenable' | 'toAds' | 'videos' | 'images' | 'uploadVideo' | 'uploadImage' | 'uploadingFile' | 'more' | 'empty' | 'remove' | 'removeSure' | 'autoSavedAt' | 'autosaving' | 'unsaved' | 'notSaved' | 'versionAt' | 'versionBehind' | 'newVersion' | 'keepTitle' | 'keepNote' | 'keepName' | 'keepSave' | 'keepDelete' | 'keepDeleteIt',
  string
>;
/** `side` 'owner': a version goes on its own screens, so the dialog offers no booking. */
/** `saved` and `version`: ISO times of the last save and of the newest version (null: none yet), for the bar's status;
 *  `behind`: saved since it was last made a version (the server's word, as the ad list says it). */
export type Data = { adId: string; name: string; project: string; origin: string; mediaBase: string; strings: Strings; side?: string; saved?: string | null; version?: string | null; behind?: boolean };
type Files = Map<string, string | Uint8Array>;

const textOf = (v: string | Uint8Array | undefined): string => (v === undefined || typeof v === 'string' ? v ?? '' : new TextDecoder().decode(v));

/** The QR codes of an export's ad.json, in layer order: each one's name and where a scan goes (its own link,
 * else the ad's), '' for nowhere. */
export function qrsOf(adJson: string): { name: string; url: string; ad: boolean; in?: number; out?: number }[] {
  try {
    const d = JSON.parse(adJson);
    return (d.creative?.layers ?? [])
      .filter((l: any) => l?.content?.kind === 'qr')
      .map((l: any) => ({ name: String(l.name ?? l.id ?? ''), url: String(l.click?.url || d.clickThrough || ''), ad: !l.click?.url && !!d.clickThrough, ...spanOf(l) }));
  } catch {
    return [];
  }
}

/** When a layer shows, on the timeline, in tenths of a second; nothing for one that follows an event. */
const spanOf = (l: any): { in?: number; out?: number } =>
  (typeof l?.timing?.in === 'number' && typeof l?.timing?.out === 'number' ? { in: Math.round(l.timing.in * 10) / 10, out: Math.round(l.timing.out * 10) / 10 } : {});

/** What an export's ad.json plays, for the freeze dialog: its length, how many layers, and each question. */
type Span = { in?: number; out?: number };
export function shippedOf(ad: string | { creative?: unknown }): {
  seconds: number; layers: number; questions: ({ id: string; name: string; question: string; choices: string[] } & Span)[]; texts: ({ id: string; name: string; text: string } & Span)[];
} {
  try {
    const c = (typeof ad === 'string' ? JSON.parse(ad) : ad).creative ?? {};
    const layers: any[] = c.layers ?? [];
    return {
      seconds: Number(c.duration) || 0,
      layers: layers.length,
      questions: layers.filter(l => l?.content?.kind === 'card')
        .map(l => ({ id: String(l.id ?? ''), name: String(l.name ?? l.id ?? ''), question: String(l.content.question ?? ''), choices: (l.content.choices ?? []).map(String), ...spanOf(l) })),
      texts: layers.filter(l => l?.content?.kind === 'text' || l?.content?.kind === 'marquee')
        .map(l => ({ id: String(l.id ?? ''), name: String(l.name ?? l.id ?? ''), text: String(l.content.text ?? ''), ...spanOf(l) })),
    };
  } catch {
    return { seconds: 0, layers: 0, questions: [], texts: [] };
  }
}

/** The words Cuelay gives a new text, marquee or question, in English and as the page shows them: still there means unwritten. */
const FIRST_WORDS = new Set(['Text', 'Your message here', 'Have you heard of this brand?'].flatMap(k => [k, JA[k] ?? k]));

/** What to check before a version is made: words a layer was added with (a template's example too), a question over the whole video. */
function checksOf(shipped: ReturnType<typeof shippedOf>) {
  return {
    unwritten: [...shipped.texts.map(x => ({ id: x.id, name: x.name, text: x.text })), ...shipped.questions.map(q => ({ id: q.id, name: q.name, text: q.question }))]
      .filter(x => FIRST_WORDS.has(x.text.trim()) || isExample(x.id, x.text)),
    covering: shipped.questions.filter(q => q.in !== undefined && q.in <= 0.1 && q.out! >= shipped.seconds - 0.1),
  };
}

/** How long after the last edit an advertiser's draft saves itself. */
export const AUTOSAVE_MS = 2000;

/** The poster's height in the freeze dialog; the frame is drawn at that scale, whatever its shape. */
const POSTER_HEIGHT = 200;

export function host(root: HTMLElement, data: Data, fetchFn: typeof fetch = (...a) => fetch(...a)) {
  const s = data.strings;
  /** A bare status (no message from the server) in words: what happened and what to do. */
  /** A name bookings and reports would show as no name at all. */
  const isFirst = (n: string): boolean => [s.untitled, 'Untitled', ''].includes(n.trim());
  const said = (m: string): string => m.replace(/^HTTP (\d+)$/, (_, n: string) => s.refused.replace('{status}', n));
  /** A failed freeze in words: the connection (fetch's TypeError), or which kind of file, never its hashed path. */
  /** The sign-in ended: the API's own words (alone, or after a file's path), a bare 401, or a save's. */
  const signedOut = (e: unknown): boolean => {
    const m = e instanceof Error ? e.message : String(e);
    return m === s.signIn || m.endsWith(`: ${s.signIn}`) || /HTTP 401$/.test(m) || m === s.signedOut;
  };
  const failure = (e: unknown): string => {
    if (e instanceof TypeError) return s.offline;
    if (signedOut(e)) return s.signedOut;
    const m = e instanceof Error ? e.message : String(e);
    const [, path, why] = /^assets\/([^:]+): (.*)$/s.exec(m) ?? [];
    return path ? (path.startsWith('font-') ? s.fontFailed : s.imageFailed).replace('{why}', said(why)) : said(m);
  };

  // A project this editor can't open would start empty, and the next Save would overwrite the advertiser's
  // work with that: don't mount, say so, and offer the way back.
  if (data.project) {
    try {
      parseProject(data.project);
    } catch {
      const p = root.appendChild(document.createElement('p'));
      p.textContent = s.unopenable + ' ';
      const a = p.appendChild(document.createElement('a'));
      a.href = '/ads';
      a.textContent = s.toAds;
      return undefined;
    }
  }

  // The bar's status (design.html's [data-state]; a failed save is Cuelay's alert): unsaved changes,
  // else when the ad was last saved (an advertiser's saves itself, so only that it did); for an advertiser, its newest bookable
  // version and whether what is on screen differs from it. It follows every edit: a state
  // is "the saved one" or "the version's" by identity, as Cuelay's own unsaved check (undo back is clean).
  const bar = document.querySelector<HTMLElement>('[data-state]');
  // Which version bookings play is a live region of its own; the save state beside it is not (it changes at every pause).
  const savedText = document.createTextNode(''), plays = document.createElement('span');
  plays.setAttribute('role', 'status');
  bar?.append(savedText, plays);
  let savedAt = data.saved ? new Date(data.saved) : null;
  let versionAt = data.version ? new Date(data.version) : null;
  let savedState: unknown; // set at mount: the project as loaded is the saved one
  let versionState: unknown; // the project the newest version was made from, when known
  const when = (d: Date): string =>
    d.toLocaleString(document.documentElement.lang || undefined, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  /** The draft saves itself (Cuelay's autosave): an edit is "saving", not a worry, until a save fails. */
  let saveFailed = false;
  /** An advertiser's draft is ahead of its newest version (a version made elsewhere and never saved here can't be told apart).
   *  While the editor mounts, before the loaded project is known by identity, the server's times say it: saved after the version. */
  const behindOf = (now: unknown): boolean => !!versionAt && (savedState === undefined
    ? !!data.behind
    : now !== versionState && !(!savedAt && now === savedState));
  function state(): void {
    if (!bar) return;
    const now = app.store.state, unsaved = now !== savedState;
    // bold: something only the person can settle
    const worry = unsaved && saveFailed;
    // A version but no save (made elsewhere): what the editor holds can't be told apart from it, so only the version is said.
    const untold = !savedAt && !unsaved && !!versionAt;
    const saved = untold ? '' : unsaved ? (worry ? s.unsaved : s.autosaving) : savedAt ? s.autoSavedAt : s.notSaved;
    // Behind: a sentence, in the text's colour, on what plays; "saved" must never read as "live".
    const behind = behindOf(now);
    const version = versionAt ? (behind ? s.versionBehind : s.versionAt).replace('{time}', when(versionAt)) : '';
    bar.toggleAttribute('data-behind', behind);
    savedText.data = saved && version ? `${saved} · ` : saved;
    if (plays.textContent !== version) plays.textContent = version; // announced only when it changes
    bar.toggleAttribute('data-unsaved', worry); // said in the text's own colour, not muted
  }

  /** The text last saved, so a Save that changed nothing isn't sent again. */
  let last = JSON.stringify([data.name, data.project]);
  /** The save in flight (or the last one): a second Save waits for it. */
  let saving: Promise<void> = Promise.resolve();

  /** Throws what the server said against it, in words. */
  async function taken(r: Response): Promise<void> {
    // Not a redirect to sign-in: the unsaved project would be lost.
    if (r.status === 401) throw new Error(s.signedOut);
    if (!r.ok) throw new Error((await r.json().catch(() => null))?.error || said(`HTTP ${r.status}`));
  }

  /** Saves `project`, the text of the editor's state `at`. */
  async function put(name: string, project: string, at: unknown): Promise<void> {
    const key = JSON.stringify([name, project]);
    if (key === last) { savedState = at; state(); return; }
    const r = await fetchFn(`/api/ads/${data.adId}/project`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, project }),
    });
    await taken(r);
    last = key;
    saveFailed = false;
    savedAt = new Date();
    savedState = at;
    state();
  }
  const queue = (name: string, text: string, at: unknown): Promise<void> => (saving = saving.catch(() => {}).then(() => put(name, text, at)));
  async function save(file: string, text: string): Promise<void> {
    try {
      await queue(file.replace(/\.cuelay$/, ''), text, app.store.state);
    } catch (e) {
      // In words (never the browser's "Failed to fetch"); the bar turns to a worry.
      saveFailed = true;
      state();
      throw new Error(failure(e));
    }
  }

  // The plugin's dialog, outside Cuelay's DOM. Everything in it is text, never HTML: the server's
  // messages are shown as they come.
  const dialog = document.body.appendChild(document.createElement('dialog'));
  dialog.className = 'design-dialog';
  let busy = false;
  dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
  // While it is open the editor takes nothing: it is inert to the pointer and focus, and no key press reaches
  // Cuelay's document-level shortcuts (arrows, Delete, undo), whatever the key's target. Default actions
  // (Escape closing the dialog, Enter on a button, Tab) still happen.
  const keys = (e: KeyboardEvent): void => e.stopPropagation();
  function open(): void {
    if (dialog.open) return;
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null; // what opened it gets focus back
    root.toggleAttribute('inert', true);
    window.addEventListener('keydown', keys, true);
    dialog.showModal();
    const title = dialog.querySelector('h2') ?? dialog.querySelector('p'); // named by its heading, or a notice by what it says
    if (title) { title.id ||= 'design-dialog-title'; dialog.setAttribute('aria-labelledby', title.id); } else dialog.removeAttribute('aria-labelledby');
    dialog.focus();
    dialog.addEventListener('close', () => {
      root.toggleAttribute('inert', false);
      window.removeEventListener('keydown', keys, true);
      back?.focus();
    }, { once: true });
  }

  function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = '', className = ''): HTMLElementTagNameMap[K] {
    const e = document.createElement(tag);
    e.textContent = text;
    if (className) e.className = className;
    return e;
  }

  /** Asks in the dialog, with `field` a name to fill in; `go`'s button sends it. True once `send` is through,
   * false when closed without; a failure is said and the dialog stays, with what was typed. */
  function ask(title: string, go: string, send: (name: string) => Promise<void>, field?: { note: string; label: string }): Promise<boolean> {
    const form = el('form'), yes = el('button', go, 'design-next'), no = el('button', s.cancel);
    const name = el('input', '', 'design-name'), why = el('p');
    let through = false;
    no.type = 'button';
    no.addEventListener('click', () => dialog.close());
    why.setAttribute('role', 'alert');
    name.maxLength = 100;
    const ready = (): void => { yes.disabled = busy || (!!field && !name.value.trim()); no.disabled = busy; };
    name.addEventListener('input', ready);
    form.addEventListener('submit', async e => {
      e.preventDefault();
      if (busy || (field && !name.value.trim())) return;
      busy = true;
      ready();
      why.textContent = '';
      try {
        await send(name.value.trim());
        through = true;
      } catch (x) {
        why.textContent = failure(x);
      } finally {
        busy = false;
        ready();
      }
      if (through) dialog.close();
      else (field ? name : yes).focus(); // disabled while it was sent, the button lost it
    });
    const actions = el('p', '', 'design-actions');
    actions.append(yes, no);
    if (field) {
      const label = el('label', '', 'design-field');
      label.append(el('span', field.label), name);
      form.append(el('p', field.note), label);
    }
    form.append(why, actions);
    dialog.replaceChildren(el('h2', title), form);
    ready();
    open();
    (field ? name : no).focus();
    // after open()'s own listener: the editor takes focus again before the answer is acted on
    return new Promise(resolve => dialog.addEventListener('close', () => resolve(through), { once: true }));
  }

  /** The organisation's own templates, for Cuelay's picker. */
  const KEPT = '/api/slide-templates';
  const savedTemplates = {
    async list(): Promise<SavedTemplate[]> {
      try {
        const r = await fetchFn(KEPT);
        await taken(r);
        return (await r.json()).items;
      } catch (e) {
        throw new Error(failure(e));
      }
    },
    async save(project: string): Promise<void> {
      await ask(s.keepTitle, s.keepSave, async name => taken(await fetchFn(KEPT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, project }),
      })), { note: s.keepNote, label: s.keepName });
    },
    remove: (t: SavedTemplate): Promise<boolean> => ask(s.keepDelete.replace('{name}', () => t.name), s.keepDeleteIt, async () => {
      const r = await fetchFn(`${KEPT}/${t.id}`, { method: 'DELETE' });
      if (r.status !== 404) await taken(r); // 404: someone else deleted it
    }),
  };

  /** Shows a message with a Close button. */
  function tell(...lines: string[]): void {
    const close = el('button', s.close);
    close.addEventListener('click', () => dialog.close());
    dialog.replaceChildren(...lines.map(l => el('p', l)), close);
    open();
  }

  /** Saves, then freezes the ad; resolves when the dialog closes, so Cuelay's button stays "Exporting…" until then. */
  /** What the canvas shows now, as a picture: the video's frame drawn, the stage's layers copied over it at
   * the poster's scale. Nothing in it is live: it is inert and hidden from screen readers, which read the caption. */
  function poster(): HTMLElement | null {
    const frame = root.querySelector<HTMLElement>('.cuelay-frame'), stage = frame?.querySelector('.cuelay-stage-root');
    if (!frame || !stage) return null;
    const { width, height } = app.store.state.creative.frame, k = POSTER_HEIGHT / height;
    const fig = el('figure', '', 'design-poster');
    const shot = fig.appendChild(el('div', '', 'design-shot'));
    Object.assign(shot.style, { width: `${width * k}px`, height: `${POSTER_HEIGHT}px` });
    const inner = shot.appendChild(el('div'));
    Object.assign(inner.style, { width: `${width}px`, height: `${height}px`, transform: `scale(${k})` });
    inner.style.setProperty('--k', String(k));
    inner.inert = true;
    inner.setAttribute('aria-hidden', 'true');
    // a slide show's slide: the canvas draws it under the layers, with no video behind
    const slide = frame.querySelector('.cuelay-slide');
    if (slide) inner.append(slide.cloneNode(true));
    const video = frame.querySelector('video');
    if (video && video.readyState >= 2 && video.videoWidth) {
      const c = inner.appendChild(document.createElement('canvas'));
      c.width = video.videoWidth;
      c.height = video.videoHeight;
      try { c.getContext('2d')?.drawImage(video, 0, 0); } catch { c.remove(); }
    }
    inner.append(stage.cloneNode(true));
    fig.append(el('figcaption', s.posterAt.replace('{time}', String(Math.round(app.ui().time * 10) / 10))));
    return fig;
  }

  function ready(files: Files): Promise<void> {
    // Focus goes back to the button that opened it: Cuelay disables it while this runs, so once it is enabled again.
    const closed = (): Promise<void> => new Promise(resolve => dialog.addEventListener('close', () => {
      resolve();
      setTimeout(() => { if (document.activeElement === document.body) root.querySelector<HTMLElement>('[data-action="export"]')?.focus(); });
    }, { once: true }));
    if (!files.has('ad.json')) {
      tell(s.noVideo);
      return closed();
    }
    // The project as Cuelay built `files` from: what is saved before the freeze, so the two agree.
    const take = () => ({ name: app.store.state.name || s.untitled, text: serializeProject(app.store.state), at: app.store.state });
    let snapshot = take();
    const status = el('p', '', 'design-status');
    status.setAttribute('role', 'status'); // saving, uploading, made or not: announced as it changes
    status.tabIndex = -1;
    const close = el('button', s.close);
    close.addEventListener('click', () => dialog.close());
    const retry = el('button', s.retry, 'design-next');
    // What is being made stays in view while it is made and after: the picture and the name.
    const made = el('p', '', 'design-made');
    const run = (): void => {
      made.textContent = snapshot.name;
      dialog.replaceChildren(title, ...(picture ? [picture] : []), made, status, el('p', '', 'design-actions'));
      dialog.lastElementChild!.append(close);
      status.focus(); // the button pressed is gone: focus where the news is
      void book();
    };
    retry.addEventListener('click', run);

    async function book(): Promise<void> {
      busy = true;
      close.disabled = true;
      try {
        status.textContent = s.saving;
        if (serializeProject(app.store.state) === snapshot.text) {
          // Unchanged since the export: Cuelay's own Save, which then marks the project saved.
          root.querySelector<HTMLButtonElement>('[data-action="save"]')!.click();
          await saving;
        } else {
          await queue(snapshot.name, snapshot.text, snapshot.at); // the editor stays unsaved: it holds something else
        }
        const v = await freeze(files, {
          adId: data.adId,
          fetch: fetchFn,
          progress: (done, total) => { status.textContent = done < total ? s.uploading.replace('{done}', `${done}`).replace('{total}', `${total}`) : s.making; },
        });
        status.textContent = v.created ? s.done : s.already;
        if (v.created) versionAt = new Date();
        versionState = snapshot.at;
        state();
        // What comes next, one step away: an advertiser books. An owner's playlist is in a slot, not one step away.
        const next = el('a', s.next, 'design-next');
        next.href = '/venues'; // booking starts from the search; the ad is chosen in the 申込書
        const actions = data.side === 'owner' ? [close] : [next, close];
        title.textContent = s.madeTitle;
        dialog.replaceChildren(title, ...(picture ? [picture] : []), made, status, el('p', '', 'design-actions')); // what a version commits to was said before it was made
        dialog.lastElementChild!.append(...actions);
        actions[0].focus();
      } catch (e) {
        status.replaceChildren(el('strong', s.failed), ' ', failure(e));
        if (signedOut(e)) {
          // Signed in again in another tab, this one is signed in too: the retry below then sends the same snapshot.
          const login = el('a', s.signInTab);
          Object.assign(login, { href: '/login', target: '_blank', rel: 'noopener' });
          status.append(' ', login);
        }
        // The same snapshot again, without closing and confirming again: the work is still here
        dialog.lastElementChild!.replaceChildren(retry, close);
        retry.focus();
      } finally {
        busy = false;
        close.disabled = false;
      }
    }

    // First what it commits to, and only its button makes the version: what bookings will play (name, video,
    // layers, each question, where each QR code goes), and that later edits don't reach them. Focus starts on
    // the way back, so an Enter doesn't commit. It and its heading say the button that was pressed.
    const pressed = behindOf(app.store.state) ? s.newVersion : s.ready;
    const go = el('button', pressed, 'design-next');
    const cancel = el('button', s.cancel);
    cancel.addEventListener('click', () => dialog.close());
    go.addEventListener('click', () => {
      // A name typed here is the project's, as if typed in the toolbar: saved with it (the ad's files don't hold it).
      const named = name.value.trim();
      if (named && named !== snapshot.name) { app.store.commit(p => ({ ...p, name: named })); snapshot = take(); }
      run();
    });
    const ad = textOf(files.get('ad.json')), shipped = shippedOf(ad), now = app.store.state;
    const fill = (t: string, v: Record<string, string | number>) => t.replace(/\{(\w+)\}/g, (m, k: string) => (k in v ? String(v[k]) : m));
    const title = el('h2', pressed);
    // The name, editable here: it is what bookings and reports show, and a first name is said to be one.
    const name = el('input', '', 'design-name');
    name.value = snapshot.name;
    const label = el('label', '', 'design-field');
    label.append(el('span', s.nameLabel), name);
    // What to check first, where it is about: a first name under the name (it also keeps the button from making
    // it, as bookings and reports show the name); words a layer was added with, or a question over the whole
    // video, on that layer's row of the list below.
    const first = (): boolean => isFirst(name.value);
    const hint = el('p', s.nameHint, 'design-check');
    label.after(hint);
    const { unwritten, covering } = checksOf(shipped);
    const marked = (li: HTMLElement, id: string): HTMLElement => {
      if (unwritten.some(x => x.id === id)) li.append(el('strong', s.stillFirst, 'design-check'));
      if (covering.some(q => q.id === id)) li.append(el('strong', s.coversAll, 'design-check'));
      return li;
    };
    const named = (): void => {
      hint.hidden = !first();
      go.disabled = first();
    };
    name.addEventListener('input', named);
    named();
    const during = (q: { in?: number; out?: number }): string => (q.in === undefined ? '' : `（${fill(s.shownFor, { in: q.in, out: q.out! })}）`);
    const summary = el('ul', '', 'design-summary');
    // A row with a check comes first, so the list's scroll never hides one; the count above says how many.
    const flagged = (li: HTMLElement): number => Number(!li.querySelector('.design-check'));
    const layerRows = [
      ...shipped.texts.map(x => marked(el('li', fill(s.textIs, { name: x.name, text: x.text }) + during(x)), x.id)),
      ...shipped.questions.map(q => marked(el('li', fill(s.questionIs, { name: q.name, question: q.question, choices: q.choices.join(' / ') }) + during(q)), q.id)),
    ].sort((a, b) => flagged(a) - flagged(b));
    const checks = unwritten.length + covering.length;
    const count = el('p', checks ? s.toCheck.replace('{n}', String(checks)) : '', 'design-check');
    count.hidden = !checks;
    summary.append(
      ...(now.reference ? [el('li', fill(s.videoIs, { name: now.reference.name, seconds: Math.round(shipped.seconds * 10) / 10 }))] : []),
      el('li', fill(s.layerCount, { n: shipped.layers })),
      ...layerRows,
      // a QR code with no link of its own opens the ad's: said so, as it is the same link everywhere
      ...qrsOf(ad).map(q => el('li', (q.url ? fill(q.ad ? s.qrToAd : s.qrTo, { name: q.name, url: q.url }) : fill(s.qrNowhere, { name: q.name })) + during(q))),
    );
    const picture = poster();
    dialog.replaceChildren(title, el('p', s.readyNote), ...(picture ? [picture] : []), label, hint, count, summary, ...(s.kept ? [el('p', s.kept, 'design-note')] : []), el('p', '', 'design-actions'));
    dialog.lastElementChild!.append(go, cancel);
    open();
    // Focus starts on the way back, or on the name when that is what keeps it from being made.
    if (first()) { name.focus(); name.select(); } else cancel.focus();
    return closed();
  }

  /** A rendered slide show: stored like any asset (no library row), named by the same URL a library video has. */
  const uploadVideo = async (bytes: Uint8Array, name: string, meta: { width: number; height: number; duration: number }) => {
    const sha = await upload(bytes, 'mp4', fetchFn);
    return { url: `${data.mediaBase}assets/${sha}.mp4`, name, ...meta };
  };

  const app = mountApp(root, {
    // a new ad has no project yet: an empty one, named as Promoreel named the ad (Cuelay's own is English)
    project: data.project || serializeProject({ ...emptyProject(), name: data.name || emptyProject().name }),
    fileMenu: false,
    tags: false,
    answers: false, // each booking sets its own answer link (bookings.py _params)
    adUrls: false, // a screen's links come from its booking (scans.with_short_links), never from AdParameters
    devTools: false,
    pins: false, // every player plays the ad at its own shape: a layer's pins would change nothing
    place: 'screen', // venue screens first: what an advertiser checks and previews unless it picks a web page
    chooseFile: chooser({ fetch: fetchFn, dialog, open, strings: s }),
    takeFile: addToLibrary({ fetch: fetchFn, strings: s }),
    uploadVideo,
    templates: slideTemplates(document.documentElement.lang === 'ja'),
    savedTemplates,
    save,
    autosave: AUTOSAVE_MS, // the draft saves itself a moment after each edit (a save makes no version)
    exportTo: {
      // what pressing it does now: the first version, or a new one once the draft is ahead
      label: p => (behindOf(p) ? s.newVersion : s.ready), baseUrl: data.mediaBase, direct: true, run: ready,
      // no note under the button: the dialog shows what will play and flags what to look at, and a QR code with
      // no link already dims the button and marks the canvas
    }, // what it commits to is said before it runs
    // the editor's own words, in the page's language; an owner's say video, not ad
    words: document.documentElement.lang === 'ja' ? JA : data.side === 'owner' ? OWNER_EN : ADVERTISER_EN,
    scans: true, // Promoreel's screens show a member's scan (the owner's site claims it, /screen/events tells the screen)
  });

  savedState = app.store.state;
  // Not saved after the newest version: the loaded project is that version's (as far as the server knows).
  if (savedAt && !data.behind) versionState = app.store.state; // never saved: no version is of it
  app.store.subscribe(state);
  state();

  // With the file menu hidden a dropped .cuelay would still open in place of the ad's project.
  root.addEventListener('drop', e => {
    if (![...(e.dataTransfer?.files ?? [])].some(f => f.name.toLowerCase().endsWith('.cuelay'))) return;
    e.preventDefault();
    e.stopPropagation();
    tell(s.dropCuelay);
    // the canvas never sees this drop, so tell it the drag left (or it stays highlighted)
    try { e.target?.dispatchEvent(new DragEvent('dragleave', { bubbles: true, dataTransfer: e.dataTransfer })); } catch { /* only the highlight */ }
  }, true);

  return { app, dialog, ready, uploadVideo, savedTemplates };
}

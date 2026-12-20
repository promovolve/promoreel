// A venue screen's files (videos, image layers, fonts), saved on the device so a restart with no network still
// plays them. Files are named by their content, so a URL never changes what it holds: saved once, good for ever.
// Each is kept until KEEP_MS after the last list that named it, so the next time band or day finds it there.
import type { Ad } from '../../../../cuelay/src/player/slot';

export const KEEP_MS = 7 * 86_400_000;

/** The URLs an ad loads: its video, its fonts, its image layers. */
export function fileUrls(ad: Ad): string[] {
  const urls = [ad.videoUrl, ...ad.creative.fonts.map(f => f.src)];
  for (const l of ad.creative.layers) if (l.content.kind === 'image') urls.push(l.content.src);
  return [...new Set(urls)];
}

/** A copy of the ad with each of those URLs replaced. */
export function swapUrls(ad: Ad, to: (url: string) => string): Ad {
  const c = ad.creative;
  return {
    ...ad,
    videoUrl: to(ad.videoUrl),
    creative: {
      ...c,
      fonts: c.fonts.map(f => ({ ...f, src: to(f.src) })),
      layers: c.layers.map(l => (l.content.kind === 'image' ? { ...l, content: { ...l.content, src: to(l.content.src) } } : l)),
    },
  };
}

/** What Files needs of Cache Storage: a real `Cache` fits. */
export type FileCache = {
  match(url: string): Promise<Response | undefined>;
  put(url: string, r: Response): Promise<void>;
  delete(url: string): Promise<boolean>;
};

export class Files {
  private blobs = new Map<string, string>(); // a saved file's blob: URL, made once
  private cleared = 0; // a save that began before the last clear keeps nothing more
  constructor(
    private cache: FileCache,
    private store: { get(): string | null; set(v: string): void }, // {url: when a list last named it}
    private get: (url: string) => Promise<Response>,
    private log: (line: string) => void,
  ) {}

  private needed(): Record<string, number> {
    try { const v = JSON.parse(this.store.get() ?? '{}'); return v && typeof v === 'object' ? v : {}; } catch { return {}; }
  }
  private keep(n: Record<string, number>): void { try { this.store.set(JSON.stringify(n)); } catch { /* full: kept next time */ } }

  /** Saves what the list names and isn't saved yet, one file at a time; one that fails is skipped (it plays
   *  from the network). Then deletes what no list has named for KEEP_MS. */
  async save(ads: Ad[], now: number): Promise<void> {
    const gen = this.cleared;
    const n = this.needed();
    const urls = [...new Set(ads.flatMap(fileUrls))];
    for (const u of urls) n[u] = now;
    this.keep(n);
    for (const u of urls) {
      if (await this.cache.match(u)) continue;
      try {
        const r = await this.get(u);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        if (gen !== this.cleared) return;
        await this.cache.put(u, r);
      } catch (e) {
        this.log(`not saved: ${u}: ${e instanceof Error ? e.message : e}`);
      }
    }
    for (const [u, at] of Object.entries(n)) {
      if (at >= now - KEEP_MS) continue;
      await this.drop(u);
      delete n[u];
    }
    if (gen === this.cleared) this.keep(n);
  }

  /** The ad with each saved file as a blob: URL; a file not saved keeps its network URL. */
  async localize(ad: Ad): Promise<Ad> {
    for (const u of fileUrls(ad)) {
      if (this.blobs.has(u)) continue;
      const r = await this.cache.match(u);
      if (r) this.blobs.set(u, URL.createObjectURL(await r.blob()));
    }
    return swapUrls(ad, u => this.blobs.get(u) ?? u);
  }

  async clear(): Promise<void> {
    this.cleared++;
    for (const u of Object.keys(this.needed())) await this.drop(u);
    for (const u of [...this.blobs.keys()]) await this.drop(u);
    this.keep({});
  }

  private async drop(u: string): Promise<void> {
    await this.cache.delete(u);
    const b = this.blobs.get(u);
    if (b) { URL.revokeObjectURL(b); this.blobs.delete(u); }
  }
}

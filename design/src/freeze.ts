// "Ready to book": every image and font of the export goes to Promoreel's storage, then ad.json
// becomes a version of the ad. The server checks everything again; this only sends.

import { ok, upload } from './upload';

export type Api = {
  adId: string;
  fetch: typeof fetch;
  /** Called with the assets sent so far and their count: before the first and after each. */
  progress?: (done: number, total: number) => void;
};

const bytesOf = (v: string | Uint8Array): Uint8Array => (typeof v === 'string' ? new TextEncoder().encode(v) : v);
const textOf = (v: string | Uint8Array | undefined): string => (v === undefined || typeof v === 'string' ? v ?? '' : new TextDecoder().decode(v));

export async function freeze(files: Map<string, string | Uint8Array>, api: Api): Promise<{ id: string; created: boolean }> {
  // The licences (*.OFL.txt) stay in the export only; the creative never names them.
  const assets = [...files].filter(([path]) => path.startsWith('assets/') && !path.endsWith('.txt'));
  const hashes: Record<string, string> = {};
  api.progress?.(0, assets.length);
  // ponytail: one asset at a time; parallel uploads if a big ad makes this slow.
  for (const [i, [path, value]] of assets.entries()) {
    try {
      const ext = path.slice(path.lastIndexOf('.') + 1).toLowerCase();
      hashes[path] = await upload(bytesOf(value), ext, api.fetch);
      api.progress?.(i + 1, assets.length);
    } catch (e) {
      if (e instanceof TypeError) throw e; // fetch's own: the connection, not this file
      throw new Error(`${path}: ${e instanceof Error ? e.message : e}`); // which file the advertiser has to fix
    }
  }
  const licences: Record<string, string> = {};
  for (const path of Object.keys(hashes)) {
    const id = /^assets\/font-([a-z0-9][a-z0-9-]*)-[0-9a-f]{8}\.(ttf|woff2)$/.exec(path)?.[1];
    const text = id ? files.get(`assets/font-${id}.OFL.txt`) : undefined;
    if (text !== undefined) licences[path] = textOf(text);
  }
  const r = await api.fetch(`/api/ads/${api.adId}/versions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ad_json: textOf(files.get('ad.json')), assets: hashes, licences }),
  });
  const v = await ok(r);
  return { id: v.id, created: r.status === 201 };
}

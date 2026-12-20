/** Whether the screen's service worker answers a GET: only the /screen page and the files it loads from this
 *  marketplace. Its calls (/screen/state, /screen/events, …) always go to the network. */
export function handles(url: URL, origin: string): boolean {
  return url.origin === origin && (url.pathname === '/screen' || url.pathname.startsWith('/static/design/'));
}

type PageCache = { match(req: Request): Promise<Response | undefined>; put(req: Request, r: Response): Promise<void> };

/** Network first: an OK answer is kept and returned. An error page (Promoreel down behind a working shop network)
 *  is never kept, and the saved page plays instead when there is one; no network at all, the saved page too. */
export async function answer(
  req: Request, get: (req: Request) => Promise<Response>, cache: PageCache, keep: (p: Promise<unknown>) => void,
): Promise<Response> {
  let r: Response;
  try { r = await get(req); } catch { return (await cache.match(req)) ?? Response.error(); }
  if (r.ok) { keep(cache.put(req, r.clone())); return r; }
  return (await cache.match(req)) ?? r;
}

/** Keeps the newest `max` entries. A put moves its entry last, so the files an older build loaded go first. */
export async function prune(c: { keys(): Promise<readonly Request[]>; delete(r: Request): Promise<boolean> }, max: number): Promise<void> {
  const k = await c.keys();
  for (const r of k.slice(0, Math.max(0, k.length - max))) await c.delete(r);
}

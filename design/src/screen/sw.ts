// The venue screen's service worker, served by Promoreel at /screen-sw.js for the scope /screen. It keeps the page
// itself, network first, so a screen restarted with no network still opens /screen; its list and files are kept
// by the page (screen.ts). Built as a classic worker: nothing is imported at run time.
import { answer, handles, prune } from './sw-route';

// The little of the worker scope this uses (the project's types are the DOM's, not the webworker lib's).
type Waits = Event & { waitUntil(p: Promise<unknown>): void };
type Fetch = Waits & { request: Request; respondWith(r: Promise<Response>): void };
declare const self: {
  location: Location; clients: { claim(): Promise<void> }; skipWaiting(): Promise<void>;
  addEventListener(type: 'install' | 'activate' | 'fetch', f: (e: Fetch) => void): void;
};
const CACHE = 'promoreel-screen-page';

self.addEventListener('install', () => { void self.skipWaiting(); });
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET' || !handles(new URL(req.url), self.location.origin)) return;
  const page = caches.open(CACHE);
  e.respondWith(answer(req, r => fetch(r), {
    match: async r => (await page).match(r),
    put: async (r, res) => { const c = await page; await c.put(r, res); await prune(c, 50); }, // a page loads ~20
  }, p => e.waitUntil(p)));
});

// The venue maps: 国土地理院's tiles, with the pins the page itself carries.
import L from 'leaflet';
import css from 'leaflet/dist/leaflet.css?inline'; // a CSS file of its own would clash with the editor's design.css
import { far, findNear, stationName, suggest, type Near, type Station } from './near';
import { addressOf, locate, metres, placeAt, spots, tidy, type Found } from './pins';

const TILES = 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png';
const GSI = '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noopener">国土地理院</a>';
// asked for by 国土地理院 on its zoomed-out tiles
const SHORE = 'Shoreline data is derived from: United States. National Imagery and Mapping Agency. "Vector Map Level 0 (VMAP0)." Bethesda, MD: Denver, CO: The Agency; USGS Information Services, 1997.';
const SHORE_ZOOM = 8;
const ja = document.documentElement.lang === 'ja';

export function pin(title: string, options: L.MarkerOptions = {}): L.MarkerOptions {
  // coloured in app.css; its tip is the spot
  const html = '<svg viewBox="0 0 28 36" aria-hidden="true"><path d="M14 35C10 27 2 21 2 13a12 12 0 0 1 24 0c0 8-8 14-12 22Z"/><circle cx="14" cy="13" r="4.5"/></svg>';
  const icon = L.divIcon({ className: 'pin', html, iconSize: [28, 36], iconAnchor: [14, 35], popupAnchor: [0, -34] });
  return { icon, title, alt: title, ...options };
}

export function baseMap(el: HTMLElement): L.Map {
  // the wheel scrolls the page, not the map; the buttons, a double click or two fingers zoom
  const map = L.map(el, { minZoom: 5, maxZoom: 18, zoomControl: false, scrollWheelZoom: false });
  L.control.zoom(ja ? { zoomInTitle: '拡大', zoomOutTitle: '縮小' } : {}).addTo(map);
  map.attributionControl.setPrefix('<a href="https://leafletjs.com" target="_blank" rel="noopener">Leaflet</a>');
  L.tileLayer(TILES, { minZoom: 5, maxZoom: 18, attribution: GSI }).addTo(map);
  let shore = false;
  map.on('zoomend', () => {
    if (shore === map.getZoom() <= SHORE_ZOOM) return;
    shore = !shore;
    if (shore) map.attributionControl.addAttribution(SHORE);
    else map.attributionControl.removeAttribution(SHORE);
  });
  return map;
}

let pins: L.LayerGroup | undefined;

/** The search's pins: one per spot in sight, opening its venues' cards. */
function drawPins(map: L.Map): void {
  const el = map.getContainer();
  pins?.remove();
  pins = L.layerGroup().addTo(map);
  for (const s of spots(document)) {
    const body = () => { // when opened: a search writes its distances on the cards
      const box = document.createElement('div');
      for (const card of s.cards) { // the cards' own nodes, never strings: names are the owners' words
        const link = card.querySelector('a')!.cloneNode(true) as HTMLElement;
        link.append(Object.assign(document.createElement('u'), { textContent: el.dataset.book }));
        box.append(link);
      }
      return box;
    };
    const names = s.cards.map(c => c.querySelector('b')!.textContent).join(ja ? '、' : ', ');
    L.marker([s.lat, s.lng], pin(names)).addTo(pins)
      .bindPopup(body, { className: 'card', minWidth: 290, maxWidth: 290, maxHeight: el.clientHeight - 80 });
  }
}

function searchMap(el: HTMLElement): L.Map {
  const map = baseMap(el);
  map.fitBounds(L.latLngBounds(spots(document).map(s => [s.lat, s.lng])), { padding: [40, 40], maxZoom: 15 });
  drawPins(map);
  if (from) mark(map, from);
  if (ja) map.on('popupopen', e => e.popup.getElement()?.querySelector('.leaflet-popup-close-button')?.setAttribute('aria-label', '閉じる'));
  return map;
}

let from: Near | null = null; // the place the results are ordered from
let here: L.Marker | undefined;

/** The place searched from, in sight with the three venues nearest it, or with all of them; `still`: the map stays where it is. */
function mark(map: L.Map, at: Near, still = false): void {
  here?.remove();
  const html = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle class="ring" cx="12" cy="12" r="9"/><circle class="dot" cx="12" cy="12" r="4"/></svg>';
  here = L.marker([at.lat, at.lng], { icon: L.divIcon({ className: 'here', html, iconSize: [24, 24] }), interactive: false, keyboard: false }).addTo(map);
  map.invalidateSize({ pan: !still }); // the distances may have brought a scrollbar
  if (still) return;
  const near = spots(document).sort((a, b) => metres(at, a) - metres(at, b)).slice(0, wide(last) ? undefined : 3);
  map.fitBounds(L.latLngBounds([at, ...near].map(s => [s.lat, s.lng])), { padding: [40, 40], maxZoom: 15 });
  map.attributionControl.addAttribution(DATA).addAttribution(STATIONS);
}

/** A venue's own map, on its booking page: its pin and nothing to open. */
function placeMap(el: HTMLElement): L.Map {
  const at: L.LatLngTuple = [Number(el.dataset.lat), Number(el.dataset.lng)];
  const map = baseMap(el).setView(at, 16);
  L.marker(at, pin(el.dataset.name!, { interactive: false, keyboard: false })).addTo(map);
  return map;
}

const DATA = '住所データ: <a href="https://github.com/geolonia/japanese-addresses-v2" target="_blank" rel="noopener">Geolonia</a> (<a href="https://creativecommons.org/licenses/by/4.0/deed.ja" target="_blank" rel="noopener">CC BY 4.0</a>)、アドレス・ベース・レジストリ（デジタル庁）をもとに作成';
const STATIONS = '駅データ: <a href="https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2025.html" target="_blank" rel="noopener">「国土数値情報（鉄道データ）」（国土交通省）</a>を加工して作成';
const JAPAN: L.LatLngBoundsLiteral = [[30, 129], [45.5, 146]];
// farther than this from where its address was found, a pin and its address disagree
const FAR_M = { lot: 500, town: 2000, city: 30_000 };
const DOUBLE_CLICK_MS = 500;
const lookups = new Map<HTMLFormElement, Promise<void>>(); // each form's lookup still running

const filesOf = (el: HTMLElement) => new URL(el.dataset.addresses!, location.origin).href; // the library needs a full one
const reader = (files: string) => async (address: string) => {
  const { config, normalize } = await import('@geolonia/normalize-japanese-addresses');
  config.japaneseAddressesApi = files;
  return normalize(address);
};

/** The venue form's map: the address places the pin, a drag or a tap puts it right. */
function pinMap(el: HTMLElement): L.Map {
  const form = el.closest('form')!;
  const field = (name: string) => form.querySelector<HTMLInputElement>(`input[name=${name}]`)!;
  const [lat, lng, city, street] = [field('lat'), field('lng'), field('city'), field('street')];
  const pref = form.querySelector<HTMLSelectElement>('[name=prefecture]')!;
  const status = el.nextElementSibling as HTMLElement;
  const map = baseMap(el);
  map.attributionControl.addAttribution(DATA);
  const marker = L.marker([0, 0], pin(el.getAttribute('aria-label')!, { draggable: true, autoPan: true }));

  const files = filesOf(el);
  const look = (address: string) => locate(address, reader(files));
  const say = (key: 'hint' | 'town' | 'missing' | 'far' | 'filled') => { status.textContent = el.dataset[key]!; };
  const put = (y: number, x: number) => {
    lat.value = y.toFixed(6);
    lng.value = x.toFixed(6);
    marker.setLatLng([y, x]).addTo(map);
  };
  const clear = () => {
    lat.value = lng.value = '';
    marker.remove();
  };
  const isFar = (found: Found) => map.distance(marker.getLatLng(), [found.lat, found.lng]) > FAR_M[found.kind];

  let turn = 0; // the last thing asked for wins
  const run = (work: (stale: () => boolean) => Promise<void>) => {
    const mine = ++turn;
    const running = work(() => mine !== turn).finally(() => {
      if (lookups.get(form) === running) lookups.delete(form);
    });
    lookups.set(form, running);
  };

  let own = false; // the pin was placed by hand where the address gave no exact spot: it outlives a fuller address
  let filled = ''; // the address a pin filled in, until someone changes it
  let chose = false; // so did its prefecture
  const typed = () => [city.value.trim(), street.value.trim()].filter(Boolean).join(' ');
  const free = () => !typed() || typed() === filled;

  const byHand = (at: L.LatLng) => {
    put(at.lat, at.lng);
    say('hint');
    run(async stale => {
      await new Promise(r => setTimeout(r, DOUBLE_CLICK_MS));
      if (stale()) return;
      if (free()) {
        own = true;
        const place = await placeAt(at.lat, at.lng, files);
        if (stale() || !free() || held.has(form)) return; // held: Save would go before anyone read it
        const there = [...pref.options].findIndex(o => o.text.trim() === place?.prefecture);
        const fits = there > 0 && (!pref.value || chose || pref.selectedIndex === there);
        if (fits || chose) {
          chose ||= !pref.value;
          pref.selectedIndex = fits ? there : 0;
        }
        city.value = fits ? place!.city : '';
        street.value = fits ? place!.town : '';
        filled = typed();
        if (fits) say('filled');
        return;
      }
      const address = addressOf(form);
      const found = address ? await look(address) : null;
      if (stale()) return;
      own = found?.kind !== 'lot';
      if (found && isFar(found)) say('far');
    });
  };

  const lookUp = () => run(async stale => {
    const address = addressOf(form);
    if (!own) clear(); // never an old pin with a new address
    const found = address ? await look(address) : null;
    if (stale()) return;
    if (own && !(found && isFar(found))) return say('hint');
    own = false;
    clear();
    if (found && found.kind !== 'city') {
      put(found.lat, found.lng);
      say(found.kind === 'town' ? 'town' : 'hint');
    } else say(address ? 'missing' : 'hint');
    if (found) map.setView([found.lat, found.lng], found.kind === 'city' ? 13 : 16);
    else if (address) map.fitBounds(JAPAN); // not where the last address was
  });

  if (lat.value && lng.value) {
    put(Number(lat.value), Number(lng.value));
    map.setView(marker.getLatLng(), 16);
  } else {
    map.fitBounds(JAPAN);
    if (addressOf(form)) lookUp();
  }
  marker.on('dragend', () => byHand(marker.getLatLng()));
  // a double click is a zoom, after two clicks: the pin goes back to where the first one found it
  // (told by time: on an iPad each tap counts as a first click)
  const now = () => ({ lat: lat.value, lng: lng.value, own, says: status.textContent });
  let [before, last] = [now(), -Infinity];
  map.on('click', e => {
    const at = performance.now();
    if (at - last > DOUBLE_CLICK_MS) before = now();
    last = at;
    byHand(e.latlng);
  });
  map.on('dblclick', () => {
    turn++; // nothing the clicks asked for
    last = -Infinity;
    own = before.own;
    if (before.lat) put(Number(before.lat), Number(before.lng));
    else clear();
    status.textContent = before.says;
  });
  // Enter finds the address; only the button saves. keyCode 229: Safari's Enter that ends a conversion
  form.addEventListener('keydown', e => {
    const box = e.target as HTMLElement;
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || !box.matches('input:not([type=file])')) return;
    e.preventDefault();
    box.blur(); // the browser says `change` if it did
    box.focus({ preventScroll: true });
  });
  form.addEventListener('change', e => {
    if (!(e.target as Element).matches('[name=prefecture], [name=city], [name=street]')) return;
    filled = '';
    chose = false;
    tidy(form);
    lookUp();
  });
  return map;
}

// Save pressed while a lookup runs: it waits for the pin, then goes. Heard before htmx hears it.
const held = new WeakSet<HTMLFormElement>();
document.addEventListener('submit', async e => {
  const form = e.target as HTMLFormElement;
  if (!lookups.has(form)) return;
  e.preventDefault();
  e.stopPropagation();
  if (held.has(form)) return; // pressed again: it goes once
  held.add(form);
  const button = (e as SubmitEvent).submitter;
  while (lookups.has(form)) await lookups.get(form); // the address may change meanwhile
  held.delete(form);
  form.requestSubmit(button);
}, true);

const drawn = new Map<Element, L.Map | null>(); // null: waiting for a size
// a map in a closed panel has no size to draw in: each starts when it first has one
const sized = new ResizeObserver(entries => {
  for (const { contentRect, target } of entries) {
    if (!contentRect.width) continue;
    sized.unobserve(target);
    drawn.set(target, (target.matches('.pin-map') ? pinMap : target.matches('.place-map') ? placeMap : searchMap)(target as HTMLElement));
  }
});

/** Draws the page's maps not drawn yet, and lets go of those htmx took off it. */
export function start(root: ParentNode): void {
  for (const [el, map] of drawn) {
    if (el.isConnected) continue;
    sized.unobserve(el);
    map?.remove();
    drawn.delete(el);
  }
  for (const el of root.querySelectorAll('.map')) {
    if (drawn.has(el)) continue;
    drawn.set(el, null);
    sized.observe(el);
  }
}

const KEPT = 'near'; // the place typed, for this tab only
const tab = <T>(work: () => T): T | null => { try { return work(); } catch { return null; } }; // storage may be off
const json = async (url: string): Promise<unknown> => {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
};
let stations: Promise<Station[]> | undefined;
const allStations = () => (stations ??= (json('/static/stations.json') as Promise<Station[]>).catch(() => { stations = undefined; return []; }));

let turn = 0; // the last search wins
let last = ''; // the text `from` was found for: new results ask nothing again

let boxed: HTMLInputElement | undefined; // a new one when Back brings a new page body

// farther than this from the place typed, a venue waits behind a button; a city is measured from its middle
const NEARBY_M = { station: 5000, lot: 5000, town: 5000, city: 10_000 };
const WIDE = 'near-wide'; // the place typed when that button was pressed: it lasts until another is
const wide = (text?: string) => !!text && tab(() => sessionStorage.getItem(WIDE)) === text;

/** Orders the results from the place typed: nearest first, in each of the server's groups.
 *  `again`: the same search's newer results, whatever is being typed meanwhile. */
async function near(again = false): Promise<void> {
  const [box, says] = [document.querySelector<HTMLInputElement>('#near'), document.querySelector<HTMLElement>('#near-says')];
  if (!box || !says) return;
  if (box !== boxed) nearBox(boxed = box);
  const mine = ++turn;
  const still = again && !!from; // else the place is still looked up, and the map hasn't gone there
  const say = (line: string) => { if (says.textContent !== line) says.textContent = line; }; // a screen reader reads it each time
  const text = again ? last : box.value.trim();
  if (!again) tab(() => sessionStorage.setItem(KEPT, text));
  const cards = [...document.querySelectorAll<HTMLElement>('.cards > li')].map(el => (
    { el, group: Number(el.dataset.group), at: el.dataset.lat ? { lat: Number(el.dataset.lat), lng: Number(el.dataset.lng) } : null }));
  const pinned = cards.flatMap(c => c.at ?? []);
  const drawnMap = () => [...drawn].find(([el]) => el.id === 'venue-map' && el.isConnected)?.[1]; // it may be drawn while the place is looked up
  const hide = (far: typeof cards) => {
    for (const c of cards) c.el.hidden = far.includes(c);
    document.querySelector('#farther')?.remove();
    const map = drawnMap();
    if (map) drawPins(map);
  };
  if (!from || last !== text) {
    from = null;
    last = text;
    if (!wide(text)) tab(() => sessionStorage.removeItem(WIDE));
    hide([]);
    say('');
    if (!text) return;
    const place = await findNear(text, reader(filesOf(says)), await allStations(), pinned);
    if (mine !== turn) return;
    from = place;
  }
  const line = !from ? says.dataset.missing! : !pinned.length ? ''
    : says.dataset[from.kind === 'station' ? 'near' : from.kind === 'lot' ? 'lot' : 'centre']!.replace('{place}', from.name);
  if (!from) return say(line);
  const place = from;
  const off = (c: typeof cards[number]) => (c.at ? metres(place, c.at) : Infinity);
  cards.sort((a, b) => a.group - b.group || (off(a) === off(b) ? 0 : off(a) - off(b)));
  for (const c of cards) {
    c.el.parentElement!.append(c.el);
    c.el.querySelector('.far')?.remove();
    if (c.at) c.el.querySelector('b')!.after(Object.assign(document.createElement('span'), { className: 'far', textContent: says.dataset.far!.replace('{d}', far(off(c))) }));
  }
  const limit = NEARBY_M[place.kind];
  const away = cards.filter(c => c.at && off(c) > limit);
  const none = away.length > 0 && away.length === pinned.length;
  const fill = (text: string) => text.replace('{d}', `${limit / 1000} km`).replace('{n}', `${away.length}`);
  say(none ? fill(says.dataset.none!) + (ja ? '' : ' ') + line : line);
  const waiting = wide(text) || none ? [] : away;
  hide(waiting);
  if (waiting.length) {
    const more = Object.assign(document.createElement('button'), { id: 'farther', type: 'button', className: 'link', textContent: fill(says.dataset.farther!) });
    more.addEventListener('click', () => {
      tab(() => sessionStorage.setItem(WIDE, text));
      hide([]);
      const map = drawnMap();
      if (map) mark(map, place);
      waiting[0]!.el.querySelector('a')!.focus();
    });
    document.querySelector('.cards')!.after(more);
  }
  const map = drawnMap();
  if (map) mark(map, place, still);
}

/** The box keeps its place while the tab is open, and suggests names as they are typed. */
function nearBox(box: HTMLInputElement): void {
  box.value ||= tab(() => sessionStorage.getItem(KEPT)) ?? '';
  let names: string[] = [];
  box.addEventListener('focus', async () => {
    const files = filesOf(document.querySelector('#near-says')!);
    type Cities = { data: { cities: { county?: string; city: string; ward?: string }[] }[] };
    const [all, { data }] = await Promise.all([allStations(), json(`${files}.json`).catch(() => ({ data: [] })) as Promise<Cities>]);
    names = [...new Set([...all.map(s => stationName(s[0])), ...data.flatMap(p => p.cities.map(c => (c.county ?? '') + c.city + (c.ward ?? '')))])];
  }, { once: true });
  box.addEventListener('input', () => {
    document.querySelector('#places')!.replaceChildren(...suggest(box.value, names).map(value => Object.assign(document.createElement('option'), { value })));
  });
}

document.head.append(Object.assign(document.createElement('style'), { textContent: `@layer leaflet { ${css} }` }));
const results = () => document.querySelector('#find');
let raw = ''; // the results as the server sent them, before `near` ordered them
let asks = 0; // the last answer wins

/** Fetches the open search's results again, and shows them if they changed: the map stays as it is. */
async function refresh(): Promise<void> {
  const [mine, url] = [++asks, location.href];
  const page = await fetch(url).then(r => (r.ok && !r.redirected ? r.text() : ''), () => '');
  const [now, sent] = [results(), new DOMParser().parseFromString(page, 'text/html').querySelector('#find')];
  // another search meanwhile brought its own
  if (mine !== asks || url !== location.href || !now || !sent || sent.outerHTML === raw) return;
  raw = sent.outerHTML;
  const next = document.adoptNode(sent);
  const held = now.contains(document.activeElement) ? document.activeElement as HTMLElement : null;
  const open = pins?.getLayers().map(p => p as L.Marker).find(p => p.isPopupOpen())?.getLatLng();
  const map = now.querySelector('#venue-map');
  if (map) next.querySelector('#venue-map')?.replaceWith(map);
  now.replaceChildren(...next.childNodes);
  await near(true);
  start(document);
  if (open) pins?.getLayers().map(p => p as L.Marker).find(p => p.getLatLng().equals(open))?.openPopup();
  if (held && document.activeElement === document.body) {
    // else the new one in its place: the button, a pin, or a link
    const same = held.isConnected ? held : [...now.querySelectorAll<HTMLElement>('#farther, .pin, a')]
      .find(el => el.id === held.id && el.title === held.title && el.getAttribute('href') === held.getAttribute('href'));
    same?.focus({ preventScroll: true });
  }
}

const RETRY_MS = 30_000;
let live: EventSource | undefined;
let away = document.hidden; // a change may have been missed

/** Hears of changes to what the open search lists, while its tab is in sight. */
function follow(): void {
  if (document.hidden || !document.querySelector('#near')) {
    live?.close();
    live = undefined;
    away = true;
    return;
  }
  if (live) return;
  const mine = live = new EventSource('/venues/events');
  mine.addEventListener('changed', () => void refresh());
  mine.addEventListener('open', () => {
    if (away) void refresh();
    away = false;
  });
  mine.addEventListener('error', () => {
    away = true;
    if (mine.readyState !== EventSource.CLOSED || live !== mine) return; // it reconnects by itself
    live = undefined; // refused, as while the server restarts
    setTimeout(follow, RETRY_MS);
  });
}

const show = () => {
  asks++; // a refresh still on its way is older
  raw = results()?.outerHTML ?? '';
  void near(); // first: it lets go of the last place before the new map is drawn round it
  start(document);
  follow();
};
show();
document.addEventListener('htmx:after:swap', show);
document.addEventListener('visibilitychange', follow);

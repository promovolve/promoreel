// The venue maps: 国土地理院's tiles, with the pins the page itself carries.
import L from 'leaflet';
import css from 'leaflet/dist/leaflet.css?inline'; // a CSS file of its own would clash with the editor's design.css
import { addressOf, latest, locate, spots } from './pins';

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

/** The search's map: a pin per spot, opening its venues' cards. */
function searchMap(el: HTMLElement): L.Map {
  const map = baseMap(el);
  const found = spots(document);
  map.fitBounds(L.latLngBounds(found.map(s => [s.lat, s.lng])), { padding: [40, 40], maxZoom: 15 });
  for (const s of found) {
    const body = document.createElement('div');
    for (const card of s.cards) { // the cards' own nodes, never strings: names are the owners' words
      const link = card.querySelector('a')!.cloneNode(true) as HTMLElement;
      link.append(Object.assign(document.createElement('u'), { textContent: el.dataset.book }));
      body.append(link);
    }
    const names = s.cards.map(c => c.querySelector('b')!.textContent).join(ja ? '、' : ', ');
    L.marker([s.lat, s.lng], pin(names)).addTo(map)
      .bindPopup(body, { className: 'card', minWidth: 180, maxWidth: 220, maxHeight: 240 });
  }
  if (ja) map.on('popupopen', e => e.popup.getElement()?.querySelector('.leaflet-popup-close-button')?.setAttribute('aria-label', '閉じる'));
  return map;
}

/** A venue's own map, on its booking page: its pin and nothing to open. */
function placeMap(el: HTMLElement): L.Map {
  const at: L.LatLngTuple = [Number(el.dataset.lat), Number(el.dataset.lng)];
  const map = baseMap(el).setView(at, 16);
  L.marker(at, pin(el.dataset.name!, { interactive: false, keyboard: false })).addTo(map);
  return map;
}

const DATA = '住所データ: <a href="https://github.com/geolonia/japanese-addresses-v2" target="_blank" rel="noopener">Geolonia</a> (<a href="https://creativecommons.org/licenses/by/4.0/deed.ja" target="_blank" rel="noopener">CC BY 4.0</a>)、アドレス・ベース・レジストリ（デジタル庁）をもとに作成';
const JAPAN: L.LatLngBoundsLiteral = [[30, 129], [45.5, 146]];
const lookups = new Map<HTMLFormElement, Promise<void>>(); // each form's lookup still running

/** The venue form's map: the address places the pin, a drag or a tap puts it right. */
function pinMap(el: HTMLElement): L.Map {
  const form = el.closest('form')!;
  const field = (name: string) => form.querySelector<HTMLInputElement>(`input[name=${name}]`)!;
  const [lat, lng] = [field('lat'), field('lng')];
  const status = el.nextElementSibling as HTMLElement;
  const map = baseMap(el);
  map.attributionControl.addAttribution(DATA);
  const marker = L.marker([0, 0], pin(el.getAttribute('aria-label')!, { draggable: true, autoPan: true }));

  const look = latest(async (address: string) => {
    if (!address) return null;
    return locate(address, async a => {
      const { config, normalize } = await import('@geolonia/normalize-japanese-addresses');
      config.japaneseAddressesApi = new URL(el.dataset.addresses!, location.origin).href; // it needs a full one
      return normalize(a);
    });
  });
  const put = (y: number, x: number) => {
    lat.value = y.toFixed(6);
    lng.value = x.toFixed(6);
    marker.setLatLng([y, x]).addTo(map);
    status.textContent = el.dataset.hint!;
  };
  const byHand = (at: L.LatLng) => {
    void look(''); // a lookup still running is too late
    put(at.lat, at.lng);
  };
  const byAddress = async () => {
    lat.value = lng.value = ''; // never an old pin with a new address
    marker.remove();
    const address = addressOf(form);
    const found = await look(address);
    if (found === undefined) return;
    if (found?.exact) put(found.lat, found.lng);
    else status.textContent = address ? el.dataset.missing! : el.dataset.hint!;
    if (found) map.setView([found.lat, found.lng], found.exact ? 16 : 13);
  };
  const lookUp = () => {
    const running = byAddress().finally(() => {
      if (lookups.get(form) === running) lookups.delete(form);
    });
    lookups.set(form, running);
  };

  if (lat.value && lng.value) {
    put(Number(lat.value), Number(lng.value));
    map.setView(marker.getLatLng(), 16);
  } else {
    map.fitBounds(JAPAN);
    if (addressOf(form)) lookUp();
  }
  marker.on('dragend', () => byHand(marker.getLatLng()));
  // a double click is a zoom, after two clicks: the pin goes back to where the first one found it
  let before = ['', ''];
  map.on('click', e => {
    if (e.originalEvent.detail < 2) before = [lat.value, lng.value];
    byHand(e.latlng);
  });
  map.on('dblclick', () => {
    if (before[0]) return put(Number(before[0]), Number(before[1]));
    lat.value = lng.value = '';
    marker.remove();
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
    if ((e.target as Element).matches('[name=prefecture], [name=city], [name=street]')) lookUp();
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

document.head.append(Object.assign(document.createElement('style'), { textContent: `@layer leaflet { ${css} }` }));
start(document);
document.addEventListener('htmx:after:swap', () => start(document));

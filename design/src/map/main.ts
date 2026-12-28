// The venue maps: 国土地理院's tiles, with the pins the page itself carries.
import L from 'leaflet';
import css from 'leaflet/dist/leaflet.css?inline'; // a CSS file of its own would clash with the editor's design.css
import { spots } from './pins';

const TILES = 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png';
const GSI = '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noopener">国土地理院</a>';
// asked for by 国土地理院 on its zoomed-out tiles
const SHORE = 'Shoreline data is derived from: United States. National Imagery and Mapping Agency. "Vector Map Level 0 (VMAP0)." Bethesda, MD: Denver, CO: The Agency; USGS Information Services, 1997.';
const SHORE_ZOOM = 8;
const ja = document.documentElement.lang === 'ja';

export function pin(title: string, options: L.MarkerOptions = {}): L.MarkerOptions {
  // drawn in app.css
  const icon = L.divIcon({ className: 'pin', iconSize: [20, 20], iconAnchor: [10, 24], popupAnchor: [0, -24] });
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

const drawn = new Map<Element, L.Map | null>(); // null: waiting to be seen
// a map in a closed panel has no size to draw in: each starts when it first shows
const seen = new IntersectionObserver(entries => {
  for (const { isIntersecting, target } of entries) {
    if (!isIntersecting) continue;
    seen.unobserve(target);
    drawn.set(target, searchMap(target as HTMLElement));
  }
});

/** Draws the page's maps not drawn yet, and lets go of those htmx took off it. */
export function start(root: ParentNode): void {
  for (const [el, map] of drawn) {
    if (el.isConnected) continue;
    seen.unobserve(el);
    map?.remove();
    drawn.delete(el);
  }
  for (const el of root.querySelectorAll('.map')) {
    if (drawn.has(el)) continue;
    drawn.set(el, null);
    seen.observe(el);
  }
}

document.head.append(Object.assign(document.createElement('style'), { textContent: `@layer leaflet { ${css} }` }));
start(document);
document.addEventListener('htmx:after:swap', () => start(document));

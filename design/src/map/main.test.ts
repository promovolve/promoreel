// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const answer = vi.hoisted(() => ({ give: (_: unknown) => {} }));
vi.mock('@geolonia/normalize-japanese-addresses', () => ({
  config: {}, normalize: () => new Promise(r => (answer.give = r)),
}));
const AT = { point: { lat: 35.8, lng: 139.9, level: 8 } };
const place = vi.hoisted(() => ({ at: null as unknown }));
vi.mock('./pins', async real => ({ ...await real<object>(), placeAt: async () => place.at }));

let form: HTMLFormElement, map: HTMLElement, sent: number;
const field = (n: string) => form.querySelector<HTMLInputElement>(`[name=${n}]`)!;
const pinAt = () => [field('lat').value, field('lng').value];
const type = (street: string) => {
  field('street').value = street;
  field('street').dispatchEvent(new Event('change', { bubbles: true }));
};
const settle = (ms = 20) => new Promise(r => setTimeout(r, ms));
const AFTER_CLICK = 600;
const says = () => form.querySelector('[role=status]')!.textContent;
const mouse = (kind: string, x: number, detail: number) =>
  map.dispatchEvent(new MouseEvent(kind, { bubbles: true, clientX: x, clientY: 10, detail }));

beforeEach(async () => {
  vi.resetModules();
  vi.stubGlobal('ResizeObserver', class {
    constructor(private seen: (e: unknown[]) => void) {}
    observe(target: Element) { this.seen([{ target, contentRect: { width: 300 } }]); }
    unobserve() {}
  });
  document.body.innerHTML = `<form><select name="prefecture"><option value=""></option><option value="12" selected>千葉県</option></select>
    <input name="city" value="流山市"><input name="street" value="1">
    <input type="hidden" name="lat" value="35.5"><input type="hidden" name="lng" value="139.5">
    <div class="map pin-map" aria-label="地図" data-addresses="/a" data-hint="hint" data-missing="missing" data-town="town" data-far="far" data-filled="filled"></div>
    <p role="status"></p><input type="checkbox" name="remove_photo"><button>Save</button></form>`;
  form = document.querySelector('form')!;
  map = form.querySelector('.map')!;
  sent = 0;
  form.addEventListener('submit', e => { e.preventDefault(); sent++; });
  await import('./main');
});
afterEach(() => vi.unstubAllGlobals());

test('a new address drops the old pin at once, then has its own', async () => {
  type('2');
  expect(pinAt()).toEqual(['', '']);
  await settle();
  answer.give(AT);
  await settle();
  expect(pinAt()).toEqual(['35.800000', '139.900000']);
});

test('Save during a lookup waits for the pin and goes once, however often it is pressed', async () => {
  type('2');
  form.requestSubmit();
  form.requestSubmit();
  await settle();
  expect(sent).toBe(0);
  answer.give(AT);
  await settle();
  expect([sent, ...pinAt()]).toEqual([1, '35.800000', '139.900000']);
});

test('a click moves the pin; a double click only zooms', () => {
  const before = pinAt();
  mouse('click', 50, 1); mouse('click', 50, 2); mouse('dblclick', 50, 2);
  expect(pinAt()).toEqual(before);
  mouse('click', 90, 1);
  expect(pinAt()).not.toEqual(before);
});

test('Enter finds the address and leaves the form open; one that ends a conversion does nothing', () => {
  const enter = (init: KeyboardEventInit = {}, box = 'street') => {
    const e = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...init });
    if (init.keyCode) Object.defineProperty(e, 'keyCode', { value: init.keyCode });
    field(box).dispatchEvent(e);
    return e.defaultPrevented;
  };
  const left = vi.fn();
  field('street').addEventListener('blur', left); // leaving the field is what looks a changed address up
  field('street').focus();
  expect(enter({ isComposing: true })).toBe(false);
  expect(enter({ keyCode: 229 })).toBe(false); // Safari's
  expect(left).not.toHaveBeenCalled();
  expect(enter()).toBe(true);
  expect(left).toHaveBeenCalledOnce();
  expect(document.activeElement).toBe(field('street'));
  expect(enter({}, 'remove_photo')).toBe(true); // it would save too
});

test("a town's middle says so; an exact place doesn't", async () => {
  type('2'); await settle();
  answer.give({ point: { lat: 35.8, lng: 139.9, level: 3 } }); await settle();
  expect([says(), ...pinAt()]).toEqual(['town', '35.800000', '139.900000']);
  type('3'); await settle();
  answer.give(AT); await settle();
  expect(says()).toBe('hint');
});

test('a pin far from its address says so, near it does not', async () => {
  mouse('click', 90, 1);
  const near = { point: { lat: Number(pinAt()[0]), lng: Number(pinAt()[1]), level: 8 } };
  await settle(AFTER_CLICK);
  answer.give({ point: { lat: 35.66, lng: 139.7, level: 8 } }); await settle();
  expect(says()).toBe('far');
  mouse('click', 90, 1); await settle(AFTER_CLICK);
  answer.give(near); await settle();
  expect(says()).toBe('hint');
});

const blank = () => { for (const n of ['prefecture', 'city', 'street']) field(n).value = ''; };
const text = () => ['prefecture', 'city', 'street'].map(n => field(n).value);
const HERE = { prefecture: '千葉県', city: '流山市', town: '加一丁目' };

test('a pin fills an empty address, follows the next pin, and stays when the number is added', async () => {
  blank(); place.at = HERE;
  mouse('click', 90, 1); await settle(AFTER_CLICK);
  expect([says(), ...text()]).toEqual(['filled', '12', '流山市', '加一丁目']);
  place.at = { ...HERE, town: '加二丁目' };
  mouse('click', 95, 1); await settle(AFTER_CLICK);
  expect(text()).toEqual(['12', '流山市', '加二丁目']);
  const mine = pinAt();
  type('加二丁目5'); await settle();
  answer.give({ point: { lat: Number(mine[0]) + .001, lng: Number(mine[1]), level: 8 } }); await settle();
  expect(pinAt()).toEqual(mine);
  type('別の町9'); await settle();
  answer.give(AT); await settle(); // far from the pin: the address was meant
  expect(pinAt()).toEqual(['35.800000', '139.900000']);
});

test('a pin never fills over what was typed, or a prefecture that differs', async () => {
  place.at = HERE;
  blank(); field('street').value = '駅前';
  mouse('click', 90, 1); await settle(AFTER_CLICK);
  expect(text()).toEqual(['', '', '駅前']);
  field('prefecture').innerHTML += '<option value="13">東京都</option>';
  blank(); field('prefecture').value = '13';
  mouse('click', 95, 1); await settle(AFTER_CLICK);
  expect(text()).toEqual(['13', '', '']);
});

test('a double click fills nothing', async () => {
  blank(); place.at = HERE;
  mouse('click', 50, 1); mouse('click', 50, 2); mouse('dblclick', 50, 2); await settle(AFTER_CLICK);
  expect(text()).toEqual(['', '', '']);
});

test('a pin placed by hand for an address not found stays when that address is touched up', async () => {
  type('2'); await settle(); answer.give({}); await settle();
  expect([says(), ...pinAt()]).toEqual(['missing', '', '']);
  mouse('click', 90, 1); await settle(AFTER_CLICK); answer.give({}); await settle();
  const mine = pinAt();
  type('2 ビル3F'); await settle(); answer.give({}); await settle();
  expect(pinAt()).toEqual(mine);
});

test("a pin moved off the town's middle stays when the building is added", async () => {
  type('2'); await settle();
  const town = { point: { lat: 35.8, lng: 139.9, level: 3 } };
  answer.give(town); await settle();
  mouse('click', 90, 1); await settle(AFTER_CLICK); answer.give(town); await settle();
  const mine = pinAt();
  expect(mine).not.toEqual(['35.800000', '139.900000']);
  type('2 ビル3F'); await settle(); answer.give(town); await settle();
  expect(pinAt()).toEqual(mine);
});

test('Save right after a pin waits, and never saves a filled address nobody saw', async () => {
  blank(); place.at = HERE;
  mouse('click', 90, 1);
  form.requestSubmit();
  expect(sent).toBe(0);
  await settle(AFTER_CLICK);
  expect([sent, ...text()]).toEqual([1, '', '', '']);
});

test('a slow double click, or a double tap (each tap counts as a first), changes nothing', async () => {
  type('2'); await settle(); answer.give({}); await settle();
  mouse('click', 50, 1); await settle(350); mouse('click', 60, 1); mouse('dblclick', 60, 1);
  await settle(AFTER_CLICK);
  expect([says(), ...pinAt()]).toEqual(['missing', '', '']);
});

test('after a pin with no town near, the next one may fill another prefecture', async () => {
  field('prefecture').innerHTML += '<option value="13">東京都</option>';
  blank(); place.at = HERE;
  mouse('click', 90, 1); await settle(AFTER_CLICK);
  place.at = null;
  mouse('click', 95, 1); await settle(AFTER_CLICK);
  expect(text()).toEqual(['', '', '']);
  place.at = { prefecture: '東京都', city: '渋谷区', town: '神南一丁目' };
  mouse('click', 99, 1); await settle(AFTER_CLICK);
  expect(text()).toEqual(['13', '渋谷区', '神南一丁目']);
});

test('a repeated city goes from the box itself', () => {
  type('千葉県流山市加1-1');
  expect(field('street').value).toBe('加1-1');
});

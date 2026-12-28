// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const answer = vi.hoisted(() => ({ give: (_: unknown) => {} }));
vi.mock('@geolonia/normalize-japanese-addresses', () => ({
  config: {}, normalize: () => new Promise(r => (answer.give = r)),
}));
const AT = { point: { lat: 35.8, lng: 139.9, level: 8 } };

let form: HTMLFormElement, map: HTMLElement, sent: number;
const field = (n: string) => form.querySelector<HTMLInputElement>(`[name=${n}]`)!;
const pinAt = () => [field('lat').value, field('lng').value];
const type = (street: string) => {
  field('street').value = street;
  field('street').dispatchEvent(new Event('change', { bubbles: true }));
};
const settle = () => new Promise(r => setTimeout(r, 20));
const mouse = (kind: string, x: number, detail: number) =>
  map.dispatchEvent(new MouseEvent(kind, { bubbles: true, clientX: x, clientY: 10, detail }));

beforeEach(async () => {
  vi.resetModules();
  vi.stubGlobal('ResizeObserver', class {
    constructor(private seen: (e: unknown[]) => void) {}
    observe(target: Element) { this.seen([{ target, contentRect: { width: 300 } }]); }
    unobserve() {}
  });
  document.body.innerHTML = `<form><select name="prefecture"><option value="12" selected>千葉県</option></select>
    <input name="city" value="流山市"><input name="street" value="1">
    <input type="hidden" name="lat" value="35.5"><input type="hidden" name="lng" value="139.5">
    <div class="map pin-map" aria-label="地図" data-addresses="/a" data-hint="hint" data-missing="missing"></div>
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

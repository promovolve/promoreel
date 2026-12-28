// @vitest-environment happy-dom
import { expect, test } from 'vitest';
import { spots } from './pins';

test('venues at the same spot share a pin', () => {
  document.body.innerHTML = `<ul>
    <li data-lat="35.1" data-lng="139.1"></li><li data-lat="35.1" data-lng="139.1"></li>
    <li data-lat="35.2" data-lng="139.2"></li><li></li></ul>`;
  expect(spots(document).map(s => [s.lat, s.lng, s.cards.length])).toEqual([[35.1, 139.1, 2], [35.2, 139.2, 1]]);
});

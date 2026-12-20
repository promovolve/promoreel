import { expect, test } from 'vitest';
import { parts, svg } from './icons';

test('codes map to their parts', () => {
  expect(parts('100')).toEqual(['sun']);
  expect(parts('101')).toEqual(['sun', 'cloud']);
  expect(parts('200')).toEqual(['cloud']);
  expect(parts('202')).toEqual(['cloud', 'rain']);
  expect(parts('300')).toEqual(['rain']);
  expect(parts('400')).toEqual(['snow']);
});

test('an icon draws one or two parts', () => {
  expect(svg('100')).not.toContain('scale');
  expect(svg('101').match(/scale/g)).toHaveLength(2);
});

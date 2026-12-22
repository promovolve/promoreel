import { expect, test } from 'vitest';
import { startSlides, type SlideLayout } from '../../../cuelay/src/editor/slides';
import { curatedByStack } from '../../../cuelay/src/fonts/catalogue';
import { emptyProject, parseProject, serializeProject, SLIDE_FRAMES } from '../../../cuelay/src/project/project';
import { isExample, slideTemplates } from './templates';

const every = slideTemplates(true).flatMap((t): [string, SlideLayout, { width: number; height: number }][] => [
  [`${t.id} landscape`, t.landscape, SLIDE_FRAMES[0]], [`${t.id} portrait`, t.portrait, SLIDE_FRAMES[1]],
]);

test('names follow the page; the words do not', () => {
  expect(slideTemplates(true).map(t => t.name)).toEqual(['建物のお知らせ', 'ご近所のお店']);
  expect(slideTemplates(false).map(t => t.name)).toEqual(['Building notice', 'Nearby shop']);
  expect(slideTemplates(false)[0].landscape).toEqual(slideTemplates(true)[0].landscape);
});

test.each(every)('%s opens in the editor, in a font that ships, inside its frame', (_, layout, frame) => {
  const p = parseProject(serializeProject(startSlides(emptyProject(), frame, layout)));
  expect(p.creative.duration).toBe(16);
  for (const l of p.creative.layers) {
    expect(l.box.x >= 0 && l.box.y >= 0 && l.box.x + l.box.width <= frame.width && l.box.y + l.box.height <= frame.height, l.name).toBe(true);
    if (l.content.kind === 'text') expect(curatedByStack(l.content.style.family)?.id).toBe('noto-sans-jp');
    if (l.content.kind === 'qr') expect(l.click).toBeUndefined();
  }
});

/** Noto Sans JP bold, rounded up: a full-width character is 1 em, any other 0.62 (% and O 0.95). */
const wide = (s: string) => [...s].reduce((n, c) => n + (/[%O]/.test(c) ? 0.95 : c.charCodeAt(0) < 256 ? 0.62 : 1), 0);
test.each(every)('%s cuts off no words, nor the longer ones people type', (_, layout) => {
  const longer: Record<string, string> = { 排水管清掃: 'エレベーター点検', '9:00〜12:00': '10:00〜17:00', '1月': '12月', '3分': '10分', '1月31日まで': '12月31日まで' };
  for (const l of layout.layers) if (l.content.kind === 'text') {
    const { text, style } = l.content, lines = (longer[text] ?? text).split('\n');
    expect(Math.max(...lines.map(wide)) * style.size, l.name).toBeLessThanOrEqual(l.box.width);
    expect(lines.length * style.size * style.lineHeight, l.name).toBeLessThanOrEqual(l.box.height + 1e-6);
  }
});

test('the words to replace are known by layer and words', () => {
  for (const layout of [slideTemplates(true)[0].landscape, slideTemplates(true)[0].portrait]) {
    const subject = layout.layers.find(l => l.name === '件名')!, kind = layout.layers.find(l => l.name === '種類')!;
    expect(isExample(subject.id, '排水管清掃')).toBe(true);
    expect(isExample(subject.id, '消防設備点検')).toBe(false);
    expect(isExample(kind.id, 'お知らせ')).toBe(false); // right for any notice
  }
  expect(isExample('text-1', '20%OFF')).toBe(false); // an ordinary ad
});

import { expect, test } from 'vitest';
import { startSlides, type SlideLayout } from '../../../cuelay/src/editor/slides';
import { curatedByStack } from '../../../cuelay/src/fonts/catalogue';
import { emptyProject, parseProject, serializeProject, SLIDE_FRAMES } from '../../../cuelay/src/project/project';
import { isExample, slideTemplates } from './templates';

const every = slideTemplates(true).flatMap((t): [string, SlideLayout, { width: number; height: number }][] => [
  [`${t.id} landscape`, t.landscape, SLIDE_FRAMES[0]], [`${t.id} portrait`, t.portrait, SLIDE_FRAMES[1]],
]);

test('names and groups follow the page; the words do not', () => {
  const of = (ja: boolean) => slideTemplates(ja).map(t => [t.id, t.name, t.group]);
  expect(of(true)).toEqual([
    ['notice', '建物のお知らせ', '建物'], ['garbage', 'ゴミの日', '建物'], ['drill', '防災訓練', '建物'], ['works', '工事のお知らせ', '建物'],
    ['specials', '今週のおすすめ', '飲食店'], ['lunch', 'ランチ', '飲食店'],
    ['shop', 'ご近所のお店', 'お店'], ['sale', 'セール', 'お店'], ['opening', '新規オープン', 'お店'], ['salon', '美容室', 'お店'],
    ['hiring', 'スタッフ募集', '募集・催し'], ['festival', 'イベント', '募集・催し'],
  ]);
  expect(of(false)).toEqual([
    ['notice', 'Building notice', 'Buildings'], ['garbage', 'Rubbish days', 'Buildings'], ['drill', 'Emergency drill', 'Buildings'], ['works', 'Building works', 'Buildings'],
    ['specials', "This week's specials", 'Restaurants'], ['lunch', 'Lunch', 'Restaurants'],
    ['shop', 'Nearby shop', 'Shops'], ['sale', 'Sale', 'Shops'], ['opening', 'Grand opening', 'Shops'], ['salon', 'Hair salon', 'Shops'],
    ['hiring', 'Staff wanted', 'Jobs and events'], ['festival', 'Event', 'Jobs and events'],
  ]);
  expect(slideTemplates(false)[0].landscape).toEqual(slideTemplates(true)[0].landscape);
});

test('a layer id says which template and words it is: none is shared, and those already in ads stay', () => {
  const ids = every.flatMap(([, l]) => l.layers.map(x => x.id));
  expect(new Set(ids).size).toBe(ids.length);
  const id = (t: string, name: string) => slideTemplates(true).find(x => x.id === t)!.landscape.layers.find(l => l.name === name)!.id;
  expect([id('notice', '件名'), id('shop', '割引')]).toEqual(['notice-6', 'shop-9']);
});

test.each(every)('%s opens in the editor, in a font that ships, inside its frame (a slanted band runs past it)', (_, layout, frame) => {
  const p = parseProject(serializeProject(startSlides(emptyProject(), frame, layout)));
  expect(p.creative.duration).toBe(16);
  for (const l of p.creative.layers) {
    if (!l.rotate) expect(l.box.x >= 0 && l.box.y >= 0 && l.box.x + l.box.width <= frame.width && l.box.y + l.box.height <= frame.height, l.name).toBe(true);
    if (l.content.kind === 'text') expect(curatedByStack(l.content.style.family)?.id).toBe('noto-sans-jp');
    if (l.content.kind === 'qr') expect(l.click).toBeUndefined();
  }
});

/** Noto Sans JP bold, rounded up: a full-width character is 1 em, any other 0.62 (% and O 0.95). */
const wide = (s: string) => [...s].reduce((n, c) => n + (/[%O]/.test(c) ? 0.95 : c.charCodeAt(0) < 256 ? 0.62 : 1), 0);
test.each(every)('%s cuts off no words, nor the longer ones people type', (name, layout) => {
  const longer: Record<string, string> = { 排水管清掃: 'エレベーター点検', '9:00〜12:00': '10:00〜17:00', '1月': '12月', '3分': '10分', '1月31日まで': '12月31日まで',
    '○○\nクリーニング': '○○\nクリーニング本店', 鶏の唐揚げ: '若鶏の南蛮漬け', '680円': '1,280円', '3月7日（日）': '12月27日（日）', '1,250円': '1,350円', '2月13日（土）': '12月25日（土）', '8月7日（土）': '10月30日（土）', '2月1日': '12月21日', '3月15日': '12月25日', '1月8日から': '12月28日から',
    '950円': '1,280円', '2月13日（土） 9:00': '12月25日（土） 10:00', '8月7日（土） 16:00から': '10月30日（土） 16:00から',
    // one line has room for these only on a wide screen
    ...(name.endsWith('landscape') && { 外壁塗装工事: '給排水管更新工事', ハンバーグ定食: '煮込みハンバーグ定食' }) };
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

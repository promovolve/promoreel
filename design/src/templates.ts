// What a slide show can start from (Cuelay's start card offers them): finished ads with example words, each laid
// out apart for a wide and a tall screen. Only Noto Sans JP: the one Japanese font the editor ships inside an ad.
import type { Layer } from '../../../cuelay/src/creative/creative';
import { NEW_SLIDE_COLOR as WHITE, type SlideLayout, type SlideTemplate } from '../../../cuelay/src/editor/slides';

const FONT = '"Noto Sans JP", "Hiragino Sans", sans-serif';
const INK = '#16201b', GREEN = '#17523c', PAPER = '#f3f5f1', YELLOW = '#ffd02e', RULE = 'rgba(255,255,255,.4)';
const SECONDS = 8;

type Rect = [x: number, y: number, width: number, height: number];
/** `example`: words that are only a sample, so the ad is checked for them before it is made a version. */
type Words = { color?: string; weight?: number; center?: true; line?: number; enter?: 'rise' | 'pop'; example?: true };

const examples = new Map<string, string>();
/** Whether this layer still has a template's example words. */
export const isExample = (id: string, text: string): boolean => examples.get(id) === text;

/** A template's layers, on slide 0 or 1; ids are its own, so one is known again in the ad made from it. */
function kit(template: string) {
  let n = 0;
  const layer = (name: string, [x, y, width, height]: Rect, slide: number, content: Layer['content'], style: Layer['style'] = {}, enter: Layer['enter'] = 'none'): Layer => ({
    id: `${template}-${++n}`, name, box: { x, y, width, height, h: 'start', v: 'start' },
    timing: { in: slide * SECONDS, out: (slide + 1) * SECONDS }, enter, exit: 'none', transition: 0.5, from: { x: 0, y: 40 }, style, content,
  });
  return {
    box: (name: string, at: Rect, slide: number, fill: string) => layer(name, at, slide, { kind: 'box' }, { fill }),
    qr: (at: Rect, slide: number) => layer('QRコード', at, slide, { kind: 'qr', color: INK, background: WHITE }), // no link: the editor asks for it
    text(name: string, at: Rect, slide: number, text: string, size: number, o: Words = {}): Layer {
      const l = layer(name, at, slide, { kind: 'text', text, style: { family: FONT, size, weight: o.weight ?? 700, color: o.color ?? INK, align: o.center ? 'center' : 'left', lineHeight: o.line ?? 1.2 } }, {}, o.enter);
      if (o.example) examples.set(l.id, text);
      return l;
    },
  };
}
const layout = (colors: string[], layers: Layer[]): SlideLayout => ({ slides: colors.map(color => ({ color, seconds: SECONDS })), layers });

/** A building's notice: the date large, as on a day calendar, then what residents are asked to do. */
function notice(): Pick<SlideTemplate, 'landscape' | 'portrait'> {
  const { box, text } = kit('notice');
  return {
    landscape: layout([PAPER, GREEN], [
      box('日付の面', [0, 0, 760, 1080], 0, GREEN),
      text('月', [0, 130, 760, 150], 0, '1月', 120, { color: WHITE, center: true, example: true }),
      text('日', [0, 270, 760, 480], 0, '20', 440, { color: WHITE, center: true, line: 1.05, enter: 'rise', example: true }),
      text('曜日', [0, 790, 760, 130], 0, '水曜日', 96, { color: WHITE, center: true, example: true }),
      text('種類', [860, 130, 980, 80], 0, 'お知らせ', 56, { color: GREEN }),
      text('件名', [860, 240, 1020, 170], 0, '排水管清掃', 124, { enter: 'rise', example: true }),
      text('時間', [860, 440, 1000, 150], 0, '9:00〜12:00', 112, { color: GREEN, example: true }),
      text('対象', [860, 630, 1000, 100], 0, '対象：全戸', 72, { example: true }),
      text('発信元', [860, 890, 1000, 70], 0, '○○マンション管理組合', 48, { weight: 400, example: true }),
      text('見出し', [140, 110, 1640, 150], 1, '当日のお願い', 112, { color: WHITE }),
      ...['在宅をお願いします', '流し台の下を空けてください', '作業中は水を流さないでください'].flatMap((words, i) => [
        box(`線${i + 1}`, [140, 320 + i * 170, 1640, 3], 1, RULE),
        text(`お願い${i + 1}`, [140, 352 + i * 170, 1640, 120], 1, words, 84, { color: WHITE, enter: 'rise', example: true }),
      ]),
      text('問い合わせ', [140, 890, 1640, 80], 1, 'お問い合わせ：管理室 00-0000-0000', 54, { color: WHITE, weight: 400, example: true }),
    ]),
    portrait: layout([PAPER, GREEN], [
      box('日付の面', [0, 0, 1080, 900], 0, GREEN),
      text('月', [0, 90, 1080, 150], 0, '1月', 120, { color: WHITE, center: true, example: true }),
      text('日', [0, 215, 1080, 520], 0, '20', 480, { color: WHITE, center: true, line: 1.05, enter: 'rise', example: true }),
      text('曜日', [0, 740, 1080, 130], 0, '水曜日', 96, { color: WHITE, center: true, example: true }),
      text('種類', [90, 990, 900, 80], 0, 'お知らせ', 56, { color: GREEN }),
      text('件名', [90, 1085, 980, 165], 0, '排水管清掃', 120, { enter: 'rise', example: true }),
      text('時間', [90, 1275, 960, 150], 0, '9:00〜12:00', 112, { color: GREEN, example: true }),
      text('対象', [90, 1465, 960, 100], 0, '対象：全戸', 72, { example: true }),
      text('発信元', [90, 1750, 960, 70], 0, '○○マンション管理組合', 48, { weight: 400, example: true }),
      text('見出し', [90, 180, 900, 170], 1, '当日のお願い', 124, { color: WHITE }),
      ...['在宅を\nお願いします', '流し台の下を\n空けてください', '作業中は水を\n流さないでください'].flatMap((words, i) => [
        box(`線${i + 1}`, [90, 450 + i * 380, 900, 3], 1, RULE),
        text(`お願い${i + 1}`, [90, 515 + i * 380, 960, 270], 1, words, 92, { color: WHITE, line: 1.35, enter: 'rise', example: true }),
      ]),
      text('問い合わせ', [90, 1660, 900, 170], 1, 'お問い合わせ：管理室\n00-0000-0000', 54, { color: WHITE, weight: 400, line: 1.4, example: true }),
    ]),
  };
}

/** A nearby shop: how close it is, then an offer for residents and its QR code. */
function shop(): Pick<SlideTemplate, 'landscape' | 'portrait'> {
  const { box, qr, text } = kit('shop');
  return {
    landscape: layout([YELLOW, WHITE], [
      text('道のり', [120, 130, 900, 130], 0, 'ここから徒歩', 104),
      text('分', [110, 370, 950, 480], 0, '3分', 400, { line: 1.1, enter: 'rise', example: true }),
      box('店の面', [1060, 0, 860, 1080], 0, INK),
      text('店名', [1140, 250, 740, 280], 0, '○○\nクリーニング', 108, { color: WHITE, line: 1.25, enter: 'rise', example: true }),
      text('ひとこと', [1140, 580, 740, 180], 0, '朝出して、\n夕方お受け取り', 60, { color: YELLOW, line: 1.4, example: true }),
      text('営業時間', [1140, 850, 740, 80], 0, '8:00〜20:00　日曜定休', 46, { color: WHITE, weight: 400, example: true }),
      text('対象者', [120, 130, 1000, 110], 1, '入居者さま限定', 84, { example: true }),
      text('初回', [120, 290, 1000, 130], 1, '初回', 104),
      text('割引', [110, 430, 1130, 270], 1, '20%OFF', 225, { line: 1.1, enter: 'pop', example: true }),
      text('期限', [120, 790, 1000, 110], 1, '1月31日まで', 80, { example: true }),
      text('店名', [120, 920, 1000, 70], 1, '○○クリーニング', 46, { weight: 400, example: true }),
      box('QRの面', [1260, 0, 660, 1080], 1, YELLOW),
      qr([1350, 230, 480, 480], 1),
      text('QRの案内', [1260, 760, 660, 150], 1, 'スマホで読み取って\nクーポンを受け取る', 50, { center: true, line: 1.4 }),
    ]),
    portrait: layout([YELLOW, WHITE], [
      text('道のり', [90, 150, 900, 140], 0, 'ここから徒歩', 112),
      text('分', [80, 380, 1000, 520], 0, '3分', 430, { line: 1.1, enter: 'rise', example: true }),
      box('店の面', [0, 1040, 1080, 880], 0, INK),
      text('店名', [90, 1150, 960, 310], 0, '○○\nクリーニング', 124, { color: WHITE, line: 1.25, enter: 'rise', example: true }),
      text('ひとこと', [90, 1510, 960, 100], 0, '朝出して、夕方お受け取り', 64, { color: YELLOW, example: true }),
      text('営業時間', [90, 1730, 960, 80], 0, '8:00〜20:00　日曜定休', 50, { color: WHITE, weight: 400, example: true }),
      text('対象者', [90, 150, 900, 120], 1, '入居者さま限定', 92, { example: true }),
      text('初回', [90, 330, 900, 140], 1, '初回', 112),
      text('割引', [82, 470, 998, 250], 1, '20%OFF', 200, { line: 1.1, enter: 'pop', example: true }),
      text('期限', [90, 780, 900, 110], 1, '1月31日まで', 84, { example: true }),
      box('QRの面', [0, 960, 1080, 960], 1, YELLOW),
      qr([280, 1040, 520, 520], 1),
      text('QRの案内', [0, 1600, 1080, 160], 1, 'スマホで読み取って\nクーポンを受け取る', 54, { center: true, line: 1.4 }),
      text('店名', [0, 1800, 1080, 70], 1, '○○クリーニング', 46, { center: true, weight: 400, example: true }),
    ]),
  };
}

const NOTICE = notice(), SHOP = shop();

/** The names in the page's language; the example words are Japanese in both. */
export const slideTemplates = (ja: boolean): SlideTemplate[] => [
  { id: 'notice', name: ja ? '建物のお知らせ' : 'Building notice', ...NOTICE },
  { id: 'shop', name: ja ? 'ご近所のお店' : 'Nearby shop', ...SHOP },
];

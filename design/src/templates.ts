// What a slide show can start from (Cuelay's start card offers them): finished ads with example words, each laid
// out apart for a wide and a tall screen. Only Noto Sans JP: the one Japanese font the editor ships inside an ad.
import type { Layer } from '../../../cuelay/src/creative/creative';
import { NEW_SLIDE_COLOR as WHITE, type SlideLayout, type SlideTemplate } from '../../../cuelay/src/editor/slides';

const FONT = '"Noto Sans JP", "Hiragino Sans", sans-serif';
const INK = '#16201b', GREEN = '#17523c', PAPER = '#f3f5f1', YELLOW = '#ffd02e', RULE = 'rgba(255,255,255,.4)';
const SECONDS = 8;

type Rect = [x: number, y: number, width: number, height: number];
/** `example`: words that are only a sample, so the ad is checked for them before it is made a version. */
type Words = { color?: string; weight?: number; center?: true; right?: true; line?: number; enter?: 'rise' | 'pop'; example?: true };

type Shape = { radius?: number | 'pill'; rotate?: number; border?: [width: number, color: string]; enter?: 'rise' | 'pop' };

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
    box: (name: string, at: Rect, slide: number, fill: string, o: Shape = {}): Layer => ({
      ...layer(name, at, slide, { kind: 'box' }, { fill, ...(o.radius !== undefined && { radius: o.radius }), ...(o.border && { borderWidth: o.border[0], borderColor: o.border[1] }) }, o.enter),
      ...(o.rotate && { rotate: o.rotate }),
    }),
    qr: (at: Rect, slide: number) => layer('QRコード', at, slide, { kind: 'qr', color: INK, background: WHITE }), // no link: the editor asks for it
    text(name: string, at: Rect, slide: number, text: string, size: number, o: Words = {}): Layer {
      const l = layer(name, at, slide, { kind: 'text', text, style: { family: FONT, size, weight: o.weight ?? 700, color: o.color ?? INK, align: o.center ? 'center' : o.right ? 'right' : 'left', lineHeight: o.line ?? 1.2 } }, {}, o.enter);
      if (o.example) examples.set(l.id, text);
      return l;
    },
  };
}
const layout = (colors: string[], layers: Layer[]): SlideLayout => ({ slides: colors.map(color => ({ color, seconds: SECONDS })), layers });

type Pair = Pick<SlideTemplate, 'landscape' | 'portrait'>;
const ex = { example: true } as const;

/** A building's notice: the date large, as on a day calendar, then what residents are asked to do. */
function notice(): Pair {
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
function shop(): Pair {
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

/** ゴミの日: the week as a row of coloured bins. */
function garbage(): Pair {
  const { box, text } = kit('garbage'), BG = '#e6eff4', DEEP = '#1d4f73', NONE = '#d3dfe6', MUTED = '#4a5d6a';
  const RED = '#d9442b', BLUE = '#2273b5', GREEN = '#2c7d4f';
  const week: [string, string, string][] = [['月', '燃える\nゴミ', RED], ['火', 'なし', NONE], ['水', '資源', BLUE], ['木', '燃える\nゴミ', RED], ['金', 'プラ', GREEN], ['土', 'なし', NONE], ['日', 'なし', NONE]];
  const asks: [string, string, string][] = [['燃えるゴミ', '中の見える袋に入れてください', RED], ['缶・びん', '中をすすいでください', BLUE], ['粗大ゴミ', '先に予約が必要です', '#f0b429']];
  return {
    landscape: layout([BG, DEEP], [
      text('見出し', [100, 80, 820, 180], 0, 'ゴミの日', 144),
      text('時間', [960, 120, 860, 110], 0, '朝8時までに出してください', 64, { right: true, color: DEEP, ...ex }),
      ...week.flatMap(([day, what, fill], i) => [
        box(`${day}の面`, [100 + i * 248, 330, 232, 640], 0, fill, { radius: 24 }),
        text(`${day}`, [100 + i * 248, 380, 232, 170], 0, day, 132, { center: true, color: fill === NONE ? MUTED : WHITE }),
        text(`${day}のゴミ`, [100 + i * 248, 660, 232, 200], 0, what, 68, { center: true, line: 1.3, color: fill === NONE ? MUTED : WHITE, ...ex }),
      ]),
      text('見出し', [140, 100, 1640, 160], 1, '出す前に、もう一度', 124, { color: WHITE }),
      ...asks.flatMap(([what, how, fill], i) => [
        box(`印${i + 1}`, [140, 340 + i * 180, 460, 140], 1, fill, { radius: 24 }),
        text(`種類${i + 1}`, [140, 366 + i * 180, 460, 100], 1, what, 72, { center: true, color: i === 2 ? INK : WHITE, ...ex }),
        text(`お願い${i + 1}`, [650, 360 + i * 180, 1170, 110], 1, how, 78, { color: WHITE, enter: 'rise', ...ex }),
      ]),
      text('問い合わせ', [140, 920, 1640, 80], 1, '粗大ゴミの受付：00-0000-0000', 54, { color: WHITE, weight: 400, ...ex }),
    ]),
    portrait: layout([BG, DEEP], [
      text('見出し', [90, 80, 900, 200], 0, 'ゴミの日', 156),
      text('時間', [90, 320, 900, 100], 0, '朝8時までに出してください', 66, { color: DEEP, ...ex }),
      ...week.flatMap(([day, what, fill], i) => [
        box(`${day}の面`, [90, 460 + i * 194, 900, 178], 0, fill, { radius: 24 }),
        text(`${day}`, [130, 484 + i * 194, 170, 140], 0, day, 108, { center: true, color: fill === NONE ? MUTED : WHITE }),
        text(`${day}のゴミ`, [360, 494 + i * 194, 600, 120], 0, what.replace('\n', ''), 88, { color: fill === NONE ? MUTED : WHITE, ...ex }),
      ]),
      text('見出し', [90, 160, 960, 330], 1, '出す前に、\nもう一度', 128, { color: WHITE, line: 1.25 }),
      ...asks.flatMap(([what, how, fill], i) => [
        box(`印${i + 1}`, [90, 570 + i * 350, 460, 124], 1, fill, { radius: 24 }),
        text(`種類${i + 1}`, [90, 588 + i * 350, 460, 100], 1, what, 72, { center: true, color: i === 2 ? INK : WHITE, ...ex }),
        text(`お願い${i + 1}`, [90, 730 + i * 350, 960, 100], 1, how, 66, { color: WHITE, enter: 'rise', ...ex }),
      ]),
      text('問い合わせ', [90, 1680, 900, 160], 1, '粗大ゴミの受付\n00-0000-0000', 54, { color: WHITE, weight: 400, line: 1.4, ...ex }),
    ]),
  };
}

/** 防災訓練: the hazard tape, then what to do in order. */
function drill(): Pair {
  const { box, text } = kit('drill'), ORANGE = '#ff7a1a', DARK = '#1b1a17';
  const tape = (n: number) => `repeating-linear-gradient(-45deg,${DARK} 0 ${n}%,#ffd400 ${n}% ${2 * n}%)`;
  const steps = ['放送が流れます', '階段で1階へおります', '受付で部屋番号を伝えます'];
  return {
    landscape: layout([ORANGE, DARK], [
      box('テープ上', [0, 0, 1920, 110], 0, tape(2.5)),
      box('テープ下', [0, 970, 1920, 110], 0, tape(2.5)),
      text('見出し', [120, 190, 1300, 340], 0, '防災訓練', 280, { enter: 'pop' }),
      text('日', [120, 570, 1000, 170], 0, '3月7日（日）', 132, ex),
      text('時間', [1130, 582, 700, 150], 0, '10:00から', 116, { right: true, ...ex }),
      text('場所', [120, 780, 1680, 110], 0, '集合：1階エントランス前', 80, ex),
      text('見出し', [120, 90, 1680, 160], 1, '放送が鳴ったら', 120, { color: ORANGE }),
      ...steps.flatMap((s, i) => [
        box(`番号の面${i + 1}`, [120, 320 + i * 190, 150, 150], 1, ORANGE, { radius: 'pill' }),
        text(`番号${i + 1}`, [120, 335 + i * 190, 150, 125], 1, `${i + 1}`, 100, { center: true }),
        text(`流れ${i + 1}`, [330, 335 + i * 190, 1500, 125], 1, s, 100, { color: WHITE, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [120, 920, 1680, 80], 1, 'エレベーターは使えません', 58, { color: ORANGE, ...ex }),
    ]),
    portrait: layout([ORANGE, DARK], [
      box('テープ上', [0, 0, 1080, 130], 0, tape(4)),
      box('テープ下', [0, 1790, 1080, 130], 0, tape(4)),
      text('見出し', [90, 260, 960, 880], 0, '防災\n訓練', 420, { line: 1.04, enter: 'pop' }),
      text('日', [90, 1200, 960, 170], 0, '3月7日（日）', 128, ex),
      text('時間', [90, 1380, 960, 150], 0, '10:00から', 116, ex),
      text('場所', [90, 1590, 960, 110], 0, '集合：1階エントランス前', 78, ex),
      text('見出し', [90, 180, 960, 170], 1, '放送が鳴ったら', 124, { color: ORANGE }),
      ...['放送が\n流れます', '階段で\n1階へおります', '受付で部屋番号を\n伝えます'].flatMap((s, i) => [
        box(`番号の面${i + 1}`, [90, 480 + i * 370, 150, 150], 1, ORANGE, { radius: 'pill' }),
        text(`番号${i + 1}`, [90, 495 + i * 370, 150, 125], 1, `${i + 1}`, 100, { center: true }),
        text(`流れ${i + 1}`, [290, 480 + i * 370, 770, 260], 1, s, 88, { color: WHITE, line: 1.35, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [90, 1680, 960, 90], 1, 'エレベーターは使えません', 64, { color: ORANGE, ...ex }),
    ]),
  };
}

/** 工事のお知らせ: a drawing sheet, with the period as a dimension line. */
function works(): Pair {
  const { box, text } = kit('works'), BLUE = '#17479e', PALE = '#cfe0ff', LINE = 'rgba(255,255,255,.13)';
  const grid = (a: number, b: number) => `repeating-linear-gradient(90deg,${LINE} 0 ${a / 25}%,transparent ${a / 25}% ${a}%),repeating-linear-gradient(0deg,${LINE} 0 ${b / 25}%,transparent ${b / 25}% ${b}%)`;
  const rows: [string, string][] = [['作業時間', '9:00〜17:00'], ['お休み', '日曜・祝日'], ['お願い', '作業中は窓を閉めてください']];
  return {
    landscape: layout([BLUE, WHITE], [
      box('方眼', [0, 0, 1920, 1080], 0, grid(5, 8.889)),
      text('種類', [140, 120, 1000, 90], 0, '工事のお知らせ', 68, { color: PALE }),
      text('工事名', [130, 230, 1700, 270], 0, '外壁塗装工事', 212, { color: WHITE, enter: 'rise', ...ex }),
      box('始まりの線', [140, 640, 6, 120], 0, WHITE),
      box('期間の線', [140, 697, 1640, 6], 0, WHITE),
      box('終わりの線', [1774, 640, 6, 120], 0, WHITE),
      text('始まり', [140, 790, 760, 160], 0, '2月1日', 128, { color: WHITE, ...ex }),
      text('終わり', [1020, 790, 760, 160], 0, '3月15日', 128, { color: WHITE, right: true, ...ex }),
      text('見出し', [140, 90, 1640, 150], 1, '工事中のお願い', 112, { color: BLUE }),
      ...rows.flatMap(([k, v], i) => [
        box(`線${i + 1}`, [140, 300 + i * 190, 1640, 4], 1, BLUE),
        text(`項目${i + 1}`, [140, 350 + i * 190, 360, 100], 1, k, 64, { color: BLUE, ...ex }),
        text(`内容${i + 1}`, [520, 338 + i * 190, 1300, 120], 1, v, 88, { enter: 'rise', ...ex }),
      ]),
      text('問い合わせ', [140, 920, 1640, 80], 1, 'お問い合わせ：管理室 00-0000-0000', 54, { weight: 400, ...ex }),
    ]),
    portrait: layout([BLUE, WHITE], [
      box('方眼', [0, 0, 1080, 1920], 0, grid(8.889, 5)),
      text('種類', [90, 200, 900, 100], 0, '工事のお知らせ', 72, { color: PALE }),
      text('工事名', [80, 340, 980, 600], 0, '外壁塗装\n工事', 230, { color: WHITE, line: 1.25, enter: 'rise', ...ex }),
      text('始まり', [180, 1080, 860, 190], 0, '2月1日', 150, { color: WHITE, ...ex }),
      box('期間の線', [117, 1130, 6, 500], 0, WHITE),
      box('始まりの線', [90, 1130, 60, 6], 0, WHITE),
      box('終わりの線', [90, 1624, 60, 6], 0, WHITE),
      text('から', [184, 1310, 800, 90], 0, 'から', 64, { color: PALE }),
      text('終わり', [180, 1470, 860, 190], 0, '3月15日', 150, { color: WHITE, ...ex }),
      text('見出し', [90, 180, 960, 170], 1, '工事中のお願い', 124, { color: BLUE }),
      ...['9:00〜17:00', '日曜・祝日', '作業中は窓を\n閉めてください'].flatMap((v, i) => [
        box(`線${i + 1}`, [90, 450 + i * 350, 900, 4], 1, BLUE),
        text(`項目${i + 1}`, [90, 500 + i * 350, 900, 90], 1, rows[i][0], 60, { color: BLUE, ...ex }),
        text(`内容${i + 1}`, [90, 590 + i * 350, 960, 300], 1, v, 104, { line: 1.3, enter: 'rise', ...ex }),
      ]),
      text('問い合わせ', [90, 1680, 900, 160], 1, 'お問い合わせ：管理室\n00-0000-0000', 54, { weight: 400, line: 1.4, ...ex }),
    ]),
  };
}

/** 今週のおすすめ: paper menu slips on an izakaya wall. */
function specials(): Pair {
  const { box, text } = kit('specials'), WALL = '#5a1f16', SLIP = '#f8eed6', RED = '#b3261a';
  const dishes: [string, string][] = [['鶏の唐揚げ', '680円'], ['さばの味噌煮', '780円'], ['だし巻き玉子', '520円'], ['季節の天ぷら', '980円']];
  const tilt = [-1, 0.8, -0.6, 1.1];
  return {
    landscape: layout([WALL, SLIP], [
      text('見出し', [100, 170, 620, 540], 0, '今週の\nおすすめ', 138, { color: SLIP, line: 1.35 }),
      text('店名', [110, 860, 620, 90], 0, '居酒屋○○', 64, { color: SLIP, weight: 400, ...ex }),
      ...dishes.flatMap(([dish, price], i) => [
        box(`札${i + 1}`, [770, 80 + i * 236, 1060, 206], 0, SLIP, { rotate: tilt[i], enter: 'rise' }),
        text(`品${i + 1}`, [810, 131 + i * 236, 640, 110], 0, dish, 88, { enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [1465, 135 + i * 236, 335, 100], 0, price, 80, { right: true, color: RED, enter: 'rise', ...ex }),
      ]),
      box('今日の面', [0, 0, 640, 1080], 1, RED),
      text('今日', [0, 330, 640, 430], 1, '一番\n人気', 170, { color: SLIP, center: true, line: 1.2 }),
      text('品', [740, 170, 1140, 180], 1, '鶏の唐揚げ', 144, { enter: 'rise', ...ex }),
      text('説明', [740, 390, 1140, 220], 1, '注文を受けてから、\n二度揚げしています', 76, { line: 1.4, weight: 400, ...ex }),
      text('値段', [730, 640, 1140, 260], 1, '680円', 200, { color: RED, enter: 'pop', ...ex }),
      text('営業時間', [740, 930, 1140, 80], 1, '17:00〜23:00　月曜定休', 54, ex),
    ]),
    portrait: layout([WALL, SLIP], [
      text('見出し', [90, 150, 960, 430], 0, '今週の\nおすすめ', 160, { color: SLIP, line: 1.3 }),
      ...dishes.flatMap(([dish, price], i) => [
        box(`札${i + 1}`, [70, 640 + i * 264, 940, 230], 0, SLIP, { rotate: tilt[i], enter: 'rise' }),
        text(`品${i + 1}`, [100, 705 + i * 264, 550, 100], 0, dish, 78, { enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [660, 705 + i * 264, 325, 100], 0, price, 78, { right: true, color: RED, enter: 'rise', ...ex }),
      ]),
      text('店名', [90, 1740, 900, 90], 0, '居酒屋○○', 64, { color: SLIP, weight: 400, ...ex }),
      box('今日の面', [0, 0, 1080, 620], 1, RED),
      text('今日', [0, 180, 1080, 260], 1, '一番人気', 200, { color: SLIP, center: true }),
      text('品', [90, 760, 960, 200], 1, '鶏の唐揚げ', 136, { enter: 'rise', ...ex }),
      text('説明', [90, 1000, 960, 230], 1, '注文を受けてから、\n二度揚げしています', 80, { line: 1.4, weight: 400, ...ex }),
      text('値段', [80, 1290, 960, 310], 1, '680円', 232, { color: RED, enter: 'pop', ...ex }),
      text('営業時間', [90, 1720, 960, 80], 1, '17:00〜23:00　月曜定休', 60, ex),
    ]),
  };
}

/** ランチ: a plate between a fork and a knife, the price on it. */
function lunch(): Pair {
  const { box, text } = kit('lunch'), TOMATO = '#e2482d', CLOTH = '#fff3dc', STEEL = '#ffd9b0', OLIVE = '#4d5a1f';
  /** One table setting around a plate of `d` at (x, y). */
  const plate = (x: number, y: number, d: number, gap: number) => {
    const t = d * 0.034, h = d * 0.86, top = y + d * 0.07, f = x - gap - t * 5, k = x + d + gap;
    return [
      ...[0, 2, 4].map((c, i) => box(`フォーク${i + 1}`, [f + c * t, top, t, h * 0.3], 0, STEEL, { radius: 'pill' })),
      box('フォークの首', [f, top + h * 0.25, t * 5, h * 0.1], 0, STEEL, { radius: t * 1.6 }),
      box('フォークの柄', [f + t * 1.8, top + h * 0.3, t * 1.4, h * 0.7], 0, STEEL, { radius: 'pill' }),
      box('ナイフの刃', [k, top, t * 2.6, h * 0.56], 0, STEEL, { radius: t * 1.3 }),
      box('ナイフの柄', [k, top + h * 0.5, t * 1.4, h * 0.5], 0, STEEL, { radius: 'pill' }),
      box('皿', [x, y, d, d], 0, WHITE, { radius: 'pill' }),
      box('皿の内側', [x + d * 0.09, y + d * 0.09, d * 0.82, d * 0.82], 0, WHITE, { radius: 'pill', border: [5, '#efe3cf'] }),
    ];
  };
  const sets: [string, string, string][] = [['A', 'ハンバーグ定食', '1,100円'], ['B', '焼き魚定食', '950円'], ['C', '日替わりパスタ', '980円']];
  return {
    landscape: layout([TOMATO, CLOTH], [
      ...plate(1000, 190, 700, 50),
      text('見出し', [110, 230, 700, 270], 0, 'ランチ', 200, { color: WHITE }),
      text('時間', [110, 500, 740, 120], 0, '11:00〜14:00', 92, { color: WHITE, ...ex }),
      text('店名', [110, 840, 740, 90], 0, '○○食堂', 64, { color: WHITE, weight: 400, ...ex }),
      text('皿の上', [1000, 360, 700, 100], 0, '定食', 76, { center: true, color: OLIVE, ...ex }),
      text('値段', [1000, 460, 700, 230], 0, '950円', 170, { center: true, enter: 'pop', ...ex }),
      text('から', [1000, 670, 700, 90], 0, 'から', 64, { center: true }),
      text('見出し', [140, 80, 1640, 140], 1, '今日のランチ', 104, { color: TOMATO }),
      ...sets.flatMap(([k, dish, price], i) => [
        box(`記号の面${i + 1}`, [140, 290 + i * 190, 140, 140], 1, i === 0 ? TOMATO : OLIVE, { radius: 'pill' }),
        text(`記号${i + 1}`, [140, 306 + i * 190, 140, 110], 1, k, 86, { center: true, color: WHITE }),
        text(`品${i + 1}`, [340, 300 + i * 190, 960, 125], 1, dish, 96, { enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [1300, 300 + i * 190, 480, 125], 1, price, 96, { right: true, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [140, 900, 1640, 100], 1, 'ごはんの大盛りは無料です', 70, { color: TOMATO, ...ex }),
    ]),
    portrait: layout([TOMATO, CLOTH], [
      text('見出し', [90, 170, 960, 320], 0, 'ランチ', 260, { color: WHITE }),
      text('時間', [90, 500, 960, 150], 0, '11:00〜14:00', 118, { color: WHITE, ...ex }),
      ...plate(205, 820, 670, 40),
      text('皿の上', [205, 980, 670, 100], 0, '定食', 74, { center: true, color: OLIVE, ...ex }),
      text('値段', [205, 1080, 670, 210], 0, '950円', 162, { center: true, enter: 'pop', ...ex }),
      text('から', [205, 1280, 670, 90], 0, 'から', 62, { center: true }),
      text('店名', [90, 1690, 900, 90], 0, '○○食堂', 68, { color: WHITE, weight: 400, ...ex }),
      text('見出し', [90, 170, 960, 170], 1, '今日のランチ', 128, { color: TOMATO }),
      ...sets.flatMap(([k, dish, price], i) => [
        box(`記号の面${i + 1}`, [90, 480 + i * 370, 150, 150], 1, i === 0 ? TOMATO : OLIVE, { radius: 'pill' }),
        text(`記号${i + 1}`, [90, 498 + i * 370, 150, 115], 1, k, 92, { center: true, color: WHITE }),
        text(`品${i + 1}`, [290, 490 + i * 370, 770, 130], 1, dish, 104, { enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [290, 625 + i * 370, 770, 130], 1, price, 104, { color: TOMATO, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [90, 1660, 960, 100], 1, 'ごはんの大盛りは無料です', 74, ex),
    ]),
  };
}

/** セール: the number as large as the screen allows, crossed by a slanted band. */
function sale(): Pair {
  const { box, qr, text } = kit('sale'), PINK = '#ff2e78', NIGHT = '#1a0b2e';
  return {
    landscape: layout([PINK, NIGHT], [
      text('割引', [70, 120, 860, 700], 0, '50', 640, { color: WHITE, line: 1.05, enter: 'pop', ...ex }),
      text('単位', [900, 270, 960, 300], 0, '%OFF', 250, { color: WHITE, line: 1.1 }),
      text('最大', [110, 70, 500, 150], 0, '最大', 112, { color: NIGHT }),
      box('帯', [-60, 800, 2040, 190], 0, NIGHT, { rotate: -3 }),
      { ...text('見出し', [120, 815, 1680, 160], 0, '冬のセール', 118, { color: WHITE, ...ex }), rotate: -3 },
      text('いつまで', [910, 580, 900, 140], 0, '1月31日まで', 108, { color: NIGHT, ...ex }),
      text('見出し', [120, 110, 1080, 150], 1, '冬のセール', 112, { color: PINK, ...ex }),
      text('初日', [120, 290, 1080, 220], 1, '1月8日から', 160, { color: WHITE, ...ex }),
      text('最終日', [120, 500, 1080, 220], 1, '1月31日まで', 160, { color: WHITE, ...ex }),
      text('対象', [120, 780, 1080, 100], 1, 'コート・ニット・ブーツ', 70, { color: WHITE, ...ex }),
      text('店名', [120, 900, 1080, 80], 1, '○○洋品店', 50, { color: WHITE, weight: 400, ...ex }),
      box('QRの面', [1300, 0, 620, 1080], 1, PINK),
      box('QRの余白', [1370, 220, 480, 480], 1, WHITE),
      qr([1390, 240, 440, 440], 1),
      text('QRの案内', [1300, 750, 620, 150], 1, '対象の商品を\nスマホで見る', 50, { center: true, line: 1.4, color: NIGHT }),
    ]),
    portrait: layout([PINK, NIGHT], [
      text('最大', [90, 150, 900, 150], 0, '最大', 120, { color: NIGHT }),
      text('割引', [40, 270, 1040, 790], 0, '50', 740, { color: WHITE, line: 1.05, enter: 'pop', ...ex }),
      text('単位', [80, 1000, 1000, 320], 0, '%OFF', 290, { color: WHITE, line: 1.1 }),
      box('帯', [-60, 1420, 1200, 220], 0, NIGHT, { rotate: -4 }),
      { ...text('見出し', [80, 1440, 920, 180], 0, '冬のセール', 130, { color: WHITE, ...ex }), rotate: -4 },
      text('いつまで', [90, 1700, 960, 130], 0, '1月31日まで', 100, { color: NIGHT, ...ex }),
      text('見出し', [90, 150, 960, 160], 1, '冬のセール', 120, { color: PINK, ...ex }),
      text('初日', [90, 350, 980, 200], 1, '1月8日から', 150, { color: WHITE, ...ex }),
      text('最終日', [90, 550, 980, 200], 1, '1月31日まで', 150, { color: WHITE, ...ex }),
      text('対象', [90, 830, 960, 100], 1, 'コート・ニット・ブーツ', 74, { color: WHITE, ...ex }),
      box('QRの面', [0, 1010, 1080, 910], 1, PINK),
      box('QRの余白', [290, 1080, 500, 500], 1, WHITE),
      qr([310, 1100, 460, 460], 1),
      text('QRの案内', [0, 1610, 1080, 160], 1, '対象の商品を\nスマホで見る', 54, { center: true, line: 1.4, color: NIGHT }),
      text('店名', [0, 1800, 1080, 70], 1, '○○洋品店', 46, { center: true, weight: 400, color: NIGHT, ...ex }),
    ]),
  };
}

/** 新規オープン: the red and white curtain of an opening day. */
function opening(): Pair {
  const { box, qr, text } = kit('opening'), RED = '#c8102e', GOLD = '#a67c1a', CREAM = '#fffaf0';
  const curtain = (n: number) => `repeating-linear-gradient(90deg,${RED} 0 ${n}%,#fff ${n}% ${2 * n}%)`;
  return {
    landscape: layout([CREAM, RED], [
      box('幕', [0, 0, 1920, 250], 0, curtain(100 / 19)),
      box('幕のひも', [0, 250, 1920, 14], 0, GOLD),
      text('前置き', [0, 330, 1920, 110], 0, '○○ベーカリー', 84, { center: true, ...ex }),
      text('見出し', [0, 440, 1920, 330], 0, '新規オープン', 270, { center: true, color: RED, enter: 'pop' }),
      text('日', [0, 810, 1920, 180], 0, '2月13日（土） 9:00', 136, { center: true, ...ex }),
      text('先着', [120, 120, 1100, 130], 1, '先着100名さまに', 100, { color: WHITE, ...ex }),
      text('贈り物', [110, 270, 1130, 420], 1, '食パンを\nプレゼント', 164, { color: WHITE, line: 1.25, enter: 'rise', ...ex }),
      text('場所', [120, 780, 1100, 170], 1, '○○駅 北口から徒歩2分\n毎日 9:00〜19:00', 58, { color: WHITE, line: 1.4, ...ex }),
      box('QRの面', [1300, 0, 620, 1080], 1, CREAM),
      qr([1380, 230, 460, 460], 1),
      text('QRの案内', [1300, 750, 620, 150], 1, 'スマホで読み取って\n地図を見る', 50, { center: true, line: 1.4 }),
    ]),
    portrait: layout([CREAM, RED], [
      box('幕', [0, 0, 1080, 420], 0, curtain(100 / 13)),
      box('幕のひも', [0, 420, 1080, 16], 0, GOLD),
      text('前置き', [0, 580, 1080, 120], 0, '○○ベーカリー', 92, { center: true, ...ex }),
      text('見出し', [0, 730, 1080, 600], 0, '新規\nオープン', 250, { center: true, color: RED, line: 1.18, enter: 'pop' }),
      text('日', [0, 1420, 1080, 190], 0, '2月13日（土）', 140, { center: true, ...ex }),
      text('時間', [0, 1620, 1080, 150], 0, '9:00から', 110, { center: true, ...ex }),
      text('先着', [90, 160, 960, 140], 1, '先着100名さまに', 108, { color: WHITE, ...ex }),
      text('贈り物', [80, 330, 980, 440], 1, '食パンを\nプレゼント', 172, { color: WHITE, line: 1.25, enter: 'rise', ...ex }),
      text('場所', [90, 820, 960, 180], 1, '○○駅 北口から徒歩2分\n毎日 9:00〜19:00', 62, { color: WHITE, line: 1.4, ...ex }),
      box('QRの面', [0, 1080, 1080, 840], 1, CREAM),
      qr([310, 1160, 460, 460], 1),
      text('QRの案内', [0, 1660, 1080, 160], 1, 'スマホで読み取って\n地図を見る', 54, { center: true, line: 1.4 }),
    ]),
  };
}

/** 美容室: one round mirror and thin letters. */
function salon(): Pair {
  const { box, qr, text } = kit('salon'), CLAY = '#c9b8a8', DEEP = '#3a2e2a', PALE = '#f1eae3', GLASS = 'linear-gradient(135deg,#ffffff 0%,#e9f0f0 45%,#cfdcdc 46%,#e3ecec 100%)';
  const menu: [string, string][] = [['カット', '4,950円'], ['カラー', '7,700円'], ['パーマ', '8,800円']];
  return {
    landscape: layout([CLAY, PALE], [
      box('鏡', [1010, 110, 780, 780], 0, GLASS, { radius: 'pill', border: [14, DEEP], enter: 'pop' }),
      box('棚', [900, 886, 1020, 14], 0, DEEP),
      text('ことば', [130, 150, 860, 540], 0, '髪を、\n整える。', 178, { color: DEEP, weight: 300, line: 1.4, enter: 'rise', ...ex }),
      text('店名', [130, 760, 760, 100], 0, '美容室○○', 72, { color: DEEP, ...ex }),
      text('場所', [130, 870, 760, 80], 0, '○○駅から徒歩4分', 52, { color: DEEP, weight: 400, ...ex }),
      ...menu.flatMap(([k, v], i) => [
        text(`品${i + 1}`, [130, 170 + i * 200, 480, 140], 1, k, 104, { color: DEEP, weight: 300, enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [600, 170 + i * 200, 560, 140], 1, v, 104, { color: DEEP, weight: 300, right: true, enter: 'rise', ...ex }),
        box(`線${i + 1}`, [130, 325 + i * 200, 1030, 3], 1, CLAY),
      ]),
      text('営業時間', [130, 850, 1100, 80], 1, '10:00〜19:00　火曜定休', 56, { color: DEEP, weight: 400, ...ex }),
      box('QRの面', [1300, 0, 620, 1080], 1, DEEP),
      box('QRの余白', [1370, 220, 480, 480], 1, WHITE),
      qr([1390, 240, 440, 440], 1),
      text('QRの案内', [1300, 750, 620, 160], 1, 'スマホで\n予約する', 54, { center: true, line: 1.4, color: PALE }),
    ]),
    portrait: layout([CLAY, PALE], [
      box('鏡', [150, 150, 780, 780], 0, GLASS, { radius: 'pill', border: [14, DEEP], enter: 'pop' }),
      box('棚', [0, 926, 1080, 14], 0, DEEP),
      text('ことば', [90, 1060, 960, 520], 0, '髪を、\n整える。', 184, { color: DEEP, weight: 300, line: 1.3, enter: 'rise', ...ex }),
      text('店名', [90, 1650, 960, 100], 0, '美容室○○', 76, { color: DEEP, ...ex }),
      text('場所', [90, 1760, 960, 80], 0, '○○駅から徒歩4分', 54, { color: DEEP, weight: 400, ...ex }),
      ...menu.flatMap(([k, v], i) => [
        text(`品${i + 1}`, [90, 190 + i * 200, 440, 140], 1, k, 100, { color: DEEP, weight: 300, enter: 'rise', ...ex }),
        text(`値段${i + 1}`, [480, 190 + i * 200, 510, 140], 1, v, 100, { color: DEEP, weight: 300, right: true, enter: 'rise', ...ex }),
        box(`線${i + 1}`, [90, 345 + i * 200, 900, 3], 1, CLAY),
      ]),
      text('営業時間', [90, 860, 960, 90], 1, '10:00〜19:00　火曜定休', 60, { color: DEEP, weight: 400, ...ex }),
      box('QRの面', [0, 1060, 1080, 860], 1, DEEP),
      box('QRの余白', [290, 1140, 500, 500], 1, WHITE),
      qr([310, 1160, 460, 460], 1),
      text('QRの案内', [0, 1690, 1080, 170], 1, 'スマホで\n予約する', 58, { center: true, line: 1.4, color: PALE }),
    ]),
  };
}

/** スタッフ募集: the pay, on a name badge. */
function hiring(): Pair {
  const { box, qr, text } = kit('hiring'), TEAL = '#0c8f8f', LIGHT = '#dff3ef';
  const terms = ['週2日、1日4時間から', '未経験の方も歓迎', '交通費を支給'];
  return {
    landscape: layout([TEAL, LIGHT], [
      text('見出し', [110, 190, 760, 540], 0, 'スタッフ\n募集', 184, { color: WHITE, line: 1.3 }),
      text('仕事', [110, 800, 760, 110], 0, 'レジ・品出し', 84, { color: WHITE, ...ex }),
      box('名札のひも', [1330, 0, 60, 230], 0, INK),
      box('名札', [920, 190, 880, 740], 0, WHITE, { radius: 48, enter: 'rise' }),
      box('名札の穴', [1290, 232, 140, 32], 0, TEAL, { radius: 'pill', enter: 'rise' }),
      text('時給', [920, 330, 880, 120], 0, '時給', 92, { center: true, enter: 'rise' }),
      text('金額', [920, 460, 880, 270], 0, '1,250円', 196, { center: true, color: TEAL, enter: 'rise', ...ex }),
      text('店名', [920, 780, 880, 90], 0, 'スーパー○○', 60, { center: true, weight: 400, enter: 'rise', ...ex }),
      text('見出し', [130, 100, 1100, 150], 1, 'こんな働き方です', 112, { color: TEAL }),
      ...terms.flatMap((s, i) => [
        box(`印${i + 1}`, [130, 372 + i * 170, 44, 44], 1, TEAL, { radius: 'pill' }),
        text(`条件${i + 1}`, [210, 340 + i * 170, 1040, 110], 1, s, 84, { enter: 'rise', ...ex }),
      ]),
      text('電話', [130, 890, 1100, 90], 1, 'お電話でも：00-0000-0000', 58, { weight: 400, ...ex }),
      box('QRの面', [1300, 0, 620, 1080], 1, TEAL),
      box('QRの余白', [1370, 220, 480, 480], 1, WHITE),
      qr([1390, 240, 440, 440], 1),
      text('QRの案内', [1300, 750, 620, 160], 1, 'スマホで\n応募する', 54, { center: true, line: 1.4, color: WHITE }),
    ]),
    portrait: layout([TEAL, LIGHT], [
      text('見出し', [90, 1100, 960, 520], 0, 'スタッフ\n募集', 210, { color: WHITE, line: 1.22 }),
      text('仕事', [90, 1690, 960, 120], 0, 'レジ・品出し', 92, { color: WHITE, ...ex }),
      box('名札のひも', [510, 0, 60, 260], 0, INK),
      box('名札', [90, 220, 900, 760], 0, WHITE, { radius: 48, enter: 'rise' }),
      box('名札の穴', [470, 262, 140, 32], 0, TEAL, { radius: 'pill', enter: 'rise' }),
      text('時給', [90, 370, 900, 120], 0, '時給', 92, { center: true, enter: 'rise' }),
      text('金額', [90, 500, 900, 270], 0, '1,250円', 200, { center: true, color: TEAL, enter: 'rise', ...ex }),
      text('店名', [90, 820, 900, 90], 0, 'スーパー○○', 62, { center: true, weight: 400, enter: 'rise', ...ex }),
      text('見出し', [90, 170, 960, 160], 1, 'こんな働き方です', 116, { color: TEAL }),
      ...terms.flatMap((s, i) => [
        box(`印${i + 1}`, [90, 452 + i * 160, 44, 44], 1, TEAL, { radius: 'pill' }),
        text(`条件${i + 1}`, [170, 420 + i * 160, 890, 110], 1, s, 84, { enter: 'rise', ...ex }),
      ]),
      text('電話', [90, 920, 960, 90], 1, 'お電話でも：00-0000-0000', 60, { weight: 400, ...ex }),
      box('QRの面', [0, 1070, 1080, 850], 1, TEAL),
      box('QRの余白', [290, 1140, 500, 500], 1, WHITE),
      qr([310, 1160, 460, 460], 1),
      text('QRの案内', [0, 1690, 1080, 170], 1, 'スマホで\n応募する', 58, { center: true, line: 1.4, color: WHITE }),
    ]),
  };
}

/** イベント: a string of lanterns at dusk. */
function festival(): Pair {
  const { box, text } = kit('festival'), DUSK = 'linear-gradient(180deg,#141a44 0%,#3a2a66 62%,#a2456a 100%)', NAVY = '#141a44', GLOW = 'radial-gradient(ellipse at center,#ffe08a 0%,#ff9d3c 55%,#ef5b2a 100%)', WARM = '#ffd98a';
  const lanterns = (xs: number[], ys: number[], w: number, slide: number) => xs.flatMap((x, i) => [
    box(`ちょうちんの上${i + 1}`, [x + w * 0.27, ys[i] - w * 0.09, w * 0.46, w * 0.14], slide, '#b98a4a'),
    box(`ちょうちんの下${i + 1}`, [x + w * 0.27, ys[i] + w * 1.15, w * 0.46, w * 0.14], slide, '#b98a4a'),
    box(`ちょうちん${i + 1}`, [x, ys[i], w, w * 1.2], slide, GLOW, { radius: w * 0.42 }),
  ]);
  const times: [string, string][] = [['16:00', '屋台オープン'], ['17:30', '子どもみこし'], ['19:00', '盆おどり']];
  return {
    landscape: layout([NAVY, NAVY], [
      box('夕空', [0, 0, 1920, 1080], 0, DUSK),
      box('ひも', [0, 60, 1920, 5], 0, '#b98a4a'),
      ...lanterns([90, 400, 710, 1020, 1330, 1640], [80, 80, 80, 80, 80, 80], 190, 0),
      text('見出し', [0, 385, 1920, 345], 0, '夏まつり', 280, { center: true, color: WHITE, enter: 'pop', ...ex }),
      text('日', [0, 740, 1920, 160], 0, '8月7日（土） 16:00から', 116, { center: true, color: WARM, ...ex }),
      text('場所', [0, 920, 1920, 90], 0, '○○公園', 68, { center: true, color: WHITE, ...ex }),
      box('夕空', [0, 0, 1920, 1080], 1, DUSK),
      text('見出し', [140, 90, 1640, 150], 1, '当日の予定', 112, { color: WARM }),
      ...times.flatMap(([at, what], i) => [
        text(`時刻${i + 1}`, [140, 320 + i * 190, 560, 150], 1, at, 124, { color: WARM, enter: 'rise', ...ex }),
        text(`内容${i + 1}`, [720, 320 + i * 190, 1100, 150], 1, what, 124, { color: WHITE, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [140, 920, 1640, 80], 1, '雨のときは8月8日（日）に行います', 58, { color: WHITE, ...ex }),
    ]),
    portrait: layout([NAVY, NAVY], [
      box('夕空', [0, 0, 1080, 1920], 0, DUSK),
      box('ひも上', [0, 120, 1080, 5], 0, '#b98a4a'),
      ...lanterns([70, 320, 570, 820], [140, 140, 140, 140], 190, 0),
      text('見出し', [0, 620, 1080, 640], 0, '夏\nまつり', 290, { center: true, color: WHITE, line: 1.1, enter: 'pop', ...ex }),
      text('日', [0, 1360, 1080, 170], 0, '8月7日（土）', 136, { center: true, color: WARM, ...ex }),
      text('時間', [0, 1540, 1080, 130], 0, '16:00から', 104, { center: true, color: WARM, ...ex }),
      text('場所', [0, 1720, 1080, 100], 0, '○○公園', 76, { center: true, color: WHITE, ...ex }),
      box('夕空', [0, 0, 1080, 1920], 1, DUSK),
      text('見出し', [90, 180, 960, 170], 1, '当日の予定', 128, { color: WARM }),
      ...times.flatMap(([at, what], i) => [
        text(`時刻${i + 1}`, [90, 480 + i * 370, 960, 150], 1, at, 120, { color: WARM, enter: 'rise', ...ex }),
        text(`内容${i + 1}`, [90, 620 + i * 370, 960, 170], 1, what, 132, { color: WHITE, enter: 'rise', ...ex }),
      ]),
      text('ひとこと', [90, 1660, 960, 170], 1, '雨のときは\n8月8日（日）に行います', 60, { color: WHITE, line: 1.4, ...ex }),
    ]),
  };
}

/** Each template once, in the picker's order: the Japanese name and group, then the English. */
const ALL: [id: string, ja: [string, string], en: [string, string], layouts: Pair][] = [
  ['notice', ['建物のお知らせ', '建物'], ['Building notice', 'Buildings'], notice()],
  ['garbage', ['ゴミの日', '建物'], ['Rubbish days', 'Buildings'], garbage()],
  ['drill', ['防災訓練', '建物'], ['Emergency drill', 'Buildings'], drill()],
  ['works', ['工事のお知らせ', '建物'], ['Building works', 'Buildings'], works()],
  ['specials', ['今週のおすすめ', '飲食店'], ["This week's specials", 'Restaurants'], specials()],
  ['lunch', ['ランチ', '飲食店'], ['Lunch', 'Restaurants'], lunch()],
  ['shop', ['ご近所のお店', 'お店'], ['Nearby shop', 'Shops'], shop()],
  ['sale', ['セール', 'お店'], ['Sale', 'Shops'], sale()],
  ['opening', ['新規オープン', 'お店'], ['Grand opening', 'Shops'], opening()],
  ['salon', ['美容室', 'お店'], ['Hair salon', 'Shops'], salon()],
  ['hiring', ['スタッフ募集', '募集・催し'], ['Staff wanted', 'Jobs and events'], hiring()],
  ['festival', ['イベント', '募集・催し'], ['Event', 'Jobs and events'], festival()],
];

/** The names in the page's language; the example words are Japanese in both. */
export const slideTemplates = (ja: boolean): SlideTemplate[] =>
  ALL.map(([id, inJa, inEn, layouts]) => { const [name, group] = ja ? inJa : inEn; return { id, name, group, ...layouts }; });

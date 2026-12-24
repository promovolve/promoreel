---
name: Promoreel
description: A marketplace where advertisers book the screens of owners, run by an operator. Promovolve's sibling, a printed page: ink on white, ruled not boxed, Mincho titles and Gothic text, and the ads as the only colour.
colors:
  fg: "#1a1a1a"
  bg: "#ffffff"
  accent: "#1a1a1a"
  line: "#dddddd"
  field: "#949494"
  bar: "#e6e6e6"
  soft: "#545454"
  night-fg: "#f5f5f5"
  night-bg: "#151515"
  night-accent: "#ececec"
  night-line: "#393939"
  night-field: "#8c8c8c"
  night-bar: "#292929"
  night-soft: "#b1b1b1"
typography:
  headline:
    fontFamily: "'BIZ UDPMincho', 'BIZ UDP明朝', 'Hiragino Mincho ProN', 'Yu Mincho', serif"
    fontSize: "1.875rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.025em"
  title:
    fontFamily: "'BIZ UDPMincho', 'BIZ UDP明朝', 'Hiragino Mincho ProN', 'Yu Mincho', serif"
    fontSize: "1.25rem"
    fontWeight: 700
    letterSpacing: "-0.025em"
  lead-figure:
    fontFamily: "'BIZ UDPMincho', 'BIZ UDP明朝', 'Hiragino Mincho ProN', 'Yu Mincho', serif"
    fontSize: "3rem"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "-0.025em"
    fontFeature: "'tnum'"
  figure:
    fontSize: "1.6em–2em"
    fontWeight: 700
    fontFeature: "'tnum'"
  body:
    fontFamily: "'BIZ UDPGothic', 'BIZ UDPゴシック', system-ui, -apple-system, 'Hiragino Sans', 'Yu Gothic UI', sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.6
  emphasis:
    fontSize: "1.15em"
  small:
    fontSize: "0.9em"
  caption:
    fontSize: "0.85em"
  label:
    fontSize: "0.8em"
  aside:
    fontSize: "0.7em"
rounded:
  radius: "2px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.bg}"
    rounded: "{rounded.radius}"
    padding: "0.5rem 1rem"
    height: "2.25rem"
  button-plain:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.fg}"
    rounded: "{rounded.radius}"
    padding: "0.5rem 1rem"
    height: "2.25rem"
  button-danger:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.fg}"
    rounded: "{rounded.radius}"
    padding: "0.5rem 1rem"
    height: "2.25rem"
  input:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.fg}"
    rounded: "{rounded.radius}"
    padding: "0.5rem"
  top-bar:
    backgroundColor: "{colors.bar}"
    textColor: "{colors.fg}"
    height: "3.5rem"
    padding: "0.4rem 2rem"
  tag:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.fg}"
    rounded: "{rounded.radius}"
    padding: "0 0.4em"
    typography: "{typography.label}"
  stamp:
    backgroundColor: "{colors.fg}"
    textColor: "{colors.bg}"
    rounded: "{rounded.radius}"
    padding: "1px 4px"
  table-header:
    textColor: "{colors.soft}"
    typography: "{typography.caption}"
---
# Design System: Promoreel

## Overview

**Creative North Star: "The Printed Page"**

Promoreel is Promovolve's sibling. An advertiser books screens, an owner sells them, the operator runs the market and moves the money; each signs in to one side at a time. Every page is operating work: what needs you, and what the money is, in words.

It is a printed page. Ink on white, sections divided by rules, not boxes. Actions are ink, links are ink with an underline, states are words. There is no hue except the ads themselves, an owner's 時間帯 kind colours and the 放映スケジュール's ad colours. Dark mode is a full theme with its own values (`prefers-color-scheme`).

**Key Characteristics:**
- Ink on white; a grey top bar; no hue but the ads and the kind and schedule colours
- Ruled parts, panels and cards, never boxed; tables under a 2px ink rule
- Ink actions: one filled primary, outlined secondary and destructive
- 2px corners; one shadow, only on what floats
- Mincho for titles and the lead figure, Gothic for everything else; tabular figures
- One page width; desktop and iPad (768/1024) only, phones get a notice

## Colors

Ten tokens, each with a night value. Templates use the tokens; a literal colour appears only in an owner's kind colours (`--k`), the schedule's ad colours (`schedule.py` `PALETTE`) and the poster's black.

### Primary
- **Ink** (`fg`, `accent`): text, links (underlined, offset 2px), the filled button, the selected side, the current page's underline, the rule over a table, the focus outline.

### Neutral
- **Paper** (`bg`): the ground.
- **Bar Grey** (`bar`): the top bar only.
- **Soft Ink** (`soft`): secondary text, table headers (7:1).
- **Hairline** (`line`): rules between rows and parts, an empty grid cell.
- **Field Edge** (`field`): a control's edge (3:1), the table header's underline, the advisory notice's edge.
- **Refusal / Full** (`fg`, `bg`): ink, not red. A refusal is a bold 2px ink box; 完売 is a reversed ink tag; a full hour is ink with a stripe.

### Named Rules
**The Ink Only Rule.** No hue in the interface. Colour belongs to the ads, an owner's kinds and the schedule's ads, and each is always said in words beside it.

**The Message Rule.** What a スクリーンメッセージ shows on a TV is not the interface: 危険 red, 注意 yellow, 案内 blue, each with its symbol and word (`bulletin.html`). The page shows them only to pick one and to preview it.

**The Kind Colour Rule.** An owner picks a colour per kind; it fills that kind's swatch, its hours in a strip and its sold positions, and nothing else. A day on a kind colour has dark text in both themes.

## Typography

**Display Font:** BIZ UDPMincho 700 (Hiragino Mincho ProN, Yu Mincho)
**Body Font:** BIZ UDPGothic (system-ui, Hiragino Sans)

Both self-hosted in `static/fonts` (OFL). They set 日本語 and English alike.

### Hierarchy
- **Headline** (`h1`, Mincho 700): the page title.
- **Title** (`h2`, Mincho 700): a section; a part's heading at 1.15em.
- **Lead figure** (Mincho 700, tabular): ホーム's one money figure, its label above, its sentence under it at 0.9em.
- **Figure** (700, tabular): a stage of money, the IO panel's take, the wallet balance.
- **Body** (Gothic 400): everything read or operated.
- **Caption / Label** (0.85em / 0.8em): meta lines, hints, legends, table headers, tags.

### Named Rules
**The Two Face Rule.** Mincho for titles and the big figure; Gothic for all else. Weight is 400 or 700.

**The Two-Language Rule.** Every string is in English and 日本語 (`i18n.py`); a label that wraps in Japanese is given room, never truncated.

## Layout

A sticky grey top bar (3.5rem): Promoreel, the side, the side's pages, the side switch and who you are. Below 64rem the pages fold under メニュー. `main` is one width for every page (72rem), so the left edge never moves; forms, paragraphs, notices and video previews keep a 36rem column inside it. A part (`.part`) is a hairline rule with its heading in an 8rem column beside the body from 56rem.

Desktop and iPad only. Under 40rem the page is replaced by a notice to use a computer or tablet.

**The Table Rule.** No table scrolls sideways and none stacks: a long word wraps, and a table keeps few enough columns to fit an iPad held upright (768px).

## Elevation & Depth

Flat. Rules make the structure. One shadow, `--float`, only on floaters: the top bar's popovers, the panel sheet, the decide panel, the schedule picker.

**The Only Floaters Cast Shadows Rule.** A resting surface never has a shadow.

## Shapes

2px corners on everything (`--radius`). Timetable and grid cells are square. Posters are 16:9.

## Components

Every component is a macro file in `src/promoreel/templates/components/`; pages import it and never hand-write its markup. Each macro has examples (`id` = file/name) in `dev/catalogue_examples.py`.

- `alert` (`alert`, `note`): `alert/error`, `alert/notice`, `alert/both`, `alert/note`, `alert/status`, `alert/advisory`, `alert/error-with-link`
- `day` (`day`, `wday`, `md`, `days`): `day/day`, `day/wday`, `day/md`, `day/days`
- `decide` (`decide`): `decide/waiting`, `decide/refused`
- `done` (`done`): `done/two-lines`
- `figure` (`figure`, `figures`, `amount`): `figure/lead`, `figure/zero`, `figure/today`, `figure/values`
- `panel` (`panel`): `panel/form`
- `part` (`part`): `part/now`, `part/other`, `part/lead`, `part/two-on-a-page`
- `period` (`period`): `period/1-day`, `period/3-days`, `period/1-week`, `period/4-weeks`, `period/1-month`, `period/3-months`
- `remove` (`remove`): `remove/delete`
- `sales` (`sales`): `sales/table`
- `strip` (`strip`): `strip/week`, `strip/closed`, `strip/week-mine`, `strip/month`, `strip/full`, `strip/long`
- `swatch` (`swatch`): `swatch/color`, `swatch/eraser`
- `table` (`table`, `td`): `table/default`, `table/empty`, `table/total`, `table/long-words`
- `venue_head` (`venue_head`): `venue_head/full`, `venue_head/bare`
- `week` (`week`): `week/grid`

The catalogue (`dev/catalogue.py`) renders every example in both languages: `uv run uvicorn --app-dir dev catalogue:app --port 8160`. `tests/test_design_system.py` checks the tokens, sizes and radii against this file, that every macro has an example, and that pages hold no copy of a component's markup.

### Buttons
- **Primary:** ink fill, paper text, bold, min-height 2.25rem. One per view.
- **Secondary** (`.plain`) and **destructive** (`.danger`): ink outline on paper. Equals (approve beside reject) are both outlined.
- **Hover:** a light ink tint. `button.link` reads as a link.
- A destructive action always goes through `components/remove.html`: the button in sight, a confirm naming what goes and whether it comes back. No fold hides an action.

### Side switch
A segmented control in an ink outline; the side you are on is filled ink. Another side's waiting count shows on its button.

### Tables
`.results`: a 2px ink rule on top, bold `soft` headers over a `field` line, hairline rows, actions in the last column as narrow as their buttons.

### Notices
A refusal (`alert`) is its reason in a bold 2px ink box, on its own line, announced. A notice is a hairline box. An advisory has a `field` edge, a light fill and a lead word (注意：). Never a side stripe.

### Tags
`.tag`: a small word in a `field` outline. Draft is dashed; changed is reversed. 完売 (`.stamp`) is reversed ink.

### Parts, panels and cards
Ruled, not boxed: a hairline on top, no fill. Another side's part is quieter (400, 80%).

### Strip, timetable, sales grid (signature)
Hours as 24 equal cells: a kind's colour for its hours, `line` for free, solid for sold, dashed for waiting, a stripe for full or closed, each said in words beside it.

### Behaviour
- **htmx.** An htmx answer is the page's own template under `_bare.html`; every route still answers a plain request.
- **View-as.** Staff see an organisation's pages as its admin does, under a bar saying so with 閲覧を終了; post controls are dimmed and refused.
- **Ad editor (`/design`).** Cuelay's editor, set in this page by design.html alone (Cuelay is untouched): the same ink, fonts, 2px corners and one floating shadow; greys for the timeline, ink for 動画の動き. Its snapping guide and playhead stay pink, since they are drawn over the ad's own picture.

## Do's and Don'ts

### Do:
- **Do** say what a figure is in a sentence beside it.
- **Do** show a state in words first; colour and pattern only repeat it.
- **Do** name the object and what follows on every destructive or refusing action.
- **Do** keep copy short; never list a growing set (days) inline in a sentence.
- **Do** use the roles 広告主 / オーナー / 設置場所 / 会員.

### Don't:
- **Don't** box content in cards; use a rule.
- **Don't** use hue for state, links or errors; ink and words carry them.
- **Don't** add a shadow to anything that doesn't float.
- **Don't** let a table scroll sideways or stack.
- **Don't** use hex in a template; use the tokens.
- **Don't** design phone layouts.

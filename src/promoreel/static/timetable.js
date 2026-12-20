// The shop's timetable: pick a kind (or the eraser), then paint hour cells by dragging (mouse,
// pen or touch) or with the keyboard (arrows move, Space/Enter paints). Pressing the pick again,
// or Esc, drops it. Nothing is picked at first, so a press paints nothing (on 番組表 it previews). Each cell's hidden input
// is what Save posts; without this script, Save posts the week as it was drawn. Paint not yet
// saved says so beside Save, Undo puts the week back as drawn, and leaving the page asks first.
// Everything is looked up when it is used and heard on the page, so a timetable htmx draws
// again (a playlist added or removed) works as one drawn at load; drawing it again forgets the
// pick and the paint, so the page goes the old way (a load, which asks) while paint is unsaved.
const grid = () => document.querySelector(".timetable .grid");
const cells = () => [...(grid()?.querySelectorAll("[data-cell]") ?? [])];
const picks = () => [...document.querySelectorAll(".timetable .pick")];
const drawn = new Map(); // a painted cell: its input, colour and label as drawn
let pick = null;
let start = null; // the cell a drag began on; null when not painting

const select = (b) => {
  pick = b;
  picks().forEach((p) => p.setAttribute("aria-pressed", String(p === b)));
};

const dirty = (on) => {
  grid()?.querySelectorAll(".unsaved").forEach((u) => (u.hidden = !on));
  onbeforeunload = on ? (e) => e.preventDefault() : null;
};

const paint = (cell) => {
  const input = cell.nextElementSibling; // its hidden input
  if (!pick || input.value === pick.dataset.kind) return;
  if (!drawn.has(cell)) drawn.set(cell, [input.value, cell.style.backgroundColor, cell.ariaLabel]);
  input.value = pick.dataset.kind;
  cell.style.backgroundColor = pick.dataset.color;
  cell.setAttribute("aria-label", `${cell.dataset.at}, ${pick.dataset.name}`);
  dirty(true);
};

const focus = (cell) => {
  cells().forEach((c) => (c.tabIndex = c === cell ? 0 : -1));
  cell.focus();
};

const fresh = () => {
  drawn.clear();
  dirty(false);
  select(picks().find((p) => p.ariaPressed === "true") ?? null);
  cells().forEach((c, i) => (c.tabIndex = i === 0 ? 0 : -1)); // one tab stop: arrows move inside
};
fresh();
addEventListener("htmx:after:swap", (e) => e.target.id === "main" && fresh()); // not a part of it
// a draw of the whole page while paint is unsaved: post it the old way instead
addEventListener("htmx:before:request", (e) => {
  const form = e.target.closest?.("form");
  if (!onbeforeunload || form?.getAttribute("hx-target") !== "#main") return;
  e.preventDefault();
  HTMLFormElement.prototype.submit.call(form);
});

const inGrid = (e) => grid()?.contains(e.target) && e.target.closest("[data-cell]");

addEventListener("click", (e) => {
  const p = e.target.closest?.(".timetable .pick");
  if (p) return select(pick === p ? null : p);
  if (e.target.closest?.(".timetable [data-undo]")) {
    drawn.forEach(([value, colour, label], c) => {
      [c.nextElementSibling.value, c.style.backgroundColor, c.ariaLabel] = [value, colour, label];
    });
    drawn.clear();
    return dirty(false);
  }
  const cell = inGrid(e); // Space or Enter on a focused cell clicks it
  if (cell) paint(cell);
});
addEventListener("submit", (e) => e.target === grid() && dirty(false));

addEventListener("pointerdown", (e) => {
  const cell = inGrid(e);
  if (!cell || e.button !== 0) return;
  e.preventDefault(); // no text selection, no focus jump: focus() below
  start = cell;
  paint(cell);
  focus(cell);
});
addEventListener("pointermove", (e) => {
  if (!start) return;
  if (!(e.buttons & 1)) return stop(); // released outside the window
  // a touch pointer stays captured by the cell it started on: find the one under it
  const cell = document.elementFromPoint(e.clientX, e.clientY)?.closest("[data-cell]");
  if (!cell || !grid()?.contains(cell)) return;
  // paint every cell between the start and here (days and hours), so a fast pointer skips none
  const all = cells(), [a, b] = [all.indexOf(start), all.indexOf(cell)];
  const [d0, d1] = [Math.floor(a / 24), Math.floor(b / 24)].sort((x, y) => x - y);
  const [h0, h1] = [a % 24, b % 24].sort((x, y) => x - y);
  for (let d = d0; d <= d1; d++) for (let h = h0; h <= h1; h++) paint(all[d * 24 + h]);
});
const stop = () => (start = null);
addEventListener("pointerup", stop);
addEventListener("pointercancel", stop);

const STEP = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -24, ArrowDown: 24 };
addEventListener("keydown", (e) => {
  if (e.key === "Escape") return select(null);
  const all = cells(), i = all.indexOf(e.target), step = STEP[e.key];
  if (i < 0 || !step) return;
  const j = i + step;
  if (!all[j] || (Math.abs(step) === 1 && Math.floor(j / 24) !== Math.floor(i / 24))) return;
  e.preventDefault();
  focus(all[j]);
});

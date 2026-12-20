"""Every component in templates/components/, drawn from its examples (catalogue_examples.py) with
the real app.css, in ja or en, at desktop width or in a 768px frame (an iPad).

    uv run uvicorn --app-dir dev catalogue:app --port 8160
"""

from html import escape
from pathlib import Path
from collections.abc import Iterator
from typing import Any

import promoreel
from promoreel.i18n import t
from promoreel.pages import templates
from jinja2 import Undefined
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from catalogue_examples import EXAMPLES, Example, example

app = FastAPI()
app.mount(
    "/static", StaticFiles(directory=Path(promoreel.__file__).parent / "static"), name="static"
)

_CLASSES = """
<p><button>Primary</button> <button class="plain">Plain</button>
<button class="danger">Danger</button>
<button class="link">Link</button> <button disabled>Disabled</button></p>
<p><span class="num">¥1,800</span> <span class="quiet">quiet</span>
<span class="sr">sr (read aloud)</span>
<span class="nowrap">nowrap</span> <span class="hint">hint</span> <span class="tag">tag</span></p>
<label>Text <input type="text" value="Hanamaru">
<small class="hint">A hint under it.</small></label>
<label>Select <select><option>One</option><option>Two</option></select></label>
<label><input type="checkbox" checked> Checkbox <small class="hint">With a hint.</small></label>
"""


class _NamedUndefined(Undefined):
    """Raises when a name that was never given is printed, iterated or called; an inline `if`
    without `else` (an unnamed Undefined) stays quiet, as in production."""

    def _check(self) -> None:
        if self._undefined_name is not None:
            self._fail_with_undefined_error()

    def __str__(self) -> str:
        self._check()
        return super().__str__()

    def __iter__(self) -> Iterator[Any]:
        self._check()
        return super().__iter__()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self._check()
        return super().__call__(*args, **kwargs)


def render_example(ex: Example, locale: str) -> str:
    source = f'{{% import "components/{ex.component}.html" as c with context %}}' + ex.source

    def tr(text: str) -> str:
        return t(text, locale)

    base: dict[str, Any] = dict(
        t=tr, locale=locale, kept={}, error=None, path="/", session=None, media_url=str
    )
    ctx = base | ex.context
    return templates.env.overlay(undefined=_NamedUndefined).from_string(source).render(ctx)


def _page(lang: str, body: str, script: bool = True) -> HTMLResponse:
    """`script`: menu.js, which opens a panel marked to reopen; off on the index, where it would
    cover the page."""
    js = '<script src="/static/menu.js" defer></script>' if script else ""
    return HTMLResponse(
        f'<!doctype html><html lang="{lang}"><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width">'
        f'<link rel="stylesheet" href="/static/app.css">'
        f'{js}<body><main class="wide">{body}</main></body></html>'
    )


def _lang(lang: str) -> str:
    return lang if lang in ("ja", "en") else "ja"


@app.get("/", response_class=HTMLResponse)
def index(lang: str = "ja", w: str = "desktop") -> HTMLResponse:
    lang, w = _lang(lang), "768" if w == "768" else "desktop"
    nav = (
        " | ".join(f"<a href='/?lang={k}&w={w}'>{k}</a>" for k in ("ja", "en"))
        + " · "
        + " | ".join(f"<a href='/?lang={lang}&w={x}'>{x}</a>" for x in ("desktop", "768"))
    )
    parts = [f"<nav>{nav}</nav><h2>Classes</h2>{_CLASSES}"]
    last = ""
    for ex in EXAMPLES:
        id = f"{ex.component}/{ex.name}"
        if ex.component != last:
            last = ex.component
            parts.append(f"<h2>{escape(last)}</h2>")
        shown = (
            f'<iframe width="768" height="360" src="/{id}?lang={lang}"></iframe>'
            if w == "768"
            else render_example(ex, lang)
        )
        parts.append(f"<h3><code>{id}</code></h3><div>{shown}</div>")
    return _page(lang, "".join(parts), script=False)


@app.get("/{component}/{name}", response_class=HTMLResponse)
def one(component: str, name: str, lang: str = "ja") -> HTMLResponse:
    try:
        ex = example(f"{component}/{name}")
    except KeyError:
        raise HTTPException(404) from None
    return _page(_lang(lang), render_example(ex, _lang(lang)))

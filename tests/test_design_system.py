"""Checks that the code holds to DESIGN.md."""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "src/promoreel/static/app.css"


def _group(m: re.Match[str] | None) -> str:
    assert m, "pattern not found"
    return m.group(1)


def design_frontmatter() -> str:
    return _group(re.match(r"---\n(.*?)\n---", (ROOT / "DESIGN.md").read_text(), re.S))


def css_outside_root() -> str:
    css = re.sub(
        r"@media \(prefers-color-scheme: dark\) \{ :root \{[^}]*\} \}", "", CSS.read_text()
    )
    return re.sub(r":root \{[^}]*\}", "", css)


def _section(name: str) -> str:
    return _group(re.search(rf"^{name}:\n((?:  .*\n)+)", design_frontmatter() + "\n", re.M))


def _norm(v: str) -> str:
    return re.sub(r"(?<![\d.])0(?=\.)", "", v)


def test_root_tokens_equal_design_md():
    css = CSS.read_text()
    light = _group(re.search(r"^:root \{ (--fg:[^}]*)\}", css, re.M))
    dark = _group(re.search(r"prefers-color-scheme: dark\) \{ :root \{ ([^}]*)\}", css))
    for name, hex_ in re.findall(r'^  ([\w-]+): "(#\w+)"', _section("colors"), re.M):
        night = name.startswith("night-")
        want = f"--{name.removeprefix('night-')}: {hex_};"
        assert want in (dark if night else light), name


def test_css_font_sizes_are_on_the_scale():
    allowed = {"1em", "inherit"}
    for v in re.findall(r'fontSize: "([^"]+)"', design_frontmatter()):
        allowed |= {_norm(x) for x in v.split("–")}
    used = set(re.findall(r"font-size:\s*([^;}]+?)\s*[;}]", css_outside_root()))
    assert used <= allowed, used - allowed


def test_css_radii_are_on_the_scale():
    ok = {"0", "2px", "3px", "var(--radius)"}
    for v in re.findall(r"border-radius:\s*([^;}]+?)\s*[;}]", css_outside_root()):
        assert set(v.split()) <= ok, v


def test_css_colours_are_tokens():
    # the poster's black (#000) is the one literal colour
    used = set(re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)", css_outside_root()))
    assert used <= {"#000"}, used


sys.path.insert(0, str(ROOT / "dev"))  # as tests/test_demo.py does
from catalogue import render_example  # noqa: E402
from catalogue_examples import EXAMPLES, Example, example  # noqa: E402


def test_every_component_macro_has_an_example():
    for f in sorted((ROOT / "src/promoreel/templates/components").glob("*.html")):
        for macro in re.findall(r"{% macro (\w+)\(", f.read_text()):
            assert any(ex.component == f.stem and f"c.{macro}(" in ex.source for ex in EXAMPLES), (
                f"{f.stem}.{macro} has no example"
            )


@pytest.mark.parametrize("locale", ["ja", "en"])
def test_every_example_renders(locale: str):
    for ex in EXAMPLES:
        assert render_example(ex, locale).strip(), ex


def test_example_ids_are_unique():
    ids = [f"{ex.component}/{ex.name}" for ex in EXAMPLES]
    assert len(ids) == len(set(ids))
    assert example(ids[0]) is EXAMPLES[0]


def test_an_example_naming_an_undefined_name_fails():
    from catalogue_examples import Example

    with pytest.raises(Exception, match="nope"):
        render_example(Example("swatch", "bad", "{{ nope }}"), "en")
    render_example(Example("swatch", "ok", "{{ 'x' if nope }}"), "en")  # an inline if is fine


TEMPLATES = ROOT / "src/promoreel/templates"
# (file, the exact line) -> why that hand-written line is not a component's markup
_PASSKEY = '<p class="error" role="alert"></p>'
EXCEPTIONS: dict[tuple[str, str], str] = {
    **{
        (f"{n}.html", _PASSKEY): "the empty slot passkey.js fills"
        for n in ("login", "join", "link", "signup")
    },
    (
        "slot_settings.html",
        '{% for ip, last, tries in a.refused %}<p class="error">{{ t("Refused {ip} at {at} ({n} tries)").format(ip=ip, at=last.strftime("%Y-%m-%d %H:%M"), n=tries) }}{% if admin %} <form method="post" action="{{ net }}"><input type="hidden" name="network" value="{{ ip }}"><button>{{ t("Allow") }}</button></form>{% endif %}</p>{% endfor %}',  # noqa: E501
    ): "a refused address with its Allow form",
    (
        "op_review.html",
        '{%- if d.measured %}{% call td(k[3]) %}<b class="figure">{{ d.delivered_pct }}%</b>',
    ): "a sized value in a table cell, not a figure",
}


def template_source(name: str) -> str:
    """A template's text, by file stem."""
    return next(TEMPLATES.rglob(f"{name}.html")).read_text()


def scan(rel: str, text: str, patterns: tuple[str, ...]) -> list[str]:
    """Every `file:line` in one template's text matching a pattern, bar exception lines."""
    return [
        f"{rel}:{n}"
        for n, line in enumerate(text.splitlines(), 1)
        if (rel, line.strip()) not in EXCEPTIONS and any(re.search(p, line) for p in patterns)
    ]


def copies(*patterns: str) -> list[str]:
    """Every `file:line` outside components/ matching a pattern (and not an exception)."""
    found: list[str] = []
    for f in sorted(TEMPLATES.rglob("*.html")):
        rel = f.relative_to(TEMPLATES)
        if rel.parts[0] != "components":
            found += scan(str(rel), f.read_text(), patterns)
    return found


def test_an_exception_exempts_only_its_own_line():
    text = f'  {_PASSKEY}\n<p class="error">second</p>\n'
    assert scan("login.html", text, (r'class="error',)) == ["login.html:2"]


def test_a_cell_without_a_value_or_call_block_is_empty():
    ex = Example(
        "table",
        "empty",
        '{% set k = cols("A") %}'
        "{% call c.table(k) %}<tr>{{ c.td(k[0], none) }}"
        "{% call c.td(k[0]) %}x{% endcall %}</tr>{% endcall %}",
    )
    html = render_example(ex, "en")
    assert '<td data-label="A"></td>' in html
    assert '<td data-label="A">x</td>' in html


def test_a_cell_carries_its_columns_label():
    html = render_example(example("table/default"), "en")
    assert '<th scope="col" class="num">Total</th>' in html
    assert '<td class="num" data-label="Total">¥12,000</td>' in html


def test_a_column_label_is_escaped():
    ex = Example(
        "table",
        "esc",
        '{% set k = cols("A & <B>") %}'
        '{% call c.table(k) %}<tr>{{ c.td(k[0], "x") }}</tr>{% endcall %}',
    )
    assert 'data-label="A &amp; &lt;B&gt;"' in render_example(ex, "en")


def test_no_hand_written_tables():
    assert copies(r'<table class="results', r"data-label=") == []


def test_no_hand_written_messages():
    assert copies(r'class="notice', r'class="error') == []


def test_passkey_pages_keep_their_error_slot():
    for name in ("login", "join", "link", "signup"):
        assert '<p class="error" role="alert"></p>' in template_source(name)


def test_no_hand_written_parts_or_figures():
    assert copies(r'class="part', r'class="figure', r'class="figures') == []


def test_parts_on_a_page_have_unique_heading_ids():
    html = render_example(example("part/two-on-a-page"), "en")
    for id in ("money-advertiser", "money-owner"):
        assert html.count(f'id="{id}"') == 1 and html.count(f'aria-labelledby="{id}"') == 1


def test_no_local_date_macros():
    assert copies(r"{% macro (day|wday|md|days)\(") == []

"""ヘルプ names the app's own buttons and labels (<kbd>), so a renamed one fails here rather than
leaving the help pointing at a button that isn't there."""

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

from promoreel.i18n import JA
from promoreel.pages import _CHAPTERS

HELP = Path(__file__).parent.parent / "src/promoreel/templates/help"
# the ad editor's own labels (Cuelay's English, translated in design/src/ja.ts),
# which the 広告 chapter names
EDITOR = dict(
    (m[2], m[4])
    for m in re.finditer(
        r"""^\s*(['"])(.*?)\1:\s*(['"])(.*?)\3,""",
        (HELP.parent.parent.parent.parent / "design/src/ja.ts").read_text(),
        re.M,
    )
)


def _pattern(label: str) -> re.Pattern[str]:
    """A label as the help writes it: "…" stands for a value the screen fills in."""
    return re.compile("".join(".+" if p == "…" else re.escape(p) for p in re.split("(…)", label)))


def _ui(texts: set[str], label: str, part: bool = False) -> bool:
    """On a screen: the whole of a label, or part of a message (`part`)."""
    shown = {re.sub(r"\{[a-z_]+\}", "…", s) for s in texts}  # "{amount} を振込" → "… を振込"
    if label in shown:
        return True
    match = _pattern(label).search if part else _pattern(label).fullmatch
    return any(match(s) for s in shown)


@pytest.mark.parametrize("page", sorted(HELP.glob("*.html")), ids=lambda p: p.name)
def test_every_label_the_help_names_is_on_a_screen(page: Path) -> None:
    ja = page.name.endswith(".ja.html")
    texts = set(JA.values() if ja else JA.keys()) | set(EDITOR.values() if ja else EDITOR.keys())
    labels = set(re.findall(r"<kbd>(.*?)</kbd>", page.read_text()))
    assert labels
    assert sorted(x for x in labels if not _ui(texts, x)) == []
    # a message quoted in 困ったとき is one the app says
    quote = r"<b>「(.*?)」</b>" if page.name.endswith(".ja.html") else r'<b>"(.*?)"</b>'
    quoted = re.findall(quote, page.read_text())
    assert sorted(q for q in quoted if not _ui(texts, q, part=True)) == []


@pytest.mark.parametrize("side", ["owner", "advertiser", "operator"])
def test_both_languages_have_the_same_chapters(side: str) -> None:
    def chapters(lang: str) -> list[str]:
        return re.findall(r'<section id="([a-z]+)">', (HELP / f"{side}.{lang}.html").read_text())

    assert chapters("ja") and chapters("ja") == chapters("en")
    # every screen opens at a chapter that is there
    assert {c for _, c in _CHAPTERS[side]} <= set(chapters("ja"))


def test_no_string_is_translated_twice() -> None:
    """A repeated key in JA silently keeps the last translation."""
    tree = ast.parse((HELP.parent.parent / "i18n.py").read_text())
    keys = [k.value for n in ast.walk(tree) if isinstance(n, ast.Dict)
            for k in n.keys if isinstance(k, ast.Constant)]  # fmt: skip
    assert sorted(k for k, n in Counter(keys).items() if n > 1) == []


RETAIL_EN = re.compile(r"\b(brands?|retailers?|stores?|shoppers?|shops?)\b", re.I)
RETAIL_JA = re.compile(r"ブランド|小売|店舗|店内|お店|買い物客|運営(?!者|スタッフ)")


@pytest.mark.parametrize("page", sorted(HELP.glob("*.html")), ids=lambda p: p.name)
def test_help_has_no_retail_words(page: Path) -> None:
    text = re.sub(r"<[^>]+>|\{[{%].*?[%}]\}", " ", page.read_text())  # words, not tags or links
    pattern = RETAIL_JA if page.name.endswith(".ja.html") else RETAIL_EN
    assert pattern.findall(text) == []

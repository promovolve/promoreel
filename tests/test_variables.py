from promoreel.variables import defaults, used


def test_used_finds_names_in_text_marquee_and_cards() -> None:
    c = {
        "layers": [
            {"id": "a", "content": {"kind": "text", "text": "Now {price}"}},
            {"id": "b", "content": {"kind": "marquee", "text": "{until} {price}"}},
            {
                "id": "c",
                "content": {
                    "kind": "card",
                    "question": "Like {Brand_1}?",
                    "choices": ["Yes", "{ 1x }"],
                },
            },
        ]
    }
    assert used(c) == ["Brand_1", "price", "until"]
    assert used("nope") == []


def test_defaults_reads_string_vars_only() -> None:
    assert defaults('{"vars":{"price":"¥198","n":3}}') == {"price": "¥198"}
    assert defaults("nope") == {}
    assert defaults("[1]") == {}


def test_japanese_names() -> None:
    c = {"layers": [{"content": {"kind": "text", "text": "{お知らせ}・{menu_1}・{今日の献立}"}}]}
    assert used(c) == ["menu_1", "お知らせ", "今日の献立"]


def test_not_names() -> None:
    c = {"layers": [{"content": {"kind": "text", "text": "{1日} {お 知らせ} {} {a-b}"}}]}
    assert used(c) == []

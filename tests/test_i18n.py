import re
import re
from pathlib import Path
from uuid import uuid4

from promoreel.accounts import Org, User, refusal
from promoreel.i18n import JA, pick_locale
from promoreel.routes_ads import DESIGN_STRINGS, OWNER_STRINGS

SRC = Path(__file__).parent.parent / "src" / "promoreel"
# t("…") in templates and code (ApiError(…, t("…")) included); AccountError, IoError,
# BookingError, MoneyError and the others below ("…") in code
T = re.compile(r"""\bt\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
ACCOUNT_ERROR = re.compile(
    r"(?:AccountError|IoError|BookingError|MoneyError"
    r'|SettlementError|PlaylistError|DaypartError|NetworkError|ScheduleError|SiteError)\(\s*"((?:[^"\\]|\\.)*)"'
)


def _strings() -> set[str]:
    found: set[str] = set()
    for path in [*SRC.glob("templates/**/*.html"), *SRC.glob("*.py")]:
        text = path.read_text()
        found |= {a or b for a, b in T.findall(text)}
        found |= set(ACCOUNT_ERROR.findall(text))
    user = User(uuid4(), "a@example.com", "A", False)
    for status in ("pending", "closed"):
        org = Org(uuid4(), "Org", "advertiser", status, "")
        found.add(refusal(user, org, "admin") or "")
    found.add(refusal(user, None, None) or "")
    found |= {*DESIGN_STRINGS.values(), *OWNER_STRINGS.values()}  # the plugin's, through t()
    return found


def test_every_string_has_japanese() -> None:
    strings = _strings()
    assert "Sign in" in strings  # the scan sees the templates
    assert sorted(strings - JA.keys()) == []


def test_japanese_terms() -> None:
    assert not any("同時再生数" in v for v in JA.values())
    assert JA["Book a slot"] == "配信面を予約" and JA["Slot"] == "配信面"
    assert JA["At least {n} plays an hour"] == "1時間に最低{n}回"
    assert not [v for v in JA.values() if "枠" in v.replace("満枠", "")]  # advertisers, not 枠
    assert not [v for v in JA.values() if re.search(r"(?<![A-Za-z])IO(?![A-Za-z])", v)]  # 広告掲載申込


def test_no_shukko() -> None:
    """The IO is a 広告掲載申込 and the draft a 申込書, in every string and Japanese help page."""
    help_ja = Path(__file__).parent.parent / "src/promoreel/templates/help"
    texts = [*JA.values(), *(p.read_text() for p in help_ja.glob("*.ja.html"))]
    assert not [x for x in texts if "出稿" in x or "下書き" in x]
    assert JA["IO"] == "広告掲載申込" and JA["IOs"] == "掲載申込"
    assert JA["Insertion orders"] == "広告掲載申込一覧" and JA["Draft"] == "申込書"
    assert (JA["Waiting for an answer"], JA["Accepted"], JA["Declined"]) == (
        "承認待ち", "承認済み", "却下",
    )  # fmt: skip


def test_pick_locale() -> None:
    assert pick_locale(None, "en-US,en;q=0.9,ja;q=0.8") == "en"
    assert pick_locale(None, "ja,en;q=0.5") == "ja"
    assert pick_locale("en", "ja") == "en"
    assert pick_locale(None, None) == "ja"
    assert pick_locale("fr", "fr,en") == "en"


def test_no_entry_says_shinsa_machi() -> None:
    assert not [k for k, v in JA.items() if "審査待ち" in v]


def test_no_money_word_means_two_things() -> None:
    ja = JA
    assert ja["Still to air"] == "放映待ち" and "解放" not in "".join(ja.values())


def test_side_labels() -> None:
    from promoreel.pages import SIDE_LABELS

    assert {k: JA[v] for k, v in SIDE_LABELS.items()} == {
        "advertiser": "広告主", "owner": "オーナー", "operator": "運営者"}  # fmt: skip
    assert "Brand" not in JA and "Retailer" not in JA


RETAIL_EN = re.compile(r"\b(brands?|retailers?|stores?|shoppers?)\b", re.I)
RETAIL_JA = re.compile(r"ブランド|小売|店舗|店内|お店|買い物客|運営(?!者|スタッフ)")


def test_no_retail_words() -> None:
    keys = [s for s in _strings() if RETAIL_EN.search(re.sub(r"\{[a-z_]+\}", "", s))]
    assert sorted(keys) == []
    assert sorted(v for v in JA.values() if RETAIL_JA.search(v)) == []


def test_the_default_has_a_proper_name() -> None:
    """The default that runs when nothing else is set: 通常, never the casual いつもの."""
    assert not [k for k, v in JA.items() if "いつもの" in v]
    assert JA["Your usual ad"] == "通常放映の広告" and JA["Usual ad"] == "通常放映"


def test_an_applications_number_is_called_申込番号() -> None:
    assert JA["Number"] == "申込番号" and JA["No. {number}"] == "申込番号 {number}"

import pytest

from promoreel import install
from promoreel.money import BAD_AMOUNT, amount, mdw, parse_amount


def test_parse_yen() -> None:
    assert (
        parse_amount("¥1,200") == 1200
        and parse_amount("1,200円") == 1200
        and parse_amount(" 1200 ") == 1200
    )
    assert parse_amount("１，２００") == 1200 and parse_amount("￥１２００円") == 1200
    assert parse_amount("999,999,999,999") == 999_999_999_999
    assert parse_amount("") is None and parse_amount("  ") is None
    for bad in ("0", "-5", "1.5", "abc", "1234567890123", "1,000,000,000,000", "١٢", "$5"):
        with pytest.raises(ValueError, match=BAD_AMOUNT):
            parse_amount(bad)


def test_yen_uses_a_real_minus() -> None:
    assert amount(1200) == "¥1,200" and amount(-5600) == "−¥5,600"


def test_dollars_are_typed_and_shown_with_cents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "CURRENCY", "USD")
    assert amount(123456) == "$1,234.56" and amount(5) == "$0.05" and amount(-1250) == "−$12.50"
    assert parse_amount("$12.50") == 1250 and parse_amount("1,234.56") == 123456
    assert parse_amount("12") == 1200 and parse_amount("12.5") == 1250
    assert parse_amount("9,999,999,999.99") == 999_999_999_999
    for bad in ("12.505", "0", "0.00", "¥12", "12円", "1,23.00", "10,000,000,000"):
        with pytest.raises(ValueError, match=BAD_AMOUNT):
            parse_amount(bad)


def test_a_huge_number_is_refused_in_plain_words() -> None:
    with pytest.raises(ValueError, match=BAD_AMOUNT):
        parse_amount("1" * 5000)


def test_won_has_no_subunit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "CURRENCY", "KRW")
    assert amount(5000) == "₩5,000" and parse_amount("₩5,000") == 5000
    with pytest.raises(ValueError, match=BAD_AMOUNT):
        parse_amount("5000.5")


def test_dates_are_read_in_the_installations_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from promoreel.pages import templates  # noqa: PLC0415

    at = datetime(2026, 12, 17, 3, tzinfo=UTC)  # 12:00 in Tokyo, 22:00 the day before in New York
    assert mdw(at) == "12/17（木）"
    monkeypatch.setattr(install, "TIMEZONE", "America/New_York")
    assert mdw(at) == "12/16（水）"
    assert templates.env.filters["local"](at).strftime("%m/%d %H:%M") == "12/16 22:00"

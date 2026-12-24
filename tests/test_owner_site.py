"""dev/owner.py, the demo member site: each phone is its own member."""

import sys
import urllib.error
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "dev"))

import owner  # noqa: E402

COUPON = {
    "offer": {"title": "10% off Pocky", "code": "POCKY10"},
    "destination": "https://advertiser.example/pocky",
    "coupon": {"code": "POCKY10-7K3F9Q", "until": "2026-12-15T10:21:04.512+00:00"},
}
SURVEY = COUPON | {
    "coupon": None,
    "questions": [{"card": "q1", "text": "How often?", "choices": ["Weekly", "Rarely"]}],
}
Calls = list[tuple[str, dict[str, Any] | None]]


class Promoreel:
    """Answers every call with `reply`, and keeps what was sent."""

    def __init__(self) -> None:
        self.reply: tuple[int, Any] = (200, COUPON)
        self.calls: Calls = []

    def __call__(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        self.calls.append((path, body))
        return self.reply

    def members(self) -> list[str]:
        return [body["member"] for _, body in self.calls if body and "member" in body]


@pytest.fixture
def promoreel(monkeypatch: pytest.MonkeyPatch) -> Promoreel:
    p = Promoreel()
    monkeypatch.setattr(owner, "_promoreel", p)
    return p


def phone(lang: str = "en") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=owner.app),
        base_url="https://mart.example",
        headers={"Accept-Language": lang},
    )


@pytest.fixture
async def visitor() -> AsyncIterator[httpx.AsyncClient]:
    async with phone() as p:
        yield p


async def test_each_phone_is_its_own_member_and_stays_it(
    promoreel: Promoreel, visitor: httpx.AsyncClient
):
    async with phone() as other:
        await visitor.get("/scan?scan=a")
        await visitor.get("/scan?scan=b")
        await other.get("/scan?scan=c")
    first, again, second = promoreel.members()
    assert first == again != second
    assert 1 <= len(first) <= 128


async def test_a_survey_is_answered_as_the_phone_that_scanned(
    promoreel: Promoreel, visitor: httpx.AsyncClient
):
    promoreel.reply = (200, SURVEY)
    asked = await visitor.get("/scan?scan=a")
    assert "How often?" in asked.text and "POCKY10-7K3F9Q" not in asked.text
    promoreel.reply = (200, COUPON | {"questions": []})
    got = await visitor.post("/answer", data={"scan": "a", "q1": "2"})
    assert "POCKY10-7K3F9Q" in got.text
    path, body = promoreel.calls[-1]
    assert path == "/owner/v1/scans/a/answers"
    assert body == {"member": promoreel.members()[0], "answers": {"q1": "2"}}


@pytest.mark.parametrize("status", [404, 409, 410])
async def test_an_old_or_shared_link_says_to_scan_again(promoreel: Promoreel, status: int):
    promoreel.reply = (status, {"error": "No such scan."})
    async with phone("en-US") as en, phone("ja-JP") as ja:
        assert "Scan the code on the screen again" in (await en.get("/scan?scan=a")).text
        assert "もう一度" in (await ja.get("/scan?scan=a")).text


async def test_promoreel_not_answering_is_said_on_the_page(
    monkeypatch: pytest.MonkeyPatch, visitor: httpx.AsyncClient
):
    def refuse(*_: object, **__: object) -> None:
        raise urllib.error.URLError("refused")

    monkeypatch.setenv("PROMOREEL_URL", "http://promoreel.example")
    monkeypatch.setenv("OWNER_KEY", "k")
    monkeypatch.setattr(owner.urllib.request, "urlopen", refuse)
    r = await visitor.get("/scan?scan=a")
    assert r.status_code == 200 and "Try again" in r.text


async def test_the_till_says_what_promoreel_counted(
    promoreel: Promoreel, visitor: httpx.AsyncClient
):
    promoreel.reply = (200, {"code": "X", "result": "used_before"})
    r = await visitor.post("/till", data={"code": "X", "amount": "480"})
    assert "Used before" in r.text and len(promoreel.calls) == 1  # refused: no use to report
    usable = {"result": "usable", "results": [{"code": "X", "result": "counted"}]}  # both calls
    promoreel.reply = (200, usable)
    r = await visitor.post("/till", data={"code": "X", "amount": "480"})
    assert "Counted" in r.text
    assert [path for path, _ in promoreel.calls[1:]] == [
        "/owner/v1/coupons/check", "/owner/v1/coupons/used",
    ]  # fmt: skip
    _, body = promoreel.calls[-1]
    assert body and body["uses"][0]["amount"] == 480


async def test_the_front_page_answers_the_health_check(visitor: httpx.AsyncClient):
    assert (await visitor.get("/")).status_code == 200

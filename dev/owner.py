"""A stand-in for an owner's member site, for demos: a phone that scans is a member of its own,
known by a cookie, with no login. A scan lands on GET /scan?scan=<id>; this server claims it from
Promoreel with the owner's key (server to server, so the key never reaches the phone) and shows
the coupon it would issue. A survey booking's claim asks its questions first; the answers, posted
to Promoreel, issue the coupon. ?signed_out=1 stands in for someone who doesn't log in: no coupon,
a link to a stub login page and to the advertiser.
"Use at the till" stands in for the till: this server reports the coupon's use.

    PROMOREEL_URL=http://127.0.0.1:8141 OWNER_KEY=<key from `integration`> \\
        uv run uvicorn --app-dir dev owner:app --host 0.0.0.0 --port 8142
"""

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from promoreel.i18n import pick_locale

app = FastAPI(title="Test mart", docs_url=None, redoc_url=None, openapi_url=None)
MEMBER = "member"  # the cookie
JA = {
    "Test mart": "テストマート",
    "A demo shop: its coupons can't be used in a real one.": (
        "デモ用のお店です。クーポンは実際のお店では使えません。"
    ),
    "Scan the QR code on the screen to get a coupon.": (
        "スクリーンのQRコードを読み取ると、クーポンがもらえます。"
    ),
    "See the product →": "商品を見る →",
    "This code can't be used any more. Scan the code on the screen again.": (
        "このコードは使えなくなりました。スクリーンのQRコードをもう一度読み取ってください。"
    ),
    "The shop can't be reached right now. Try again in a minute.": (
        "ただいまつながりません。少し待ってから、もう一度お試しください。"
    ),
    "Answer to get the coupon:": "質問に答えるとクーポンがもらえます。",
    "Answer and get the coupon": "答えてクーポンをもらう",
    "Your coupon:": "クーポン",
    "Valid until": "有効期限",
    "Amount": "お会計の金額",
    "Use at the till": "レジで使う",
    "Thanks for scanning.": "読み取りありがとうございます。",
    "Log in to get this offer.": "ログインするとクーポンがもらえます。",
    "Log in or sign up →": "ログイン・会員登録 →",
    "Log in": "ログイン",
    "This page stands in for the shop's own login. After logging in, scan the QR code again.": (
        "お店のログインページの代わりです。ログインしたら、QRコードをもう一度読み取ってください。"
    ),
    "← Back": "← 戻る",
    # what Promoreel says of a coupon's use
    "Counted": "利用済みにしました",
    "Already counted": "記録済みです",
    "Used before": "すでに使われています",
    "Expired": "有効期限が切れています",
    "Unknown": "このクーポンは見つかりません",
    "Bad": "金額を確認してください",
}
T = Callable[[str], str]


def _t(request: Request) -> T:
    """The page's words, in the phone's language."""
    ja = pick_locale(None, request.headers.get("accept-language")) == "ja"
    return lambda s: JA.get(s, s) if ja else s


def _promoreel(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    req = urllib.request.Request(
        os.environ["PROMOREEL_URL"].rstrip("/") + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['OWNER_KEY']}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {"error": f"Promoreel answered {e.code}."}
    except OSError:  # refused, or no answer in time
        return 503, {"error": "The shop can't be reached right now. Try again in a minute."}


def _page(t: T, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{t('Test mart')}</title>"
        "<style>body{font:18px system-ui,sans-serif;margin:2rem;max-width:30rem}"
        ".coupon{border:2px dashed #e60;border-radius:8px;padding:1rem;margin:1rem 0}"
        ".code{font:bold 1.4rem ui-monospace,monospace;letter-spacing:.05em}"
        "input,button{font:inherit;padding:.3rem .6rem}.result{font-size:2rem;font-weight:bold}"
        "a{color:#06c}footer{margin-top:3rem;font-size:.8rem;color:#666}</style>"
        f"<h1>{t('Test mart')}</h1>{body}"
        f"<footer>{t("A demo shop: its coupons can't be used in a real one.")}</footer>"
    )


def _advertiser(t: T, url: str) -> str:
    return f"<p><a href='{escape(url)}'>{t('See the product →')}</a></p>"


# Code 128: each value's bar and space widths, in modules; 104 starts code set B, 106 stops.
_C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 "
    "122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 "
    "321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 112313 132113 132311 "
    "211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 231131 213113 "
    "213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 "
    "121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 "
    "241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 "
    "412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 "
    "211214 211232 2331112"
).split()


def _barcode(code: str) -> str:
    """The code as a Code 128 (set B) barcode, which most till scanners read."""
    if not all(" " <= ch <= "~" for ch in code):
        return ""
    values = [104, *(ord(ch) - 32 for ch in code)]
    values += [(values[0] + sum(i * v for i, v in enumerate(values))) % 103, 106]  # start weighs 1
    x, bars = 10, list[str]()  # 10 modules of quiet zone each side
    for v in values:
        for n, w in enumerate(map(int, _C128[v])):
            if n % 2 == 0:
                bars.append(f"<rect x={x} width={w} height=50 />")
            x += w
    return (
        f"<svg role=img aria-label='{escape(code)}' viewBox='0 0 {x + 10} 50' "
        f"style='width:100%;height:5rem;background:#fff'>{''.join(bars)}</svg>"
    )


def _member(request: Request) -> str:
    """One token per phone, the same on every scan and naming nobody: Promoreel keys it per
    booking, so its later scans of an ad get the coupon it has, not another."""
    return request.cookies.get(MEMBER) or secrets.token_urlsafe(24)


def _keep(page: HTMLResponse, request: Request, member: str) -> HTMLResponse:
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    page.set_cookie(MEMBER, member, max_age=365 * 86400, httponly=True, secure=https)
    return page


def _refused(t: T, status: int, r: Any) -> HTMLResponse | None:
    if status in (404, 409, 410):  # an old link, or one another phone already used
        return _page(
            t,
            f"<p>{t("This code can't be used any more. Scan the code on the screen again.")}</p>",
        )
    if status != 200:
        return _page(t, f"<p>{escape(t(str(r.get('error'))))}</p>")
    return None


def _questions(t: T, scan: str, questions: list[dict[str, Any]], error: str = "") -> HTMLResponse:
    """A survey booking's questions; answering earns the coupon."""
    asked = "".join(
        f"<fieldset><legend>{escape(q['text'])}</legend>"
        + "".join(
            f"<p><label><input type=radio name='{escape(q['card'])}' value={n} required> "
            f"{escape(choice)}</label></p>"
            for n, choice in enumerate(q["choices"], 1)
        )
        + "</fieldset>"
        for q in questions
    )
    said = f"<p><b>{escape(error)}</b></p>" if error else ""
    return _page(
        t,
        f"<p>{t('Answer to get the coupon:')}</p>"
        + said
        + f"<form method=post action=/answer><input type=hidden name=scan value='{escape(scan)}'>"
        + asked
        + f"<p><button>{t('Answer and get the coupon')}</button></p></form>",
    )


def _coupon_page(t: T, r: dict[str, Any]) -> HTMLResponse:
    offer, c = r["offer"], r.get("coupon")
    till = (
        _barcode(c["code"]) + f"<p class=code>{escape(c['code'])}</p>"
        f"<p>{t('Valid until')} {datetime.fromisoformat(c['until']).astimezone().date()}</p>"
        "<form method=post action=/till>"
        f"<input type=hidden name=code value='{escape(c['code'])}'>"
        f"<p><label>{t('Amount')} <input name=amount type=number min=0 value=480></label></p>"
        f"<button>{t('Use at the till')}</button></form>"
        if c
        else ""
    )
    coupon = (
        f"<div class=coupon><p>{t('Your coupon:')}</p><p><b>{escape(offer['title'])}</b></p>"
        + till
        + "</div>"
        if offer
        else f"<p>{t('Thanks for scanning.')}</p>"
    )
    return _page(t, coupon + _advertiser(t, r["destination"]))


@app.get("/")
def front(request: Request) -> HTMLResponse:
    """Also what a load balancer's health check asks for."""
    t = _t(request)
    return _page(t, f"<p>{t('Scan the QR code on the screen to get a coupon.')}</p>")


@app.get("/scan")
def scan(request: Request, scan: str, signed_out: bool = False) -> HTMLResponse:
    t = _t(request)
    path = f"/owner/v1/scans/{urllib.parse.quote(scan, safe='')}"
    if signed_out:
        status, r = _promoreel("GET", path)
        if refused := _refused(t, status, r):
            return refused
        return _page(
            t,
            f"<p>{t('Log in to get this offer.')}</p>"
            f"<p><a href=/login>{t('Log in or sign up →')}</a></p>"
            + _advertiser(t, r["destination"]),
        )
    member = _member(request)
    status, r = _promoreel("POST", f"{path}/member", {"member": member})
    if refused := _refused(t, status, r):
        return refused
    page = _questions(t, scan, r["questions"]) if r.get("questions") else _coupon_page(t, r)
    return _keep(page, request, member)


@app.post("/answer")
async def answer(request: Request) -> HTMLResponse:
    """The member answered: send the answers to Promoreel, which issues the coupon for them."""
    t, member = _t(request), _member(request)
    form = dict(urllib.parse.parse_qsl((await request.body()).decode()))
    scan = form.pop("scan", "")
    path = f"/owner/v1/scans/{urllib.parse.quote(scan, safe='')}"
    status, r = _promoreel("POST", f"{path}/answers", {"member": member, "answers": form})
    if status == 400:  # show the questions again, with Promoreel's reason
        _, claimed = _promoreel("POST", f"{path}/member", {"member": member})
        return _questions(t, scan, claimed.get("questions") or [], str(r.get("error")))
    return _refused(t, status, r) or _coupon_page(t, r)


@app.get("/login")
def login(request: Request) -> HTMLResponse:
    t = _t(request)
    said = (
        "This page stands in for the shop's own login. After logging in, scan the QR code again."
    )
    return _page(t, f"<h2>{t('Log in')}</h2><p>{t(said)}</p>")


@app.post("/till")
async def till(request: Request) -> HTMLResponse:
    """The till asks whether the coupon is good and, if it is, takes it and reports its use, as
    an owner's server would."""
    t = _t(request)
    form = urllib.parse.parse_qs((await request.body()).decode())
    code, amount = form.get("code", [""])[0], form.get("amount", [""])[0]
    use: dict[str, Any] = {"code": code, "at": datetime.now(UTC).isoformat()}
    if amount.strip():
        use["amount"] = int(amount) if amount.strip().isdecimal() else amount
    status, r = _promoreel("POST", "/owner/v1/coupons/check", {"code": code})
    said = r["result"] if status == 200 else r.get("error")
    if said == "usable":
        status, r = _promoreel("POST", "/owner/v1/coupons/used", {"uses": [use]})
        said = r["results"][0]["result"] if status == 200 else r.get("error")
    if status == 200:
        said = str(said).replace("_", " ").capitalize()
    return _page(
        t,
        f"<p>{escape(code)}</p><p class=result>{escape(t(str(said)))}</p>"
        f"<p><a href='javascript:history.back()'>{t('← Back')}</a></p>",
    )

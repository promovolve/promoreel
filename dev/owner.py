"""A stand-in for an owner's site, for milestone 3's phone test, where 太郎 is always logged in.
A scan lands on GET /scan?scan=<id>; this server claims it from Promoreel with the owner's key
(server to server, so the key never reaches the phone) and shows the coupon it would issue.
?signed_out=1 stands in for someone who doesn't log in: no coupon, a link to a stub login page
and to the advertiser. A survey booking's claim asks its questions first; 太郎's answers, posted to
Promoreel, issue the coupon.
"Use at the till" stands in for the till (milestone 4): this server reports the coupon's use.

    PROMOREEL_URL=http://127.0.0.1:8141 OWNER_KEY=<key from `integration`> \\
        uv run uvicorn --app-dir dev owner:app --host 0.0.0.0 --port 8142
"""

import hashlib
import hmac
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from html import escape
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Test mart")
_SECRET = secrets.token_bytes(32)  # 太郎's tokens, for this run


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


def _page(body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'><title>Test mart</title>"
        "<style>body{font:18px system-ui,sans-serif;margin:2rem;max-width:30rem}"
        ".coupon{border:2px dashed #e60;border-radius:8px;padding:1rem;margin:1rem 0}"
        ".code{font:bold 1.4rem ui-monospace,monospace;letter-spacing:.05em}"
        "input,button{font:inherit;padding:.3rem .6rem}.result{font-size:2rem;font-weight:bold}"
        "a{color:#06c}</style>" + body
    )


def _advertiser(url: str) -> str:
    return f"<p><a href='{escape(url)}'>See the product →</a></p>"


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


def _taro() -> str:
    """One token per member, the same on every scan and never 太郎's id: Promoreel keys it per
    booking, so his later scans of an ad get the coupon he has, not another."""
    return hmac.new(_SECRET, b"taro", hashlib.sha256).hexdigest()[:32]


def _refused(status: int, r: Any) -> HTMLResponse | None:
    if status == 409:
        return _page("<p>Already added.</p>")
    if status == 410:
        return _page("<p>This code has expired.</p>")
    if status != 200:
        return _page(f"<p>{escape(str(r.get('error')))}</p>")
    return None


def _questions(scan: str, questions: list[dict[str, Any]], error: str = "") -> HTMLResponse:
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
        "<h1>太郎さん</h1><p>Answer to get the coupon:</p>"
        + said
        + f"<form method=post action=/answer><input type=hidden name=scan value='{escape(scan)}'>"
        + asked
        + "<p><button>Answer and get the coupon</button></p></form>"
    )


def _coupon_page(r: dict[str, Any]) -> HTMLResponse:
    offer, c = r["offer"], r.get("coupon")
    till = (
        _barcode(c["code"]) + f"<p class=code>{escape(c['code'])}</p>"
        f"<p>valid until {datetime.fromisoformat(c['until']).astimezone().date()}</p>"
        "<form method=post action=/till>"
        f"<input type=hidden name=code value='{escape(c['code'])}'>"
        "<p><label>Amount ¥ <input name=amount type=number min=0 value=480></label></p>"
        "<button>Use at the till</button></form>"
        if c
        else ""
    )
    coupon = (
        f"<div class=coupon><p>Added to your coupons:</p><p><b>{escape(offer['title'])}</b></p>"
        + till
        + "</div>"
        if offer
        else "<p>Thanks for scanning.</p>"
    )
    return _page("<h1>太郎さん</h1>" + coupon + _advertiser(r["destination"]))


@app.get("/scan")
def scan(scan: str, signed_out: bool = False) -> HTMLResponse:
    path = f"/owner/scans/{urllib.parse.quote(scan, safe='')}"
    if signed_out:
        status, r = _promoreel("GET", path)
        if status != 200:
            return _page(f"<p>{escape(str(r.get('error')))}</p>")
        return _page(
            "<p>Log in to get this offer.</p><p><a href=/login>Log in or sign up →</a></p>"
            + _advertiser(r["destination"])
        )
    status, r = _promoreel("POST", f"{path}/member", {"member": _taro()})
    if refused := _refused(status, r):
        return refused
    if r.get("questions"):
        return _questions(scan, r["questions"])
    return _coupon_page(r)


@app.post("/answer")
async def answer(request: Request) -> HTMLResponse:
    """The member answered: send the answers to Promoreel, which issues the coupon for them."""
    form = dict(urllib.parse.parse_qsl((await request.body()).decode()))
    scan = form.pop("scan", "")
    path = f"/owner/scans/{urllib.parse.quote(scan, safe='')}/answers"
    status, r = _promoreel("POST", path, {"member": _taro(), "answers": form})
    if status == 400:  # show the questions again, with Promoreel's reason
        _, claimed = _promoreel(
            "POST",
            f"/owner/scans/{urllib.parse.quote(scan, safe='')}/member",
            {"member": _taro()},
        )
        return _questions(scan, claimed.get("questions") or [], str(r.get("error")))
    if refused := _refused(status, r):
        return refused
    return _coupon_page(r)


@app.get("/login")
def login() -> HTMLResponse:
    return _page(
        "<h1>Log in</h1><p>This page stands in for Test mart's own login and sign-up. After "
        "logging in, scan the screen's QR code again.</p>"
    )


@app.post("/till")
async def till(request: Request) -> HTMLResponse:
    """The till took the coupon: report its use to Promoreel, as an owner's server would."""
    form = urllib.parse.parse_qs((await request.body()).decode())
    code, amount = form.get("code", [""])[0], form.get("amount", [""])[0]
    use: dict[str, Any] = {"code": code, "at": datetime.now(UTC).isoformat()}
    if amount.strip():
        use["amount"] = int(amount) if amount.strip().isdigit() else amount
    status, r = _promoreel("POST", "/owner/coupons/used", {"uses": [use]})
    said = r["results"][0]["result"] if status == 200 else r.get("error")
    return _page(
        f"<p>{escape(code)}</p><p class=result>{escape(str(said))}</p>"
        "<p><a href='javascript:history.back()'>← Back</a></p>"
    )

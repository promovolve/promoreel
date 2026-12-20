"""The first-run page (the site's name, the first operator, the currency and the timezone) and
サイト, where the operator changes the name and the logo."""

import asyncio
import contextlib
import hashlib
import hmac
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import HTTP
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from promoreel import assets, install, playlist
from promoreel.i18n import t
from promoreel.pages import form, locale_of, render, require_operator, same_origin
from promoreel.routes_ads import TooLargeError, read_capped

OPEN = ("/setup", "/static/", "/lang/", "/link/", "/passkey/register/", "/ready", "/alive")


LOGO_EXTS = ("png", "jpg", "jpeg", "webp", "svg")
BAD_LOGO = "A logo is a PNG, JPEG, WebP or SVG file."
BAD_CODE = "That setup code isn't right."


def file_form(body: bytes, content_type: str) -> dict[str, str | tuple[str, bytes]]:
    """A multipart/form-data body: each name's first value, a file as (its name, its bytes)."""
    msg = BytesParser(EmailMessage, policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body
    )
    fields: dict[str, str | tuple[str, bytes]] = {}
    for part in msg.iter_parts() if msg.is_multipart() else ():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or name in fields:
            continue
        data = part.get_payload(decode=True)
        data = data if isinstance(data, bytes) else b""
        filename = part.get_filename()
        fields[name] = (filename, data) if filename is not None else data.decode(errors="replace")
    return fields


def _page(request: Request, f: dict[str, str], error: str = "", status: int = 200) -> Response:
    choices = {"currencies": install.CURRENCIES, "zones": install.ZONES}
    return render(request, "setup.html", status, f=f, error=error, **choices)


async def _done(request: Request) -> bool:
    """Set up, here or on another pod."""
    if install.CURRENCY:
        return True
    async with request.app.state.db().connection() as conn:
        return await install.load(conn)


def router() -> APIRouter:
    r = APIRouter()

    @r.get("/setup", response_class=HTMLResponse, response_model=None)
    async def setup_page(request: Request) -> Response:
        if await _done(request):
            return RedirectResponse("/login", 303)
        return _page(request, {"currency": "JPY", "timezone": "Asia/Tokyo"})

    @r.post("/setup", dependencies=[Depends(same_origin)], response_model=None)
    async def setup(request: Request) -> Response:
        if await _done(request):
            return RedirectResponse("/login", 303)
        f = await form(request)
        # only whoever can read the server's log or its settings makes the first operator
        code = f.pop("code", "").strip().encode()
        if not hmac.compare_digest(code, request.app.state.setup_token.encode()):
            return _page(request, f, t(BAD_CODE, locale_of(request)), 403)
        try:
            async with request.app.state.db().connection() as conn, conn.transaction():
                token = await install.setup(
                    conn,
                    f.get("email", ""),
                    f.get("currency", ""),
                    f.get("timezone", ""),
                    f.get("name", ""),
                )
        except install.SetUpAlreadyError:
            return RedirectResponse("/login", 303)
        except install.SetupError as e:
            return _page(request, f, t(str(e), locale_of(request)), 400)
        await _done(request)  # committed: this pod leaves the gate
        return RedirectResponse(f"/link/{token}", 303)

    async def site_page(
        request: Request, name: str, error: str = "", status: int = 200
    ) -> Response:
        async with request.app.state.db().connection() as conn:
            sample = await playlist.sample_ads(conn)
        return render(request, "op_site.html", status, typed=name, error=error, sample=sample)

    @r.get("/op/site", dependencies=[Depends(require_operator)], response_class=HTMLResponse)
    async def site(request: Request) -> Response:
        return await site_page(request, install.NAME)

    @r.post("/op/site/sample", dependencies=[Depends(require_operator), Depends(same_origin)])
    async def save_sample(request: Request) -> Response:
        body = (await request.body()).decode(errors="replace")
        ids: list[UUID] = []
        for k, v in parse_qsl(body):
            with contextlib.suppress(ValueError):
                if k == "ad":
                    ids.append(UUID(v))
        async with request.app.state.db().connection() as conn:
            await playlist.set_sample(conn, ids)
        return RedirectResponse("/op/site", 303)

    @r.post("/op/site", dependencies=[Depends(require_operator), Depends(same_origin)])
    async def save_site(request: Request) -> Response:
        locale = locale_of(request)
        try:
            body = await read_capped(request, assets.MAX_ASSET + 64 * 1024)  # and the form
        except TooLargeError:
            return await site_page(request, install.NAME, t(assets.TOO_BIG, locale), 400)
        f = file_form(body, request.headers.get("content-type", ""))
        name, logo = f.get("name", ""), f.get("logo")
        name = name if isinstance(name, str) else ""
        path = None
        try:
            if isinstance(logo, tuple) and logo[0]:
                ext = logo[0].rsplit(".", 1)[-1].lower()
                if ext not in LOGO_EXTS:
                    raise assets.AssetError(BAD_LOGO)
                assets.check(logo[1], hashlib.sha256(logo[1]).hexdigest(), ext)
                path = await asyncio.to_thread(request.app.state.media.put, logo[1], ext)
            async with request.app.state.db().connection() as conn:
                await install.save(conn, name, path, "remove" in f)
                await install.load(conn)
        except (install.SetupError, assets.AssetError) as e:
            return await site_page(request, name, t(str(e), locale), 400)
        return RedirectResponse("/op/site", 303)

    return r

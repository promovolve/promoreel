"""The first-run page (the site's name, the first operator, the currency and the timezone) and
サイト, where the operator changes the name."""

import contextlib
import hmac
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from promoreel import install, playlist
from promoreel.i18n import t
from promoreel.pages import form, locale_of, render, require_operator, same_origin

OPEN = ("/setup", "/static/", "/lang/", "/link/", "/passkey/register/", "/ready", "/alive")


BAD_CODE = "That setup code isn't right."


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
        name = (await form(request)).get("name", "")
        try:
            async with request.app.state.db().connection() as conn:
                await install.save(conn, name)
                await install.load(conn)
        except install.SetupError as e:
            return await site_page(request, name, t(str(e), locale_of(request)), 400)
        return RedirectResponse("/op/site", 303)

    return r

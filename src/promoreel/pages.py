"""What every page shares: rendering in the visitor's language, the session, and the checks
routes depend on. The pool is `request.app.state.db()`."""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from promoreel import (
    accounts, dayparts, install, ios, money, routes_owner, screens, sessions, slots,
)  # fmt: skip
from promoreel.i18n import pick_locale, t
from promoreel.loop import most_ads
from promoreel.sessions import Session

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["money"] = money.amount
templates.env.filters["mdw"] = money.mdw
templates.env.filters["plain"] = money.plain
templates.env.filters["local"] = money.local  # pyright: ignore[reportArgumentType]
templates.env.globals["zones"] = install.ZONES  # pyright: ignore[reportArgumentType]
# a side as pages name it; the values (advertiser, owner) stay internal
SIDE_LABELS = {"advertiser": "Advertiser", "owner": "Owner", "operator": "Operator"}
templates.env.filters["side_label"] = SIDE_LABELS.__getitem__
templates.env.filters["screen_id"] = screens.short


def shown_host(host: str) -> str:
    """A stored (punycode) host as people read it; as stored if it won't decode."""
    try:
        return host.encode().decode("idna")
    except UnicodeError:
        return host


templates.env.filters["host"] = shown_host


@dataclass(frozen=True)
class Col:
    """A results-table column: its heading, whether it holds numbers, and extra classes."""

    label: str
    num: bool = False
    cls: str = ""


def cols(*specs: str | Col) -> list[Col]:
    return [s if isinstance(s, Col) else Col(s) for s in specs]


_globals: dict[str, Any] = templates.env.globals
_globals.update(cols=cols, Col=Col, sold_out=dayparts.sold_out, most_ads=most_ads)


class ApiError(Exception):
    """Becomes {"error": message} with the status; the message is already localised."""

    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


class PageError(Exception):
    """Becomes message.html with the status; title, line and the next step's link (href,
    label) are already localised."""

    def __init__(
        self, status: int, title: str, line: str, step: tuple[str, str] | None = None
    ) -> None:
        self.status, self.title, self.line, self.step = status, title, line, step


async def api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse({"error": exc.message}, exc.status)


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


# A whole page inside an htmx swap would nest it: reload the window instead
_RELOAD = {"HX-Refresh": "true"}


async def page_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, PageError)
    htmx = is_htmx(request)
    if htmx and request.method == "GET":
        return Response(headers=_RELOAD)
    res = render(
        request, "message.html", exc.status, title=exc.title, line=exc.line, step=exc.step
    )
    if htmx:  # a refused POST: its message in place of the body, as a reload would hide it
        res.headers.update({"HX-Retarget": "body", "HX-Reswap": "outerHTML"})
    return res


async def not_found(request: Request, exc: Exception) -> Response:
    """A page that isn't there: under the header, with the way back to 今日. The API and
    other statuses keep FastAPI's JSON."""
    assert isinstance(exc, StarletteHTTPException)
    if request.url.path.startswith(routes_owner.PREFIX):
        return routes_owner.no_route(exc)
    if is_htmx(request) and exc.status_code in (303, 404):
        return Response(headers=_RELOAD)
    if exc.status_code != 404 or request.url.path.startswith("/api/"):
        return await http_exception_handler(request, exc)
    if session := await session_of(request):  # the header shows who is signed in
        await shown_side(request, session)
    locale = locale_of(request)
    line = "This address doesn't lead to a page. It may have been mistyped, or the page moved."
    title = t("Page not found", locale)
    return render(request, "message.html", 404, title=title, line=t(line, locale), back=True)


def locale_of(request: Request) -> str:
    return pick_locale(request.cookies.get("lang"), request.headers.get("accept-language"))


def missing(request: Request, line: str = "There is nothing here.") -> PageError:
    """The page for a 404: Not found, and `line` (English, localised here)."""
    locale = locale_of(request)
    return PageError(404, t("Not found", locale), t(line, locale))


# A page's chapter in ヘルプ, per side: the first path it starts with; else the side's first
_CHAPTERS: dict[str, tuple[tuple[str, str], ...]] = {
    "owner": (("/inbox", "inbox"), ("/slots", "slots"), ("/payable", "earnings"),
              ("/ads", "ads"), ("/design", "ads"), ("/notices", "notices"),
              ("/messages", "messages"), ("/org", "account"),
              ("/settings", "account"), ("/", "intro")),
    "advertiser": (("/ads", "ads"), ("/design", "ads"), ("/book", "book"), ("/venues", "book"),
                   ("/ios", "ios"), ("/wallet", "wallet"), ("/org", "account"), ("/", "intro")),
    "operator": (("/op/orgs", "orgs"), ("/op/slots", "slots"), ("/op/bookings", "bookings"),
                 ("/op/ios", "bookings"), ("/op/money", "money"), ("/op/venue-kinds", "kinds"),
                 ("/op/messages", "messages"),
                 ("/", "intro")),
}  # fmt: skip


def help_href(request: Request, session: Any) -> str:
    """ヘルプ opens in place of the page, at the page's chapter; its 閉じる goes back to it.
    The editor opens it in a new tab with no 閉じる: going back there would open a second
    editor on the same draft, each overwriting the other's saves."""
    if session is None or session.side is None or request.url.path == "/help":
        return "/help"
    if request.url.path.startswith("/design/"):
        return f"/help?{urlencode({'side': session.side})}#ads"
    # the page itself and the side it was shown as: never a one-time notice in its query
    shown = request.query_params.get("side")
    back = request.url.path + (f"?{urlencode({'side': shown})}" if shown else "")
    at = next(c for p, c in _CHAPTERS[session.side] if request.url.path.startswith(p))
    return f"/help?{urlencode({'side': session.side, 'back': back})}#{at}"


def local(path: str, default: str = "/") -> str:
    """`path` when it stays on this site, else `default`: one leading slash, and no backslash or
    control character a browser might read as "//"."""
    ok = path.startswith("/") and not path.startswith("//") and "\\" not in path
    return path if ok and path.isprintable() else default


# The pages a phone may use, their errors too: sign-in, pairing a screen from its QR, and getting a
# passkey from another device's (/link/…). Every other page shows a phone only that phones are not
# supported.
PHONE_OK = frozenset(
    {"/login", "/pair", "/passkey/added", "/messages", "/op/messages", "/developers"}
)


def phone_ok(path: str) -> bool:
    return path in PHONE_OK or path.startswith("/link/")


def device(request: Request) -> str | None:
    """The kind of device a request came from, as a passkey's label; None if unclear. An iPad's
    Safari usually says it is a Mac."""
    ua = request.headers.get("user-agent", "")
    for word, name in (
        ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
        ("Macintosh", "Mac"), ("Windows", "Windows"),
    ):  # fmt: skip
        if word in ua:
            return name
    return None


def is_phone(request: Request) -> bool:
    ua = request.headers.get("user-agent", "")
    return "Mobi" in ua and "iPad" not in ua  # an iPad may ask for the mobile site


def render(request: Request, name: str, status: int = 200, **context: Any) -> HTMLResponse:
    locale = locale_of(request)

    def tr(text: str) -> str:
        return t(text, locale)

    context.update(
        t=tr,
        locale=locale,
        session=(session := getattr(request.state, "session", None)),
        help_href=help_href(request, session),
        pending=getattr(request.state, "pending", 0),
        pending_slots=getattr(request.state, "pending_slots", 0),
        pending_ios=getattr(request.state, "pending_ios", 0),
        advertiser_needs=getattr(request.state, "advertiser_needs", 0),
        money_n=getattr(request.state, "money_n", 0),
        home=getattr(request.state, "home", "/"),
        side_q=getattr(request.state, "home", "/")[1:],  # "?side=…" on a page shown as another
        path=request.url.path,
        phone=is_phone(request),
        phone_ok=phone_ok(request.url.path),
        media_url=request.app.state.media.url,  # a /media/ path as the URL a browser loads
        site=install.NAME,
        address_data=request.app.state.address_data,
    )
    return templates.TemplateResponse(
        request, name, context, status_code=status, headers={"Vary": "User-Agent"}
    )


async def form(request: Request) -> dict[str, str]:
    """The urlencoded body, the first value of each name."""
    fields: dict[str, str] = {}
    for k, v in parse_qsl((await request.body()).decode(errors="replace")):
        fields.setdefault(k, v)
    return fields


async def session_of(request: Request) -> Session | None:
    """The signed-in session, kept on request.state for render."""
    if not hasattr(request.state, "session"):
        session = None
        if token := request.cookies.get(sessions.COOKIE):
            async with request.app.state.db().connection() as conn:
                session = await sessions.resolve(conn, token)
                if session and session.user.operator and not session.viewing:
                    request.state.pending = sum(await accounts.count_pending(conn))
                    request.state.pending_slots = await slots.count_pending_slots(conn)
                    from promoreel.routes_money import op_counts  # noqa: PLC0415  (it imports us)

                    request.state.money_n = await op_counts(conn)
                if session:
                    await _side_badge(request, conn, session)
        request.state.session = session
    return request.state.session


async def _side_badge(request: Request, conn: Any, session: Session) -> None:
    """The count on each held side's own nav item, so the switch can show what another side
    has waiting: IOs waiting for an owner's answer; an advertiser's drafts, and IOs declined,
    expired or with an ad stopped this week (home's "Needs you")."""
    if not session.org:
        return
    if "owner" in session.sides:
        request.state.pending_ios = await ios.count_pending(conn, session.org.id)
    if "advertiser" in session.sides:
        from promoreel import home  # noqa: PLC0415  (home imports routes_money, which imports us)

        rows = await home.advertiser_needs(conn, session.org.id, request.app.state.now())
        request.state.advertiser_needs = sum(n for _, n, _ in rows)


async def require_session(request: Request) -> Session:
    if session := await session_of(request):
        if session.org and session.org.status == "rejected" and request.url.path != "/apply":
            raise HTTPException(303, headers={"Location": "/apply"})  # its one page: apply again
        return await shown_side(request, session)
    if request.url.path.startswith("/api/"):
        raise ApiError(401, t("Sign in again.", locale_of(request)))
    here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    back = f"?next={quote(here, safe='')}" if request.method == "GET" and here != "/" else ""
    raise HTTPException(303, headers={"Location": f"/login{back}"})  # back here once signed in


def read_only_line(session: Session) -> str:
    """Why a suspended or leaving organisation's session changes nothing."""
    if session.org and session.org.status == "suspended":
        return "Your organisation is suspended: nothing can be changed."
    return "Your organisation is leaving: nothing can be changed."


def _no_access(
    request: Request, line: str = "Your account can't open this page.", **names: str
) -> PageError:
    """A page you can't open says why, and the step that opens it when there is one."""
    locale = locale_of(request)
    return PageError(403, t("No access", locale), t(line, locale).format(**names))


def _not_your_side(request: Request, session: Session, sides: tuple[str, ...]) -> PageError:
    """Why a side's page is shut: the organisation awaits approval, or it doesn't hold the
    side (its admin can ask for it on Members)."""
    if session.org and session.org.status != "active":
        return _no_access(request, "Your organisation is waiting for the operator's approval.")
    locale = locale_of(request)
    side = t(SIDE_LABELS[sides[0]], locale)
    line = "This page is for the {side} side, which your organisation doesn't hold."
    err = _no_access(request, line, side=side)
    if session.role == "admin" and session.org and len(sides) == 1:
        ask = t("Ask to add the {side} side", locale).format(side=side)
        err.step = ("/org/members#side-request", ask)
    return err


async def shown_side(request: Request, session: Session) -> Session:
    """Any page keeps the side its link names (?side=), when the account holds it: a page
    every side shares (members, a wrong address) doesn't drop you back to the default."""
    want = request.query_params.get("side")
    if want != session.side and want in session.sides:
        return await _as_side(request, session, want)
    return session


async def _as_side(request: Request, session: Session, side: sessions.ActiveSide) -> Session:
    """A page of another side this account holds opens as that side, for this request only:
    a tab left on one side keeps working, and other tabs keep theirs. Only the switch in the
    header saves a side (`/account/side`)."""
    default = getattr(request.state, "default", None) or session.side  # the saved side
    request.state.default = default
    session = replace(session, side=side)
    shown = side != default
    request.state.home = f"/?side={side}" if shown else "/"  # ホーム stays on the side shown
    request.state.session = session  # every held side's count is already on request.state
    return session


async def require_operator(request: Request) -> Session:
    session = await require_session(request)
    if not session.user.operator:
        raise _no_access(request, "This page is for the operator's staff.")
    if session.viewing:  # viewing an organisation: its pages only, until 終了
        raise _no_access(request, "You are viewing {org}. End it to work as the operator.",
                         org=session.org.name if session.org else "")
    return session if session.side == "operator" else await _as_side(request, session, "operator")


async def _require_side(request: Request, *sides: sessions.ActiveSide) -> Session:
    session = await require_session(request)  # the side its link names, when held
    if session.side in sides:
        return session
    for side in sides:
        if side in session.sides:
            return await _as_side(request, session, side)
    if request.url.path.startswith("/api/"):
        raise ApiError(403, t("Your account can't open this page.", locale_of(request)))
    raise _not_your_side(request, session, sides)


async def require_owner(request: Request) -> Session:
    return await _require_side(request, "owner")


async def require_advertiser(request: Request) -> Session:
    return await _require_side(request, "advertiser")


async def require_maker(request: Request) -> Session:
    """Whoever makes ads: an advertiser, or an owner with content of its own."""
    return await _require_side(request, "advertiser", "owner")


async def require_org_admin(request: Request) -> Session:
    session = await require_session(request)
    if session.role != "admin":
        raise _no_access(request, "Only your organisation's admins can open this page.")
    return session


async def require_owner_admin(request: Request) -> Session:
    """An admin of an active owner: others get the same 403 as /slots."""
    await require_org_admin(request)
    return await require_owner(request)


async def same_origin(request: Request) -> None:
    """Every UI POST: a missing or foreign Origin is another site's form or script, or this
    site opened at another address (a phone on the Wi-Fi IP), so the message names the one."""
    origin = request.app.state.origin
    if request.headers.get("origin") != origin:
        locale = locale_of(request)
        line = t("Open this site at {origin} and try again.", locale).format(origin=origin)
        if request.url.path.startswith(("/passkey/", "/api/")):
            raise ApiError(403, line)
        raise PageError(403, t("No access", locale), line)
    # Viewing an organisation (view-as) only looks: nothing sent is done, but ending the view,
    # signing out and switching its sides. Every session write comes through here.
    session = await session_of(request)
    if session and session.read_only and request.url.path not in _READ_ONLY_MAY:
        if request.url.path.startswith(("/api/", "/passkey/")):
            raise ApiError(403, t(read_only_line(session), locale_of(request)))
        raise _no_access(request, read_only_line(session))
    if session and session.viewing and request.url.path not in _VIEWING_MAY:
        locale = locale_of(request)
        line = t("You are only viewing {org}: nothing can be changed.", locale)
        line = line.format(org=session.org.name if session.org else "")
        if request.url.path.startswith("/api/"):
            raise ApiError(403, line)
        raise PageError(403, t("Viewing only", locale), line)


_VIEWING_MAY = ("/view/end", "/logout", "/account/side")
_READ_ONLY_MAY = ("/logout", "/account/side", "/org/stay")  # a suspended or leaving org

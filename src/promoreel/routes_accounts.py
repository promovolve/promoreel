"""Signing in and out with a passkey, home, and the language switch."""

import json
import logging
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.errors import UniqueViolation
from webauthn.helpers import base64url_to_bytes

from promoreel import accounts, money, passkeys, screens, sessions
from promoreel.addresses import client_address
from promoreel import home as today
from promoreel.i18n import t
from promoreel.pages import (
    ApiError,
    PageError,
    _as_side,  # pyright: ignore[reportPrivateUsage]
    _no_access,  # pyright: ignore[reportPrivateUsage]
    device,
    form,
    local,
    locale_of,
    render,
    require_session,
    same_origin,
    session_of,
    shown_side,
)
from promoreel.passkeys import CeremoniesFull, NotUserVerified, WebAuthn
from promoreel.sessions import Session

FIELDS = {
    "signup": ("email", "display_name", "org_name", "side"),
    "join": ("token", "email", "display_name"),
    "link": ("token",),
}
MAX_LEN, MAX_EMAIL = 200, 254
YEAR = 365 * 24 * 3600
log = logging.getLogger(__name__)


def _cookie(response: Response, name: str, value: str) -> None:
    """A year: sessions end after 14 days idle on the server, whatever the cookie says."""
    response.set_cookie(
        name, value, max_age=YEAR, secure=True, httponly=True, samesite="lax", path="/"
    )


def _not_verified(request: Request) -> ApiError:
    return ApiError(
        400,
        t(
            "Your passkey didn't check it's you (PIN, fingerprint or face). Use one that does.",
            locale_of(request),
        ),
    )


def _generic(request: Request) -> ApiError:
    return ApiError(400, t("Something went wrong. Please try again.", locale_of(request)))


def router() -> APIRouter:
    r = APIRouter()

    @r.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, sent: str = "", next: str = "") -> HTMLResponse:  # noqa: A002
        return render(request, "login.html", sent=sent == "1", next=next and local(next))

    @r.get("/", response_model=None)
    async def home(
        request: Request, side: str = "",
        session: Session | None = Depends(session_of)
    ) -> Response:
        if session is None:
            raise HTTPException(303, headers={"Location": "/login"})  # a poll reloads, not follows
        if session.org and session.org.status == "rejected":
            raise HTTPException(303, headers={"Location": "/apply"})
        if side != session.side and side in session.sides:  # ホーム, shown as another side
            session = await _as_side(request, session, side)
        org_id = session.org.id if session.org else None
        admin = session.role == "admin"
        now = request.app.state.now()
        stripe = request.app.state.stripe is not None
        data: today.Owner | today.Advertiser | list[today.Row] | None = None
        async with request.app.state.db().connection() as conn:
            if session.side == "operator":
                data = await today.operator(conn)
            elif org_id and session.side == "owner":
                if not (await screens.setup_of(conn, org_id)).done:  # the wizard first
                    raise HTTPException(303, headers={"Location": "/start"})
                data = await today.owner(conn, org_id, admin, now, stripe)
            elif org_id and session.side == "advertiser":
                data = await today.advertiser(conn, org_id, now, stripe)
            others = [
                (s, rows)
                for s in session.sides
                if s != session.side
                and (rows := await today.needs(conn, s, org_id, admin, now, stripe))
            ]
        return render(request, "home.html", data=data, others=others, day=money.local(now))

    @r.post("/account/side", dependencies=[Depends(same_origin)], response_model=None)
    async def switch_side(request: Request, session: Session = Depends(require_session)):
        fields = await form(request)
        side = fields.get("side", "")
        if side not in session.sides:
            raise _no_access(request)
        async with request.app.state.db().connection() as conn:
            await sessions.set_side(conn, session.token, side)
        return RedirectResponse("/", 303)  # that side's 今日

    @r.post("/view/end", dependencies=[Depends(same_origin)], response_model=None)
    async def end_view(request: Request, session: Session = Depends(require_session)):
        """終了: back to the operator side, at the organisations it was viewed from."""
        async with request.app.state.db().connection() as conn:
            await sessions.end_view(conn, session.token, session.user)
        return RedirectResponse("/op/orgs", 303)

    async def passkeys_page(
        request: Request, session: Session, status: int = 200, error: str | None = None,
        link: str | None = None,
    ) -> HTMLResponse:  # fmt: skip
        async with request.app.state.db().connection() as conn:
            keys = await passkeys.user_passkeys(conn, session.user.id)
        return render(request, "passkeys.html", status, keys=keys, error=error, link=link)

    @r.get("/account/passkeys", response_class=HTMLResponse)
    async def passkeys_list(request: Request, session: Session = Depends(require_session)):
        return await passkeys_page(request, session)

    @r.post(
        "/account/passkeys/{key}/remove", dependencies=[Depends(same_origin)], response_model=None
    )
    async def passkey_remove(
        request: Request, key: str, session: Session = Depends(require_session)
    ):
        try:
            cid = bytes.fromhex(key)
        except ValueError:
            cid = b""
        async with request.app.state.db().connection() as conn:
            gone = await passkeys.remove_passkey(conn, session.user.id, cid, session.token)
        if not gone:
            error = t("You can't remove your only passkey.", locale_of(request))
            return await passkeys_page(request, session, 400, error=error)
        return RedirectResponse("/account/passkeys", 303)

    @r.post("/account/passkeys/link", dependencies=[Depends(same_origin)], response_model=None)
    async def passkey_link(request: Request, session: Session = Depends(require_session)):
        async with request.app.state.db().connection() as conn:
            token = await accounts.create_passkey_link(conn, session.user.id)
        link = f"{request.app.state.origin}/link/{token}"
        return await passkeys_page(request, session, link=link)

    @r.get("/passkey/added", response_class=HTMLResponse)
    async def passkey_added(request: Request, _: Session = Depends(require_session)):
        """Where a passkey link ends, on a phone too: a home page would be blocked there."""
        return render(request, "passkey_added.html")

    @r.get("/help", response_class=HTMLResponse)
    async def help_page(
        request: Request, back: str | None = None, _: Session = Depends(require_session)
    ) -> HTMLResponse:
        """The side you are on, in your language, in place of the page you came from:
        閉じる goes back to it (none when it came from nowhere, as from the editor's tab)."""
        return render(request, "help.html", back=back and local(back))

    @r.get("/developers", response_class=HTMLResponse)
    async def developers(request: Request) -> HTMLResponse:
        """The owner API's guide, for an owner's developers, who have no account."""
        if session := await session_of(request):
            await shown_side(request, session)
        return render(request, "developers.html", base=f"{request.app.state.origin}/owner/v1")

    @r.get("/lang/{locale}")
    async def lang(locale: str, next: str = "/") -> RedirectResponse:  # noqa: A002
        if locale not in ("ja", "en"):
            raise HTTPException(404)
        response = RedirectResponse(local(next), 303)
        _cookie(response, "lang", locale)
        return response

    @r.post("/logout", dependencies=[Depends(same_origin)])
    async def logout(request: Request) -> RedirectResponse:
        if token := request.cookies.get(sessions.COOKIE):
            session = await session_of(request)
            async with request.app.state.db().connection() as conn:
                if session and session.viewing:  # the view's record ends with it
                    await sessions.end_view(conn, token, session.user)
                await sessions.end(conn, token)
        response = RedirectResponse("/login", 303)
        response.delete_cookie(
            sessions.COOKIE, secure=True, httponly=True, samesite="lax", path="/"
        )
        return response

    @r.post("/passkey/login/begin", dependencies=[Depends(same_origin)])
    async def login_begin(request: Request) -> dict[str, Any]:
        challenge, options = passkeys.authentication_options(request.app.state.webauthn)
        try:
            token = await request.app.state.ceremonies.put(
                challenge, {"kind": "login"}, client_address(request)
            )
        except CeremoniesFull:
            raise ApiError(
                503,
                t(
                    "Too many sign-ins in progress. Try again in a few minutes.",
                    locale_of(request),
                ),
            ) from None
        return {"token": token, "options": json.loads(options)}

    @r.post("/passkey/login/finish", dependencies=[Depends(same_origin)])
    async def login_finish(request: Request, body: dict[str, Any]) -> JSONResponse:
        locale = locale_of(request)
        try:
            challenge, payload = await request.app.state.ceremonies.take(body.get("token"))
            credential = body["credential"]
            credential_id = base64url_to_bytes(str(credential["id"]))
        except (KeyError, TypeError, ValueError):
            raise _generic(request) from None
        if payload.get("kind") != "login":
            raise _generic(request)
        unknown = ApiError(401, t("That passkey is not recognized.", locale))
        wa: WebAuthn = request.app.state.webauthn
        async with request.app.state.db().connection() as conn:
            found = await passkeys.find_credential(conn, credential_id)
            if found is None:
                raise unknown
            user_id, public_key, sign_count = found
            try:
                count = wa.verify_authentication(
                    challenge, json.dumps(credential), public_key, sign_count
                )
            except NotUserVerified:
                raise _not_verified(request) from None
            except Exception:
                log.warning("passkey sign-in not verified", exc_info=True)
                raise unknown from None
            await passkeys.touch_credential(conn, credential_id, count)
            user = await accounts.get_user(conn, user_id)
            if user is None:
                raise unknown
            m = await accounts.membership(conn, user_id)
            org, role = m if m else (None, None)
            if refused := accounts.refusal(user, org, role):
                raise ApiError(403, t(refused, locale))
            token = await sessions.create(conn, user_id)
        response = JSONResponse({"redirect": local(str(body.get("next") or "/"))})
        _cookie(response, sessions.COOKIE, token)
        return response

    @r.get("/apply", response_class=HTMLResponse)
    async def apply_page(request: Request, session: Session = Depends(require_session)):
        """A rejected organisation sees why, and its admin applies again."""
        if not (session.org and session.org.status == "rejected"):
            return RedirectResponse("/", 303)
        return render(request, "apply.html", org=session.org)

    @r.post("/apply", dependencies=[Depends(same_origin)], response_model=None)
    async def apply(request: Request, session: Session = Depends(require_session)):
        if not (session.org and session.org.status == "rejected"):
            return RedirectResponse("/", 303)
        if session.role != "admin":
            raise _no_access(request, "Only your organisation's admins can open this page.")
        name = (await form(request)).get("org_name", "")
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.apply_again(conn, session.org.id, name)
        except accounts.AccountError as e:
            error = t(str(e), locale_of(request))
            return render(request, "apply.html", 400, org=session.org, error=error)
        return RedirectResponse("/login?sent=1", 303)  # waiting again, as at sign-up

    @r.get("/signup", response_class=HTMLResponse)
    async def signup_page(request: Request) -> HTMLResponse:
        return render(request, "signup.html")

    @r.get("/link/{token}", response_class=HTMLResponse)
    async def link_page(request: Request, token: str) -> HTMLResponse:
        async with request.app.state.db().connection() as conn:
            user = await accounts.peek_passkey_link(conn, token)
        if user is None:
            locale = locale_of(request)
            raise PageError(
                404,
                t("Link not valid", locale),
                t("This link is invalid or has expired.", locale),
            )
        return render(request, "link.html", token=token)

    @r.post("/passkey/register/begin", dependencies=[Depends(same_origin)])
    async def register_begin(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        locale = locale_of(request)
        purpose = body.get("purpose")
        if purpose not in FIELDS:
            raise _generic(request)
        kept: dict[str, str] = {}
        for name in FIELDS[purpose]:
            v = body.get(name)
            kept[name] = v.strip() if isinstance(v, str) else ""
        if any(len(v) > (MAX_EMAIL if k == "email" else MAX_LEN) for k, v in kept.items()):
            raise ApiError(400, t("One of the fields is too long.", locale))
        if not all(kept.values()) or kept.get("side", "advertiser") not in ("advertiser", "owner"):
            raise ApiError(400, t("Fill in every required field.", locale))
        handle = secrets.token_bytes(16)
        # refuse now what finish would refuse, before the person makes a passkey; finish
        # checks again, for races
        invalid = ApiError(400, t("This link is invalid or has expired.", locale))
        async with request.app.state.db().connection() as conn:
            if purpose == "link":
                user = await accounts.peek_passkey_link(conn, kept["token"])
                if user is None:
                    raise invalid
                handle, email, name = user.id.bytes, user.email, user.display_name
            else:
                if purpose == "join" and await accounts.invite_org(conn, kept["token"]) is None:
                    raise invalid
                if await accounts.get_user_by_email(conn, kept["email"]):
                    raise ApiError(400, t("That email already has an account.", locale))
                email, name = kept["email"], kept["display_name"]
        challenge, options = passkeys.registration_options(
            request.app.state.webauthn,
            user_handle=handle,
            email=email,
            display_name=name or email,
        )
        try:
            token = await request.app.state.ceremonies.put(
                challenge,
                {"kind": "register", "purpose": purpose, **kept},
                client_address(request),
            )
        except CeremoniesFull:
            raise ApiError(
                503,
                t("Too many sign-ins in progress. Try again in a few minutes.", locale),
            ) from None
        return {"token": token, "options": json.loads(options)}

    @r.post("/passkey/register/finish", dependencies=[Depends(same_origin)])
    async def register_finish(request: Request, body: dict[str, Any]) -> JSONResponse:
        try:
            challenge, payload = await request.app.state.ceremonies.take(body.get("token"))
            credential = json.dumps(body["credential"])
        except (KeyError, TypeError, ValueError):
            raise _generic(request) from None
        purpose = payload.get("purpose")
        if payload.get("kind") != "register" or purpose not in FIELDS:
            raise _generic(request)
        try:
            new = request.app.state.webauthn.verify_registration(challenge, credential)
        except NotUserVerified:
            raise _not_verified(request) from None
        except Exception:
            log.warning("passkey registration not verified", exc_info=True)
            raise _generic(request) from None
        token = ""
        try:
            async with request.app.state.db().connection() as conn, conn.transaction():
                if purpose == "signup":
                    user = await accounts.sign_up(
                        conn,
                        email=payload["email"],
                        display_name=payload["display_name"],
                        org_name=payload["org_name"],
                        side=payload["side"],
                    )
                elif purpose == "join":
                    user = await accounts.accept_invite(
                        conn,
                        payload["token"],
                        email=payload["email"],
                        display_name=payload["display_name"],
                    )
                else:
                    user = await accounts.take_passkey_link(conn, payload["token"])
                await passkeys.save_credential(conn, user.id, new, device(request))
                if purpose != "signup":
                    token = await sessions.create(conn, user.id)
        except accounts.AccountError as e:
            raise ApiError(400, t(str(e), locale_of(request))) from None
        except UniqueViolation:  # the credential id, which the client chooses, is taken
            raise _generic(request) from None
        where = {"signup": "/login?sent=1", "link": "/passkey/added"}.get(purpose, "/")
        response = JSONResponse({"redirect": where})
        if token:
            _cookie(response, sessions.COOKIE, token)
        return response

    return r

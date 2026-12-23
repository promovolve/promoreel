"""An organisation's members page, invites, and the join link."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from promoreel import accounts, ios, messages
from promoreel.i18n import t
from promoreel.pages import (
    PageError,
    form,
    locale_of,
    render,
    require_operator,
    require_org_admin,
    require_session,
    same_origin,
)
from promoreel.sessions import Session


def router() -> APIRouter:
    r = APIRouter()

    async def members_page(
        request: Request, session: Session, status: int = 200, **context: str
    ) -> HTMLResponse:
        assert session.org  # signing in needs one; staff belong to the house
        async with request.app.state.db().connection() as conn:
            members = await accounts.list_members(conn, session.org.id)
            last = await accounts.latest_side_request(conn, session.org.id)
            house = await accounts.house(conn)
        ours = house is not None and house.id == session.org.id
        waiting = last if last and last.status == "pending" else None  # one pending at most
        rejected = last.reject_reason if last and last.status == "rejected" else ""
        return render(
            request,
            "members.html",
            status,
            members=members,
            waiting=waiting,
            rejected=rejected,
            house=ours,  # the operator's own organisation: it can't leave
            staff=ours and session.user.operator,  # may change operators
            **context,
        )

    @r.get("/org/members", response_class=HTMLResponse)
    async def members(request: Request, session: Session = Depends(require_session)):
        return await members_page(request, session)

    @r.post("/org/invites", dependencies=[Depends(same_origin)], response_class=HTMLResponse)
    async def invite(request: Request, session: Session = Depends(require_org_admin)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            token = await accounts.create_invite(conn, session.org.id, by=session.user)
        link = f"{request.app.state.origin}/join/{token}"
        return await members_page(request, session, link=link)

    @r.post(
        "/org/members/{user_id}/remove", dependencies=[Depends(same_origin)], response_model=None
    )
    async def remove(
        request: Request, user_id: UUID, session: Session = Depends(require_org_admin)
    ):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.remove_member(conn, session.org.id, user_id, by=session.user)
        except accounts.AccountError as e:
            return await members_page(request, session, 400, error=t(str(e), locale_of(request)))
        return RedirectResponse("/org/members", 303)

    @r.post(
        "/org/members/{user_id}/role", dependencies=[Depends(same_origin)], response_model=None
    )
    async def role(request: Request, user_id: UUID, session: Session = Depends(require_org_admin)):
        assert session.org
        locale = locale_of(request)
        new = (await form(request)).get("role", "")
        if new not in ("admin", "member"):
            return await members_page(
                request, session, 400, error=t("Something went wrong. Please try again.", locale)
            )
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.set_role(conn, session.org.id, user_id, new)
        except accounts.AccountError as e:
            return await members_page(request, session, 400, error=t(str(e), locale))
        return RedirectResponse("/org/members", 303)

    @r.post(
        "/org/members/{user_id}/operator",
        dependencies=[Depends(same_origin)],
        response_model=None,
    )
    async def operator(
        request: Request, user_id: UUID, session: Session = Depends(require_operator)
    ):
        """Only an operator makes or revokes one; `make_operator` refuses another org's user."""
        locale = locale_of(request)
        to = (await form(request)).get("operator", "")
        if to not in ("yes", "no"):
            return await members_page(
                request, session, 400, error=t("Something went wrong. Please try again.", locale)
            )
        try:
            async with request.app.state.db().connection() as conn:
                if to == "no":
                    await accounts.revoke_operator(conn, user_id)
                elif user := await accounts.get_user(conn, user_id, lock=True):
                    await accounts.make_operator(conn, user.email)
                else:
                    raise accounts.AccountError("That person is no longer a member.")
        except accounts.AccountError as e:
            return await members_page(request, session, 400, error=t(str(e), locale))
        return RedirectResponse("/org/members", 303)

    @r.post("/org/side-request", dependencies=[Depends(same_origin)], response_class=HTMLResponse)
    async def side_request(request: Request, session: Session = Depends(require_org_admin)):
        assert session.org
        locale = locale_of(request)
        body = await form(request)
        side, message = body.get("side", ""), body.get("message", "")
        if side not in ("advertiser", "owner"):
            return await members_page(
                request, session, 400, error=t("Something went wrong. Please try again.", locale)
            )
        if len(message) > 500:
            return await members_page(
                request, session, 400, error=t("One of the fields is too long.", locale)
            )
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.request_side(
                    conn, session.org, side, by=session.user, message=message
                )
        except accounts.AccountError as e:
            return await members_page(request, session, 400, error=t(str(e), locale))
        return await members_page(
            request, session, notice=t("Request sent. The operator will review it.", locale)
        )

    @r.get("/org/leave", response_class=HTMLResponse, response_model=None)
    async def leave_page(request: Request, session: Session = Depends(require_org_admin)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            house = await accounts.house(conn)
        ours = house is not None and house.id == session.org.id
        if session.org.status != "active" or ours or session.user.operator:
            return RedirectResponse("/", 303)
        return render(request, "leave.html")

    @r.post("/org/leave", dependencies=[Depends(same_origin)], response_model=None)
    async def leave(request: Request, session: Session = Depends(require_org_admin)):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.leave(conn, session.org.id, request.app.state.now())
                await messages.take_down(conn, session.org.id, request.app.state.now())
        except accounts.AccountError as e:
            locale = locale_of(request)
            raise PageError(400, t("Leave", locale), t(str(e), locale)) from e
        async with request.app.state.db().connection() as conn:  # its waiting IOs close now
            await ios.close_stopped(conn, stripe=request.app.state.stripe)
        return RedirectResponse("/", 303)

    @r.post("/org/stay", dependencies=[Depends(same_origin)], response_model=None)
    async def stay(request: Request, session: Session = Depends(require_org_admin)):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await accounts.stay(conn, session.org.id)
        except accounts.AccountError as e:
            locale = locale_of(request)
            raise PageError(400, t("Stay", locale), t(str(e), locale)) from e
        return RedirectResponse("/", 303)

    @r.get("/join/{token}", response_class=HTMLResponse)
    async def join(request: Request, token: str) -> HTMLResponse:
        async with request.app.state.db().connection() as conn:
            org = await accounts.invite_org(conn, token)
        if org is None:
            locale = locale_of(request)
            raise PageError(
                404, t("Link not valid", locale), t("This link is invalid or has expired.", locale)
            )
        return render(request, "join.html", token=token, org=org)

    return r

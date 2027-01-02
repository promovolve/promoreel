"""An advertiser's ads: the list, making one, and saving its project from the editor."""

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from promoreel import ads, assets, library, slide_templates
from promoreel.ads import MAX_PROJECT
from promoreel.creatives import IngestError
from promoreel.i18n import t
from promoreel.media import Media
from promoreel.pages import (
    ApiError,
    PageError,
    locale_of,
    missing,
    render,
    require_maker,
    same_origin,
)
from promoreel.sessions import Session

MAX_SIDE = 100_000  # pixels
MAX_SECONDS = 86_400  # a video's length
DESIGN_JS = Path(__file__).parent / "static" / "design" / "design.js"  # design/'s build
# The plugin's own words (design/src/main.ts), by its keys; Cuelay's editor's own words
# are in design/src/ja.ts.
DESIGN_STRINGS = {
    "ready": "Make it bookable",
    "newVersion": "Make a new version",  # the button, once the draft is ahead of the newest version
    "readyNote": (
        "Saves your changes and makes the ad as it is now ready to book."
        " This isn't a booking yet, and it costs nothing."
    ),
    "nameLabel": "Creative name",
    "posterAt": "The ad at {time} s",
    "textIs": "Text {name}: {text}",
    "shownFor": "{in}–{out} s",
    "videoIs": "Video: {name} ({seconds} s)",
    "layerCount": "Layers: {n}",
    "questionIs": "Question {name}: {question} ({choices})",
    "noVideo": "Pick the creative's video first.",
    "saving": "Saving the project…",
    "uploading": "Uploading images and fonts: {done} of {total}…",
    "making": "Making the version…",
    "done": "Made a version you can book.",
    "already": "This version was already made; you can book it.",
    "retry": "Try again",
    "kept": (
        "Each booking plays the version it was booked with: bookings already sent keep theirs,"
        " and later edits reach none until a new version is booked."
    ),
    "next": "Book this version",
    "failed": "This version couldn't be made:",
    "close": "Close",
    "cancel": "Back to editing",
    "qrTo": "QR code {name} opens {url}",
    "qrToAd": "QR code {name} opens the creative's link {url}",
    "qrNowhere": "QR code {name} has no link",
    "refused": (
        "The server didn't take it ({status}). Your work is still here: try again in a moment."
    ),
    "offline": (
        "The server couldn't be reached. Your work is still here: check the connection and try again."
    ),
    "fontFailed": "A font couldn't be uploaded: {why}",
    "imageFailed": "An image couldn't be uploaded: {why}",
    "toCheck": "To check first: {n}",
    "stillFirst": "Check: still the words it was added with",
    "coversAll": "Check: it covers the whole video, which stays hidden behind it",
    "madeTitle": "Ready to book",
    "untitled": "Untitled",
    "nameHint": (
        "It still has its first name: bookings and reports show it,"
        " so give it one here."
    ),
    "signIn": "Sign in again.",
    "signedOut": (
        "Your sign-in has ended. Sign in again in another tab, then try again:"
        " your work is still here."
    ),
    "signInTab": "Sign in (opens a new tab)",
    "dropCuelay": "Open saved creatives from the Creatives page.",
    "unopenable": "This creative's project couldn't be opened, so it wasn't changed.",
    "toAds": "Back to your creatives",
    "videos": "Your videos",
    "images": "Your images",
    "uploadVideo": "Upload a video…",
    "uploadImage": "Upload an image…",
    "uploadingFile": "Uploading {name}…",
    "more": "More",
    "empty": "Nothing here yet.",
    "remove": "Remove",
    "removeSure": "Remove it",
    "badVideo": "This video can't be read.",
    "badImage": "This image can't be read.",
    "autoSavedAt": "Saved automatically",
    "autosaving": "Saving…",
    "unsaved": "Unsaved changes",
    "notSaved": "Not saved yet",
    "versionAt": "Bookable version: {time}",
    "versionBehind": "Your next booking uses the version of {time} (later changes aren't in it)",
    "keepTitle": "Save as a template",
    "keepNote": (
        "Everyone in your organisation can start from it."
        " Dates and deadlines go into the next creative as they are."
    ),
    "keepName": "Template name",
    "keepSave": "Save",
    "keepDelete": "Delete “{name}”? What was made from it stays as it is.",
    "keepDeleteIt": "Delete",
}
# An owner's ad goes on its own screens, not to booking.
OWNER_STRINGS = {
    "ready": "Put on screens",
    "madeTitle": "Ready for your screens",
    "readyNote": "Saves your changes, then makes a version that your screens play.",
    "newVersion": "Put changes on screens",
    "versionAt": "Newest version: {time}",
    "versionBehind": "Screens play the version of {time} (later changes aren't in it)",
    "done": "Saved. Add it to a slot's playlist; where it already plays, the screens update.",
    "already": "This is already on your screens: nothing in the video changed.",
    "untitled": "Untitled video",
    "nameLabel": "Video name",
    "nameHint": (
        "It still has its first name: give it one here, so you can find it in your videos and"
        " playlists."
    ),
    "noVideo": "Pick a video first.",
    "saving": "Saving the video…",
    "dropCuelay": "Open saved videos from the Videos page.",
    "unopenable": "This video's project couldn't be opened, so it wasn't changed.",
    "toAds": "Back to your videos",
    "keepNote": (
        "Everyone in your organisation can start from it."
        " Dates and deadlines go into the next video as they are."
    ),
}


class TooLargeError(Exception):
    pass


async def read_capped(request: Request, limit: int) -> bytes:
    """The body; TooLargeError once it passes `limit`, whatever Content-Length says."""
    try:
        declared = int(request.headers.get("content-length", "0") or 0)
    except ValueError:
        raise ApiError(400, t("The request could not be read.", locale_of(request))) from None
    if declared > limit:
        raise TooLargeError
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise TooLargeError
    return bytes(body)


async def _json(request: Request) -> dict[str, Any]:
    """A small JSON object body, or a 400."""
    try:
        data = json.loads(await read_capped(request, 4096))
        if not isinstance(data, dict):
            raise TypeError
        return cast(dict[str, Any], data)
    except (TooLargeError, ValueError, TypeError):
        raise ApiError(400, t("The request could not be read.", locale_of(request))) from None


def _no_such_route(request: Request) -> ApiError:
    return ApiError(404, t("Not found.", locale_of(request)))


def _bad(request: Request, message: str) -> ApiError:
    return ApiError(400, t(message, locale_of(request)))


def _named(request: Request, sha256: Any, ext: Any) -> tuple[str, str]:
    """A valid key's parts, or a 400 before anything is stored."""
    if not (isinstance(ext, str) and ext in assets.EXTS):
        raise _bad(request, assets.BAD_EXT)
    if not (isinstance(sha256, str) and assets.SHA256.fullmatch(sha256)):
        raise _bad(request, assets.MISMATCH)
    return sha256, ext


def router(media: Media) -> APIRouter:
    r = APIRouter()

    @r.get("/ads", response_class=HTMLResponse)
    async def list_ads(request: Request, session: Session = Depends(require_maker)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            mine = await ads.org_ads(conn, session.org.id)
            playing = await ads.in_playlists(conn, session.org.id)
            booked = await ads.booked(conn, session.org.id, request.app.state.now())
        return render(request, "ads.html", ads=mine, playing=playing, booked=booked)

    @r.post("/ads", dependencies=[Depends(same_origin)], response_model=None)
    async def create(request: Request, session: Session = Depends(require_maker)):
        assert session.org
        async with request.app.state.db().connection() as conn:
            untitled = "Untitled video" if session.side == "owner" else "Untitled"
            ad = await ads.create_ad(conn, session.org.id, t(untitled, locale_of(request)))
        side_q = request.state.home[1:] if hasattr(request.state, "home") else ""
        return RedirectResponse(f"/design/{ad.id}{side_q}", 303)  # as the side it was made on

    @r.post("/ads/{ad_id}/delete", dependencies=[Depends(same_origin)], response_model=None)
    async def delete(request: Request, ad_id: UUID, session: Session = Depends(require_maker)):
        assert session.org
        try:
            async with request.app.state.db().connection() as conn:
                await assets.hold(conn)  # first, so nothing starts using its files meanwhile
                names = (await assets.in_ads(conn, ad_id)).get(session.org.id, [])
                await ads.remove_ad(conn, session.org.id, ad_id, request.app.state.now())
                free = await assets.release(conn, session.org.id, names)
        except ads.AdError as e:
            locale = locale_of(request)
            video = session.side == "owner"
            title = "This video can't be deleted" if video else "This creative can't be deleted"
            raise PageError(409, t(title, locale), t(str(e), locale)) from None
        await assets.unlink(request.app.state.db(), free, media.delete)
        side_q = request.state.home[1:] if hasattr(request.state, "home") else ""
        return RedirectResponse(f"/ads{side_q}", 303)

    @r.get("/design/{ad_id}", response_class=HTMLResponse)
    async def design(request: Request, ad_id: UUID, session: Session = Depends(require_maker)):
        assert session.org
        locale = locale_of(request)
        if session.viewing:  # staff see which ads there are (the list), not how one is made
            line = t("The editor isn't shown while viewing.", locale)
            raise PageError(403, t("Viewing only", locale), line)
        async with request.app.state.db().connection() as conn:
            ad = await ads.org_ad(conn, session.org.id, ad_id)
            made = await ads.latest_version_at(conn, ad_id) if ad else None
        if ad is None:
            raise missing(request)
        if not DESIGN_JS.exists():
            title = t("The design editor isn't built.", locale)
            raise PageError(
                500, title, "Run: npm --prefix design ci && npm --prefix design run build"
            )
        data = {
            "adId": str(ad.id),
            "name": ad.name,
            "project": ad.project,
            "origin": request.app.state.origin,
            "mediaBase": media.url("/media/"),
            "side": session.side,  # owner: its versions go on its own screens, not to booking
            # the bar's status: when it was last saved, its newest version, whether a save is ahead
            "saved": ad.updated_at.isoformat() if ad.project else None,
            "version": made.isoformat() if made else None,
            "behind": ad.behind,
            "strings": {
                k: t(v, locale)
                for k, v in (
                    DESIGN_STRINGS | (OWNER_STRINGS if session.side == "owner" else {})
                ).items()
                # an owner's own screens follow the newest version: "done" says so
                if not (k == "kept" and session.side == "owner")
            },
        }
        return render(request, "design.html", ad=ad, data=data)

    @r.put("/api/ads/{ad_id}/project", dependencies=[Depends(same_origin)])
    async def save(request: Request, ad_id: UUID, session: Session = Depends(require_maker)):
        assert session.org
        locale = locale_of(request)
        try:
            raw = await read_capped(request, MAX_PROJECT)
        except TooLargeError:
            raise ApiError(
                413, t("The project is too large to save (20 MB at most).", locale)
            ) from None
        try:
            data = json.loads(raw)
            name, project = data["name"], data["project"]
            if not isinstance(name, str) or not isinstance(project, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):  # JSON errors, missing keys, wrong types
            raise ApiError(400, t("The project could not be saved.", locale)) from None
        async with request.app.state.db().connection() as conn:
            saved = await ads.save_project(conn, session.org.id, ad_id, name, project)
        if not saved:
            raise ApiError(404, t("Not found.", locale))
        return Response(status_code=204)

    @r.post("/api/ads/{ad_id}/versions", dependencies=[Depends(same_origin)])
    async def freeze(
        request: Request, ad_id: UUID, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        locale = locale_of(request)
        try:
            raw = await read_capped(request, MAX_PROJECT)
        except TooLargeError:
            raise ApiError(
                413, t("The project is too large to save (20 MB at most).", locale)
            ) from None
        try:
            data = json.loads(raw)
            ad_json, files, licences = data["ad_json"], data["assets"], data.get("licences", {})
            if not isinstance(ad_json, str) or not all(
                isinstance(m, dict)
                and all(
                    isinstance(k, str) and isinstance(v, str)
                    for k, v in cast(dict[Any, Any], m).items()
                )
                for m in (files, licences)
            ):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise _bad(request, "The request could not be read.") from None
        async with request.app.state.db().connection() as conn:
            try:
                got = await ads.freeze(
                    conn,
                    media,
                    session.org.id,
                    ad_id,
                    ad_json,
                    cast(dict[str, str], files),
                    cast(dict[str, str], licences),
                )
            except IngestError as e:
                raise ApiError(400, e.translated(locale)) from None
        if got is None:
            raise ApiError(404, t("Not found.", locale))
        v, created = got
        return JSONResponse(
            {
                "id": str(v.id),
                "creative": v.creative,
                "created_at": v.created_at.isoformat(),
            },
            201 if created else 200,
        )

    r2 = media.r2

    async def room(
        request: Request, session: Session, name: str, size: int, staged: str = ""
    ) -> None:
        """A 400 when `size` more bytes (the file `name`) are past what the org may upload."""
        assert session.org
        async with request.app.state.db().connection() as conn:
            if await assets.over_quota(conn, session.org.id, name, size, staged):
                raise _bad(request, assets.QUOTA_FULL)

    @r.post("/api/assets/presign", dependencies=[Depends(same_origin)])
    async def presign(request: Request, session: Session = Depends(require_maker)) -> Response:
        assert session.org
        data = await _json(request)
        sha256, ext = _named(request, data.get("sha256"), data.get("ext"))
        size = data.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise _bad(request, assets.MISMATCH)
        if size > assets.max_size(ext):
            raise _bad(request, assets.VIDEO_TOO_BIG if ext == "mp4" else assets.TOO_BIG)
        await room(request, session, f"{sha256}.{ext}", size)
        async with request.app.state.db().connection() as conn:
            if await assets.registered(conn, sha256, ext):
                return JSONResponse({"registered": True})
        if not r2:
            return JSONResponse({"upload": f"/api/assets/{sha256}.{ext}"})
        ctype = assets.put_content_type(ext)
        upload = uuid4().hex  # a staging key: never the hash's name, so it can't swap a real asset
        # the declared size is reserved until the upload is registered or refused
        async with request.app.state.db().connection() as conn:
            await assets.count(conn, session.org.id, f"staged:uploads/{upload}", size)
        url = await asyncio.to_thread(r2.presign_put, f"uploads/{upload}", ctype, size)
        return JSONResponse({"put": url, "content_type": ctype, "upload": upload})

    async def drop(request: Request, session: Session, staged: str) -> None:
        """Deletes a registered upload's staged object and the room it reserved. A refused one
        keeps its reservation: its presigned URL can still be PUT to."""
        assert r2 and session.org
        await asyncio.to_thread(r2.delete, staged)
        async with request.app.state.db().connection() as conn:
            await conn.execute(
                "delete from org_files where org_id = %s and name = %s",
                (session.org.id, f"staged:{staged}"),
            )

    async def staged_room(
        request: Request, session: Session, name: str, size: int, staged: str
    ) -> None:
        """`room` for what arrived, whatever size was presigned; a refused upload is deleted."""
        assert r2
        try:
            await room(request, session, name, size, f"staged:{staged}")
        except ApiError:
            await asyncio.to_thread(r2.delete, staged)
            raise

    async def register_video(
        request: Request, session: Session, sha256: str, staged: str
    ) -> Response:
        assert r2 and session.org
        found = await asyncio.to_thread(r2.head, staged)
        if found is None:
            raise _bad(request, assets.NOT_ARRIVED)
        n, etag = found
        if n > assets.MAX_VIDEO:
            await asyncio.to_thread(r2.delete, staged)
            raise _bad(request, assets.VIDEO_TOO_BIG)
        await staged_room(request, session, f"{sha256}.mp4", n, staged)
        # the ETag pins the bytes: read and copy only that version, so a re-PUT can't slip in
        try:
            got, head = await asyncio.to_thread(assets.hash_chunks, r2.chunks(staged, etag))
            try:
                if got != sha256:
                    raise assets.AssetError(assets.MISMATCH)
                assets.check_video_head(head)
            except assets.AssetError as e:
                await asyncio.to_thread(r2.delete, staged)
                raise _bad(request, str(e)) from None
            async with request.app.state.db().connection() as conn:
                if not await assets.registered(conn, sha256, "mp4"):
                    await asyncio.to_thread(
                        r2.copy, staged, f"assets/{sha256}.mp4", "video/mp4", etag
                    )
                    await assets.register(conn, sha256, "mp4")
                # counted with the file registered: it can't be released in between
                await assets.count(conn, session.org.id, f"{sha256}.mp4", n)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404", "NotFound"):
                raise _bad(request, assets.NOT_ARRIVED) from None
            if code in ("PreconditionFailed", "412"):
                await asyncio.to_thread(r2.delete, staged)
                raise _bad(request, assets.MISMATCH) from None
            raise
        await drop(request, session, staged)
        return Response(status_code=204)

    @r.post("/api/assets/register", dependencies=[Depends(same_origin)])
    async def register(request: Request, session: Session = Depends(require_maker)) -> Response:
        assert session.org
        if not r2:
            raise _no_such_route(request)
        data = await _json(request)
        sha256, ext = _named(request, data.get("sha256"), data.get("ext"))
        upload = data.get("upload")
        if not (isinstance(upload, str) and re.fullmatch(r"[0-9a-f]{32}", upload)):
            raise _bad(request, assets.NOT_ARRIVED)
        staged = f"uploads/{upload}"
        if ext == "mp4":
            return await register_video(request, session, sha256, staged)
        got = await asyncio.to_thread(r2.get, staged, assets.MAX_ASSET + 1)
        if got is None:
            raise _bad(request, assets.NOT_ARRIVED)
        try:
            assets.check(got, sha256, ext)
        except assets.AssetError as e:
            await asyncio.to_thread(r2.delete, staged)
            raise _bad(request, str(e)) from None
        await staged_room(request, session, f"{sha256}.{ext}", len(got), staged)
        async with request.app.state.db().connection() as conn:
            if not await assets.registered(conn, sha256, ext):
                await asyncio.to_thread(r2.put, f"assets/{sha256}.{ext}", got, assets.EXTS[ext])
                await assets.register(conn, sha256, ext)
            await assets.count(conn, session.org.id, f"{sha256}.{ext}", len(got))
        await drop(request, session, staged)
        return Response(status_code=204)

    async def upload_video(request: Request, session: Session, sha256: str) -> None:
        """Streams the body to a temp file, hashing as it goes; nothing is kept on a failure."""
        assert session.org
        cap = assets.MAX_VIDEO
        try:
            if int(request.headers.get("content-length", "0") or 0) > cap:
                raise _bad(request, assets.VIDEO_TOO_BIG)
        except ValueError:
            raise ApiError(400, t("The request could not be read.", locale_of(request))) from None
        folder = media.root / "assets"
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f".upload-{uuid4().hex}.tmp"
        h = hashlib.sha256()
        head = b""
        n = 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    n += len(chunk)
                    if n > cap:
                        raise _bad(request, assets.VIDEO_TOO_BIG)
                    h.update(chunk)
                    head = (head + chunk)[:12] if len(head) < 12 else head
                    f.write(chunk)
            try:
                if h.hexdigest() != sha256:
                    raise assets.AssetError(assets.MISMATCH)
                assets.check_video_head(head)
            except assets.AssetError as e:
                raise _bad(request, str(e)) from None
            await room(request, session, f"{sha256}.mp4", n)
            async with request.app.state.db().connection() as conn:
                await assets.hold(conn, shared=True)
                media.put_file(tmp, sha256, "mp4")
                await assets.register(conn, sha256, "mp4")
                await assets.count(conn, session.org.id, f"{sha256}.mp4", n)
        finally:
            tmp.unlink(missing_ok=True)

    @r.post("/api/assets/{name}", dependencies=[Depends(same_origin)])
    async def upload(
        request: Request, name: str, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        if r2:
            raise _no_such_route(request)
        m = re.fullmatch(r"([^.]+)\.([^.]+)", name)
        if not m:
            raise _no_such_route(request)
        sha256, ext = _named(request, *m.groups())
        if ext == "mp4":
            await upload_video(request, session, sha256)
            return Response(status_code=204)
        try:
            data = await read_capped(request, assets.MAX_ASSET)
        except TooLargeError:
            raise _bad(request, assets.TOO_BIG) from None
        try:
            assets.check(data, sha256, ext)
        except assets.AssetError as e:
            raise _bad(request, str(e)) from None
        await room(request, session, f"{sha256}.{ext}", len(data))
        async with request.app.state.db().connection() as conn:
            await assets.hold(conn, shared=True)
            stored = await asyncio.to_thread(media.put, data, ext)
            assert stored == f"/media/assets/{sha256}.{ext}"
            await assets.register(conn, sha256, ext)
            await assets.count(conn, session.org.id, f"{sha256}.{ext}", len(data))
        return Response(status_code=204)

    def item_json(i: library.Item) -> dict[str, Any]:
        return {
            "id": str(i.id),
            "url": media.url(f"/media/assets/{i.sha256}.{i.ext}"),
            "name": i.name,
            "kind": i.kind,
            "width": i.width,
            "height": i.height,
            "duration": i.duration,
            "size": i.size,
            "created_at": i.created_at.isoformat(),
        }

    def whole(x: Any, low: int, high: int) -> int | None:
        return x if isinstance(x, int) and not isinstance(x, bool) and low <= x <= high else None

    @r.post("/api/library", dependencies=[Depends(same_origin)])
    async def library_add(request: Request, session: Session = Depends(require_maker)) -> Response:
        assert session.org
        data = await _json(request)
        sha256, ext = _named(request, data.get("sha256"), data.get("ext"))
        if ext not in library.KIND:
            raise _bad(request, "Only videos and images go in the library.")
        video = library.KIND[ext] == "video"
        width = whole(data.get("width"), 1 if video else 0, MAX_SIDE)
        height = whole(data.get("height"), 1 if video else 0, MAX_SIDE)
        size, duration = whole(data.get("size"), 1, assets.max_size(ext)), data.get("duration")
        if video:
            ok = (
                isinstance(duration, (int, float))
                and not isinstance(duration, bool)
                and 0 < duration <= MAX_SECONDS  # also refuses NaN, Infinity and huge ints
            )
        else:
            ok = duration is None
        if width is None or height is None or size is None or not ok:
            raise _bad(request, "The file's size or length couldn't be read.")
        name = data.get("name")
        name = name.replace("\x00", "").strip()[:200].strip() if isinstance(name, str) else ""
        async with request.app.state.db().connection() as conn:
            if not await assets.registered(conn, sha256, ext):
                raise _bad(request, assets.NOT_ARRIVED)
            item = await library.add(
                conn,
                session.org.id,
                sha256,
                ext,
                name or "Untitled",
                width,
                height,
                None if duration is None else float(duration),
                size,
            )
        return JSONResponse(item_json(item))

    @r.get("/api/library")
    async def library_page(
        request: Request, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        kind, after = request.query_params.get("kind"), request.query_params.get("after")
        try:
            after_id = UUID(after) if after else None
        except ValueError:
            raise _bad(request, "The request could not be read.") from None
        if kind not in ("video", "image"):
            raise _bad(request, "The request could not be read.")
        async with request.app.state.db().connection() as conn:
            got = await library.page(conn, session.org.id, kind, after_id)
        if got is None:
            raise _bad(request, "The request could not be read.")
        items, nxt = got
        return JSONResponse(
            {"items": [item_json(i) for i in items], "next": str(nxt) if nxt else None}
        )

    @r.delete("/api/library/{item_id}", dependencies=[Depends(same_origin)])
    async def library_remove(
        request: Request, item_id: UUID, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        async with request.app.state.db().connection() as conn:
            await assets.hold(conn)  # first, so nothing starts using the file meanwhile
            name = await library.remove(conn, session.org.id, item_id)
            free = await assets.release(conn, session.org.id, [name]) if name else []
        if name is None:
            raise _no_such_route(request)
        await assets.unlink(request.app.state.db(), free, media.delete)
        return Response(status_code=204)

    def template_json(kept: slide_templates.SlideTemplate) -> dict[str, str]:
        return {"id": str(kept.id), "name": kept.name, "project": kept.project}

    @r.get("/api/slide-templates")
    async def templates_list(
        request: Request, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        async with request.app.state.db().connection() as conn:
            kept = await slide_templates.of_org(conn, session.org.id)
        return JSONResponse({"items": [template_json(k) for k in kept]})

    @r.post("/api/slide-templates", dependencies=[Depends(same_origin)])
    async def template_add(
        request: Request, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        locale = locale_of(request)
        try:
            raw = await read_capped(request, slide_templates.MAX_TEMPLATE)
        except TooLargeError:
            line = t("The template is too large to save (256 KB at most).", locale)
            raise ApiError(413, line) from None
        try:
            data = json.loads(raw)
            name, project = data["name"], data["project"]
            # what the database can't hold: a NUL, or half a surrogate pair (a ValueError)
            show = json.loads(project)
            if b"\0" in (name + project).encode() or not isinstance(show, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise _bad(request, "The template could not be saved.") from None
        if not slide_templates.ours(cast(dict[str, Any], show), media):
            raise _bad(request, "A template's pictures must come from your library.")
        name = name.strip()
        if not 0 < len(name) <= slide_templates.NAME_MAX:
            raise _bad(request, "Give the template a name (100 characters at most).")
        async with request.app.state.db().connection() as conn:
            kept = await slide_templates.add(conn, session.org.id, name, project)
        if kept is None:
            line = t("Your organisation has 30 templates. Delete one first.", locale)
            raise ApiError(409, line)
        return JSONResponse(template_json(kept), status_code=201)

    @r.delete("/api/slide-templates/{template_id}", dependencies=[Depends(same_origin)])
    async def template_remove(
        request: Request, template_id: UUID, session: Session = Depends(require_maker)
    ) -> Response:
        assert session.org
        async with request.app.state.db().connection() as conn:
            await assets.hold(conn)  # first, so nothing starts using its files meanwhile
            names = await slide_templates.remove(conn, session.org.id, template_id)
            free = await assets.release(conn, session.org.id, names or [])
        if names is None:
            raise _no_such_route(request)
        await assets.unlink(request.app.state.db(), free, media.delete)
        return Response(status_code=204)

    return r

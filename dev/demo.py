"""Seeds a database with the demo market and one finished campaign, through the app's own functions
(no fake clock in src/: every time-stamping function takes the `at` it is given here). Without
PROMOREEL_STRIPE_SECRET_KEY the paid campaign is left a draft.

    PROMOREEL_DATABASE_URL=... PROMOREEL_ORIGIN=http://localhost:8141 \\
    [PROMOREEL_MEDIA_DIR=media] \\
        uv run python dev/demo.py --video PATH.mp4 [--scan-page http://localhost:8142/scan]
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from promoreel import accounts, ads, assets, dayparts, install, library, payments
from promoreel import integrations, slots
from promoreel.bookings import Offer, ads_today
from promoreel.coupons import record_uses
from promoreel.db import migrate, open_pool
from promoreel.ios import accept, add_line, send
from promoreel.media import Media
from promoreel.payments import Stripe, stripe_from_env
from promoreel.scans import answer_scan, claim, scan, with_short_links
from promoreel.screens import pair
from promoreel.settlement import pay_passed_days
from promoreel.slots import Terms

TOKYO = ZoneInfo("Asia/Tokyo")
PEOPLE = {  # who, then which side
    "operator": "op@demo.test",
    "Demo Foods": "foods@demo.test",
    "Demo Drug": "drug@demo.test",
    "Demo Kiosk": "kiosk@demo.test",
}


class DemoError(Exception):
    pass


@dataclass
class Demo:
    links: dict[str, tuple[str, str]]  # role -> (email, passkey link)
    owner_key: str
    slots: dict[str, UUID]  # slot name -> id
    io_id: UUID
    io_number: str
    live_io_id: UUID
    live_io_number: str
    version_id: UUID  # the house's own frozen copy of the demo ad


def _tokyo(day: date, h: int = 12, m: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TOKYO)


def _terms(name: str) -> Terms:
    return Terms(name, "Asia/Tokyo", 2, 1000, 6000, 20000, "screen")


def _creative(seconds: float) -> dict[str, object]:
    """A Cuelay creative, every field its validator requires: the price, the QR code, and the
    survey card for each shape, all for the whole video."""
    text = {"family": "system-ui", "weight": 700, "color": "#ffffff", "lineHeight": 1.2}

    def layer(id: str, box: tuple[int, int, int, int], content: object, **more: object):
        x, y, w, h = box
        at = {"x": x, "y": y, "width": w, "height": h, "h": "start", "v": "start"}
        return {
            "id": id, "name": id, "box": at, "timing": {"in": 0, "out": seconds},
            "enter": "fade", "exit": "fade", "style": {}, "content": content, **more,
        }  # fmt: skip

    def card(id: str, orientation: str, box: tuple[int, int, int, int]):
        content = {
            "kind": "card", "question": "Will you try it?", "choices": ["Yes", "Maybe", "No"],
            "text": {**text, "size": 40, "align": "left"},
            "choice": {"fill": "#ffffff", "color": "#111111", "radius": 12},
        }  # fmt: skip
        style = {"fill": "rgba(0, 0, 0, 0.6)", "radius": 16}
        return layer(id, box, content, orientation=orientation, style=style)

    price = {"kind": "text", "text": "Now {price}", "style": {**text, "size": 72, "align": "left"}}
    qr = {"kind": "qr", "color": "#000000", "background": "#ffffff"}
    return {
        "version": 1,
        "frame": {"width": 1920, "height": 1080},
        "duration": seconds,
        "fonts": [],
        "layers": [
            layer("price", (80, 80, 900, 120), price),
            layer("qr", (1600, 760, 240, 240), qr),
            card("q-land", "landscape", (80, 640, 760, 360)),
            card("q-port", "portrait", (80, 560, 1000, 440)),
        ],
        "events": [],
    }


async def _org(
    conn: AsyncConnection, op: accounts.User, email: str, name: str, side: str
) -> tuple[accounts.Org, str]:
    u = await accounts.sign_up(
        conn,
        email=email,
        display_name=name,
        org_name=name,
        side=side,  # pyright: ignore
    )
    m = await accounts.membership(conn, u.id)
    assert m
    org = await accounts.approve_org(conn, m[0].id, by=op)
    return org, await accounts.create_passkey_link(conn, u.id)


async def _paint_door(conn: AsyncConnection, org_id: UUID, slot_id: UUID) -> None:
    """The Door's kinds, painted as in the owner's mockup; its All day goes."""
    [all_day] = await dayparts.live(conn, slot_id)
    k = {
        t.name: (await dayparts.create(conn, org_id, slot_id, t)).id
        for t in (
            dayparts.Terms("Rush", "#f2994a", 2, 5000, None, None),
            dayparts.Terms("Day", "#6fa8dc", 6, 1500, None, None),
            dayparts.Terms("Night", "#674ea7", 6, 800, None, None),
        )
    }
    weekday = {
        **dict.fromkeys([*range(6, 9), 17, 18], "Rush"),
        **dict.fromkeys(range(9, 17), "Day"),
    }
    weekday |= dict.fromkeys(range(19, 23), "Night")
    w = {(wd, h): k[name] for wd in range(5) for h, name in weekday.items()}
    w |= {(5, h): k["Day"] for h in range(11, 20)}
    await dayparts.save_week(conn, org_id, slot_id, w)
    await dayparts.archive(conn, org_id, all_day.id)


async def _deliver(
    conn: AsyncConnection, line_id: UUID, screen_id: UUID, days: list[date]
) -> None:
    """What the line's screen would have uploaded for `days`: each of its painted hours on air in
    full, with one finished loop holding a complete play of the booking."""
    cur = await conn.execute(
        "select slot_id, daypart_id, booking_id from io_lines where id = %s", (line_id,)
    )
    row = await cur.fetchone()
    assert row
    slot, daypart, booking = row
    week = await dayparts.week(conn, slot)
    hours = [
        (day, h, _tokyo(day, h), uuid4())
        for day in days
        for (wd, h), dp in sorted(week.items())
        if wd == day.weekday() and dp == daypart
    ]
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into screen_air (screen_id, day, hour, seconds)"
            " values (%s, %s, %s, repeat('1', 3600)::bit(3600))",
            [(screen_id, day, h) for day, h, _, _ in hours],
        )
        await cur.executemany(
            "insert into play_loops (id, screen_id, day, hour, started_at, finished)"
            " values (%s, %s, %s, %s, %s, true)",
            [(loop, screen_id, day, h, at) for day, h, at, loop in hours],
        )
        await cur.executemany(
            "insert into plays (id, booking_id, screen_id, loop_id, day, hour, started_at,"
            " last_at, received_at, position, seconds, milestone, viewable)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 15, 15, 5, true)",
            [
                (uuid4(), booking, screen_id, loop, day, h, at, at + timedelta(seconds=15),
                 _tokyo(day + timedelta(1), 0))
                for day, h, at, loop in hours
            ],
        )  # fmt: skip


async def seed(
    conn: AsyncConnection,
    media: Media,
    video: bytes,
    origin: str,
    now: datetime,
    scan_page: str = "http://localhost:8142/scan",
    seconds: float = 30.0,  # the video's length: a creative without one is skipped by every player
    *,
    stripe: Stripe | None,
    account: str | None = None,  # Demo Drug's sandbox Stripe account
) -> Demo:
    try:
        assets.check_video_head(video[:12])
    except assets.AssetError as e:
        raise DemoError(f"The video is not an MP4: {e}") from None
    cur = await conn.execute("select 1 from orgs where name = 'Demo Foods'")
    if await cur.fetchone():
        raise DemoError("Already seeded: Demo Foods exists.")
    origin = origin.rstrip("/")
    t = now.astimezone(TOKYO).date()

    orgs: dict[str, accounts.Org] = {}
    # set up as /setup would, unless it was: the demo runs in yen, in Tokyo
    await conn.execute(
        "insert into install (currency, timezone, name) values ('JPY', 'Asia/Tokyo', 'Promoreel')"
        " on conflict do nothing"
    )
    await install.load(conn)
    op = await accounts.make_operator(conn, PEOPLE["operator"])
    m = await accounts.membership(conn, op.id)
    assert m
    house = m[0]
    links = {
        "operator": (op.email, f"{origin}/link/{await accounts.create_passkey_link(conn, op.id)}")
    }
    for name, side in (
        ("Demo Foods", "advertiser"),
        ("Demo Drug", "owner"),
        ("Demo Kiosk", "owner"),
    ):
        orgs[name], token = await _org(conn, op, PEOPLE[name], name, side)
        links[name] = (PEOPLE[name], f"{origin}/link/{token}")
    advertiser, drug, kiosk = orgs["Demo Foods"], orgs["Demo Drug"], orgs["Demo Kiosk"]
    owner, key = await integrations.turn_on_integration(conn, drug, scan_page)

    front = await slots.approve_slot(
        conn, (await slots.create_org_slot(conn, drug, _terms("Front counter"))).id
    )
    door = await slots.approve_slot(
        conn, (await slots.create_org_slot(conn, kiosk, _terms("Door"))).id
    )
    house_screen = await slots.approve_slot(
        conn, (await slots.create_org_slot(conn, house, _terms("House screen"))).id
    )
    await _paint_door(conn, kiosk.id, door.id)
    seeded = await pair(conn, front.id, uuid4(), "Counter (seed)")
    assert seeded
    screen = seeded[0]
    assert await pair(conn, house_screen.id, uuid4(), "House (seed)")  # an IO needs one

    sha = media.put(video, "mp4").rsplit("/", 1)[1].split(".")[0]
    await assets.register(conn, sha, "mp4")
    await library.add(
        conn, advertiser.id, sha, "mp4", "Spring snack", 1920, 1080, seconds, len(video)
    )
    ad = await ads.create_ad(conn, advertiser.id, "Spring snack ¥198")
    ad_json = {
        "video": f"{origin}/media/assets/{sha}.mp4",
        "clickThrough": "https://demo-foods.example/",
        "adParameters": json.dumps({"vars": {"price": "¥198"}}),
        "creative": _creative(seconds),
    }
    frozen = await ads.freeze(conn, media, advertiser.id, ad.id, json.dumps(ad_json), {}, {})
    assert frozen
    version = frozen[0]
    # an ad belongs to its organisation: the house books its own screen with its own copy
    h_ad = await ads.create_ad(conn, house.id, "House screen check")
    h_frozen = await ads.freeze(conn, media, house.id, h_ad.id, json.dumps(ad_json), {}, {})
    assert h_frozen
    ids = {"Front counter": front.id, "Door": door.id, "House screen": house_screen.id}

    first = t - timedelta(40)
    line = await add_line(
        conn, advertiser.id, front.id, version.id, "day", first, 7, Offer("10% off", "FOODS", 7),
        True, _tokyo(t - timedelta(45)),
    )  # fmt: skip
    if stripe is None or account is None:  # the paid campaign stays a draft, unsent
        if stripe:
            print(
                "PROMOREEL_DEMO_STRIPE_ACCOUNT is unset: seeding own IOs only, no paid campaign."
            )
        return Demo(links, key, ids, line.io_id, "", line.io_id, "", h_frozen[0].id)
    # Demo Drug is a sandbox owner, Demo Foods an advertiser with Stripe's test visa
    await payments.add_account(conn, drug.id, account)
    charges, payouts = stripe.account_state(account)
    await payments.set_state(conn, drug.id, charges, payouts)
    stripe.manual_payouts(drug.id, account)
    customer = await payments.add_customer(
        conn, advertiser.id, stripe.new_customer(advertiser.id, advertiser.name)
    )
    pm, card = stripe.attach_test_card(advertiser.id, customer)
    await payments.sent_to(conn, advertiser.id, "cs_test_demo")
    await payments.save(conn, advertiser.id, "cs_test_demo", pm, card, op.id)
    io = await send(
        conn,
        advertiser.id,
        line.io_id,
        "Spring snack",
        "PO-DEMO",
        "",
        {"price": "¥198"},
        _tokyo(t - timedelta(45)),
        stripe=stripe,
    )
    io = await accept(
        conn, drug.id, io.id, {"price": "¥180"}, _tokyo(t - timedelta(45), 14), stripe=stripe
    )

    yesterday = _tokyo(t - timedelta(1))
    live = await add_line(
        conn, advertiser.id, front.id, version.id, "day", t, 7, Offer("10% off", "FOODS", 7),
        True, yesterday,
    )  # fmt: skip
    live_io = await send(
        conn, advertiser.id, live.io_id, "Summer snack", "PO-DEMO-2", "", {"price": "¥198"},
        yesterday, stripe=stripe,
    )  # fmt: skip
    live_io = await accept(
        conn, drug.id, live_io.id, {"price": "¥180"}, _tokyo(t - timedelta(1), 14), stripe=stripe
    )

    for n in range(24):
        day = t - timedelta(39 - n // 4)
        at = _tokyo(day, 10 + n % 4)
        [served] = await ads_today(conn, front.id, day)
        link = await with_short_links(conn, served, origin, screen.id)
        qr = next(
            layer for layer in link["creative"]["layers"] if layer["content"]["kind"] == "qr"
        )
        code = qr["click"]["url"].rsplit("/", 1)[1]
        location = await scan(conn, code, at)
        assert location
        sid = parse_qs(urlsplit(location).query)["scan"][0]
        member = f"demo-member-{n + 1:02d}"
        await claim(conn, owner.id, sid, member, at + timedelta(minutes=1))
        got = await answer_scan(
            conn, owner.id, sid, member, {"q-land": str(n % 3 + 1)}, at + timedelta(minutes=2)
        )
        if got.coupon and n // 3 < 6:
            used = at + timedelta(days=1)
            use = {"code": got.coupon.code, "at": used.isoformat(), "amount": 300 + 20 * (n // 3)}
            await record_uses(conn, owner, [use], used + timedelta(hours=1))

    await _deliver(conn, line.id, screen.id, [first + timedelta(n) for n in range(7)])
    await pay_passed_days(conn, _tokyo(t - timedelta(33), 1), stripe=stripe)
    return Demo(
        links,
        key,
        ids,
        io.id,
        io.number or "",
        live_io.id,
        live_io.number or "",
        h_frozen[0].id,
    )


def _seconds(video: Path) -> float:
    """The video's length, by ffprobe: the editor measures it in the browser; a seed has none."""
    probe = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"]
    try:
        out = subprocess.run([*probe, video], capture_output=True, text=True, check=True).stdout
        return float(out)
    except (OSError, subprocess.CalledProcessError, ValueError) as e:
        raise DemoError(f"can't read the video's length (is ffprobe installed?): {e}") from None


async def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--video", type=Path, required=True)
    p.add_argument("--scan-page", default="http://localhost:8142/scan")
    args = p.parse_args(argv)
    origin = os.environ["PROMOREEL_ORIGIN"].rstrip("/")
    media = Media(Path(os.environ.get("PROMOREEL_MEDIA_DIR", "media")), origin)
    pool = await open_pool(
        os.environ["PROMOREEL_DATABASE_URL"], schema=os.environ.get("PROMOREEL_SCHEMA")
    )
    try:
        await migrate(pool)
        async with pool.connection() as conn:  # one transaction: a refusal writes nothing
            d = await seed(
                conn, media, args.video.read_bytes(), origin, datetime.now(UTC), args.scan_page,
                _seconds(args.video), stripe=stripe_from_env(origin),
                account=os.environ.get("PROMOREEL_DEMO_STRIPE_ACCOUNT"),
            )  # fmt: skip
    except DemoError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        await pool.close()
    for role, (email, link) in d.links.items():
        note = (
            "one passkey: the header switches Operator / Advertiser / Owner"
            if role == "operator"
            else "use its own browser profile"
        )
        print(f"{role}: {email} ({note})\n  passkey link (24 h): {link}")
    print(f"Demo Drug's owner key: {d.owner_key}")
    if d.io_number:
        print(f"finished campaign {d.io_number}: {origin}/ios/{d.io_id}/report")
        print(f"running campaign {d.live_io_number}: {origin}/ios/{d.live_io_id}/report")
    print(f"Front counter report: {origin}/slots/{d.slots['Front counter']}/report")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))

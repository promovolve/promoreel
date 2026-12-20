"""The operator's commands, until there is a UI: python -m promoreel slot|book|cancel ..."""

import argparse
import asyncio
import os
import sys
from datetime import date
from pathlib import Path
from uuid import UUID

from psycopg_pool import PoolTimeout

from promoreel import install, money
from promoreel.accounts import AccountError, create_passkey_link, get_user_by_email, make_operator
from promoreel.answers import K_ANONYMITY, answer_counts
from promoreel.bookings import Offer, book, cancel
from promoreel.creatives import ingest
from promoreel.dayparts import DaypartError, live
from promoreel.db import migrate, open_pool
from promoreel.media import Media
from promoreel.r2 import r2_from_env
from promoreel.integrations import create_integration
from promoreel.scans import scan_counts
from promoreel.slots import create_slot


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m promoreel")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("slot", help="make a slot; prints its id")
    s.add_argument("name")
    s.add_argument("--timezone", default="", help="default: the installation's")
    s.add_argument("--integration", type=UUID, help="the owner whose screens these are")
    s.add_argument("--placement", choices=("screen", "page"), default="page")
    r = sub.add_parser(
        "integration", help="register an owner's integration; prints its id, then its key, once"
    )
    r.add_argument("name")
    r.add_argument("scan_page", help="the owner's page a scan lands on, given ?scan=<id>")
    b = sub.add_parser("book", help="ingest a Cuelay export and book it; prints the booking id")
    b.add_argument("slot", type=UUID)
    b.add_argument("overlay_html", type=Path)
    b.add_argument("vast_xml", type=Path)
    b.add_argument("first", type=date.fromisoformat)
    b.add_argument("last", type=date.fromisoformat)
    b.add_argument(
        "--offer", help="the advertiser's offer for a member who scans, e.g. '10%% off'"
    )
    b.add_argument("--code", help="the offer's coupon code: capitals, digits and hyphens")
    b.add_argument("--valid-days", type=int, help="each member's coupon lasts this long (14)")
    b.add_argument("--survey", action="store_true", help="its QR code opens the ad's survey")
    b.add_argument("--kind", help="the kind (daypart) to book, by name; needed if it has several")
    c = sub.add_parser("cancel", help="cancel a booking")
    c.add_argument("booking", type=UUID)
    n = sub.add_parser("scans", help="QR scans per booking of the slot")
    n.add_argument("slot", type=UUID)
    a = sub.add_parser("answers", help="question-card answers and page-slot views per booking")
    a.add_argument("slot", type=UUID)
    o = sub.add_parser("operator", help="make an operator; prints the link to set up a passkey")
    o.add_argument("email")
    k = sub.add_parser("link", help="a new passkey link for an existing user (a lost passkey)")
    k.add_argument("email")
    return p


async def run(argv: list[str]) -> int:
    try:
        parser = _parser()
        args = parser.parse_args(argv)
        if args.command == "book" and args.code and not args.offer:
            parser.error("--code needs --offer")
        if args.command == "book" and args.valid_days is not None and not args.offer:
            parser.error("--valid-days needs --offer")
    except SystemExit as e:  # argparse has printed why (or the help, which is code 0)
        return 0 if e.code == 0 else 1
    url, schema = os.environ.get("PROMOREEL_DATABASE_URL"), os.environ.get("PROMOREEL_SCHEMA")
    if not url:
        print("error: set PROMOREEL_DATABASE_URL", file=sys.stderr)
        return 1
    origin = os.environ.get("PROMOREEL_ORIGIN", "").rstrip("/")
    if args.command in ("operator", "link") and not origin:
        print("error: set PROMOREEL_ORIGIN", file=sys.stderr)
        return 1
    try:
        pool = await open_pool(url, schema=schema)
    except PoolTimeout:
        print("error: cannot reach the database at PROMOREEL_DATABASE_URL", file=sys.stderr)
        return 1
    try:
        await migrate(pool)
        async with pool.connection() as conn:
            await install.load(conn)  # amounts print in its currency
            if args.command == "slot":
                print(
                    (
                        await create_slot(
                            conn, args.name, args.timezone, args.integration, args.placement
                        )
                    ).id
                )
            elif args.command in ("operator", "link"):
                if args.command == "operator":
                    user = await make_operator(conn, args.email)
                elif (user := await get_user_by_email(conn, args.email)) is None:
                    raise ValueError(f"no account for {args.email}")
                print(f"{origin}/link/{await create_passkey_link(conn, user.id)}")
            elif args.command == "integration":
                r, key = await create_integration(conn, args.name, args.scan_page)
                print(f"{r.id}\n{key}")
            elif args.command == "book":
                kind = None  # None: the slot's only kind, else "Choose a kind."
                if args.kind is not None:
                    found = [d.id for d in await live(conn, args.slot) if d.name == args.kind]
                    if not found:
                        raise DaypartError("No such kind.")
                    kind = found[0]
                media = Media(
                    Path(os.environ.get("PROMOREEL_MEDIA_DIR", "media")), "", r2=r2_from_env()
                )
                c = await ingest(conn, media, args.overlay_html, args.vast_xml)
                days = 14 if args.valid_days is None else args.valid_days
                offer = Offer(args.offer, args.code, days) if args.offer else None
                print(
                    await book(
                        conn,
                        args.slot,
                        c.sha256,
                        args.first,
                        args.last,
                        offer,
                        args.survey,
                        daypart_id=kind,
                    )
                )
            elif args.command == "scans":
                for c in await scan_counts(conn, args.slot):
                    amount = "" if c.amount is None else f", {money.amount(c.amount)}"
                    print(
                        f"{c.booking}  {c.first}..{c.last}  "
                        f"{c.scans} scans, {c.members} members, {c.used} used{amount}"
                    )
            elif args.command == "answers":
                for c in await answer_counts(conn, args.slot):
                    seen, of = (c.scans, "scans") if c.survey else (c.views, "views")
                    print(f"{c.booking}  {c.first}..{c.last}  {seen} {of}")
                    for q in c.questions:
                        n = sum(k for _, k in q.choices)
                        rate = f"{n / q.seen:.1%}" if q.seen else "—"  # skips are not answers
                        ad = f"{q.ad}: " if q.ad else ""
                        print(f"  {ad}{q.text}  {n} answered ({rate})")
                        for i, (text, k) in enumerate(q.choices):
                            use = f"  ({q.used[i]} used)" if q.used else ""
                            print(f"    {text}  {k}{use}")
                        print(f"    Skipped  {q.skips}")
                        if c.final_day:
                            print(
                                f"    Coupon use by choice shows from {c.final_day}, "
                                "when no coupon can still be used"
                            )
                        elif c.members and q.used is None:
                            print(
                                f"    Coupon use by choice shows from {K_ANONYMITY} "
                                "coupon users per choice"
                            )
            else:
                await cancel(conn, args.booking)
        return 0
    except (
        ValueError,
        OSError,
        AccountError,
    ) as e:  # SlotError, IngestError and BookingError are ValueErrors
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        await pool.close()


def main(argv: list[str]) -> int:
    return asyncio.run(run(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

from uuid import uuid4

import pytest
from psycopg_pool import AsyncConnectionPool

from psycopg import AsyncConnection

from promoreel import accounts
from promoreel.accounts import Org
from promoreel.dayparts import live
from promoreel.money import BAD_AMOUNT
from promoreel.push import CHANNEL
from promoreel.integrations import create_integration
from promoreel.slots import (
    SlotError,
    Terms,
    approve_slot,
    create_org_slot,
    create_slot,
    get_slot,
    org_slot,
    org_slots,
    parse_terms,
    reject_slot,
    slots_for_review,
    update_slot,
)

TERMS = Terms("Checkout", "Asia/Tokyo", 3, 5000, None, 100000, "screen")


async def _owner(
    conn: AsyncConnection, email: str = "r@example.com", name: str = "Shop"
) -> Org:
    u = await accounts.sign_up(conn, email=email, display_name="R", org_name=name, side="owner")
    op = await accounts.make_operator(conn, f"op-{email}")
    m = await accounts.membership(conn, u.id)
    assert m
    return await accounts.approve_org(conn, m[0].id, by=op)


async def test_create_and_get_slot(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        s = await create_slot(conn, "Snacks grid")
        assert s.name == "Snacks grid"
        assert s.timezone == "Asia/Tokyo"
        assert await get_slot(conn, s.id) == s


async def test_get_unknown_slot_is_none(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        assert await get_slot(conn, uuid4()) is None


async def test_slot_needs_a_name_and_a_real_timezone(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        with pytest.raises(SlotError):
            await create_slot(conn, "  ")
        with pytest.raises(SlotError):
            await create_slot(conn, "Snacks grid", timezone="Mars/Base")


async def test_slot_belongs_to_an_owner(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        r, _ = await create_integration(conn, "Maruetsu", "https://shop.example/scan")
        s = await create_slot(conn, "Checkout", integration_id=r.id)
        assert s.integration_id == r.id
        assert await get_slot(conn, s.id) == s
        assert (await create_slot(conn, "Snacks grid")).integration_id is None
        with pytest.raises(SlotError):
            await create_slot(conn, "Checkout", integration_id=uuid4())


def test_parse_terms() -> None:
    f = {
        "name": " Checkout ",
        "capacity": "3",
        "price_day": "¥5,000",
        "price_week": "",
        "price_month": "100,000",
        "placement": "screen",
    }
    assert parse_terms(f) == TERMS
    assert parse_terms({**f, "capacity": "３", "price_day": "１，２００"}).capacity == 3
    assert parse_terms({**f, "capacity": ""}).capacity is None  # held until set
    assert parse_terms({**f, "price_day": "１，２００"}).price_day == 1200
    for bad, msg in (
        ({"price_day": "", "price_month": ""}, "Set at least one price."),
        ({"capacity": "0"}, "Advertisers are 1 to 16."),
        ({"capacity": "17"}, "Advertisers are 1 to 16."),
        ({"capacity": "11", "own_every": "1"}, "Advertisers are 1 to 10."),
        ({"own_every": "x"}, "Yours plays after every 1 to 4 ads."),
        ({"capacity": "x"}, "Advertisers are 1 to 16."),
        ({"timezone": "Mars/Base"}, "Not a timezone."),
        ({"name": " "}, "A slot needs a name."),
        ({"price_day": "abc"}, BAD_AMOUNT),
        ({"placement": ""}, "Choose Screen or Web page."),
        ({"placement": "kiosk"}, "Choose Screen or Web page."),
    ):
        with pytest.raises(SlotError) as e:
            parse_terms({**f, **bad})
        assert str(e.value) == msg


async def test_an_owners_slot_starts_pending(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _owner(conn)
        s = await create_org_slot(conn, org, TERMS)
        assert s.status == "pending" and s.org_id == org.id and s.integration_id is None
        [dp] = await live(conn, s.id)
        assert (dp.positions, dp.price_day, dp.price_week, dp.price_month) == (
            3, 5000, None, 100000,
        )  # fmt: skip
        assert await org_slots(conn, org.id) == [s]
        assert await org_slot(conn, org.id, s.id) == s


async def test_update_slot_only_for_the_owner(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org, other = await _owner(conn), await _owner(conn, "o@example.com", "Other")
        s = await create_org_slot(conn, org, TERMS)
        assert await update_slot(conn, other.id, s.id, "Aisle", "Asia/Tokyo") is None
        assert await get_slot(conn, s.id) == s
        assert await org_slot(conn, other.id, s.id) is None
        u = await update_slot(conn, org.id, s.id, "Aisle", "Europe/London")
        assert u and (u.name, u.timezone) == ("Aisle", "Europe/London")
        assert u.status == "pending"


async def test_update_slot_resubmits_a_rejected_slot(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _owner(conn)
        s = await create_org_slot(conn, org, TERMS)
        await reject_slot(conn, s.id, "Too small")
        u = await update_slot(conn, org.id, s.id, "Checkout", "Asia/Tokyo")
        assert u and u.status == "pending" and u.reject_reason == ""
        await approve_slot(conn, s.id)
        u = await update_slot(conn, org.id, s.id, "Checkout", "Asia/Tokyo")
        assert u and u.status == "active"


async def test_approve_and_reject_slot(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        org = await _owner(conn)
        a = await create_org_slot(conn, org, TERMS)
        b = await create_org_slot(conn, org, TERMS)
        assert (await approve_slot(conn, a.id)).status == "active"
        with pytest.raises(SlotError, match="Already decided."):
            await approve_slot(conn, a.id)
        with pytest.raises(SlotError, match="Enter a reason."):
            await reject_slot(conn, b.id, " ")
        r = await reject_slot(conn, b.id, "Too small")
        assert r.status == "rejected" and r.reject_reason == "Too small"
        with pytest.raises(SlotError, match="Already decided."):
            await reject_slot(conn, b.id, "again")


async def test_cli_slots_are_active_and_unowned(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        s = await create_slot(conn, "Snacks grid")
        assert (s.status, s.org_id) == ("active", None)
        [dp] = await live(conn, s.id)
        assert (dp.name, dp.positions, dp.price_day, dp.price_week, dp.price_month) == (
            "All day", 1, None, None, None,
        )  # fmt: skip


async def test_slots_for_review_pending_first(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        a, b = (
            await _owner(conn, "a@example.com", "Alpha"),
            await _owner(conn, "b@example.com", "Beta"),
        )
        old = await create_org_slot(conn, a, TERMS)
        await approve_slot(conn, old.id)
        new = await create_org_slot(conn, b, TERMS)
        await create_slot(conn, "CLI")  # unowned: not listed
        assert [(s.id, n) for s, n in await slots_for_review(conn)] == [
            (new.id, "Beta"),
            (old.id, "Alpha"),
        ]


def test_a_new_slot_must_declare_its_type() -> None:
    with pytest.raises(SlotError, match="Choose Screen or Web page"):
        parse_terms({"name": "X", "price_day": "100"})


async def test_a_slot_is_a_page_unless_made_a_screen(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        assert (await create_slot(conn, "Shop page")).placement == "page"
        assert (await create_slot(conn, "Till", placement="screen")).placement == "screen"


async def test_deciding_a_slot_tells_its_screens(pool: AsyncConnectionPool, db_url: str) -> None:
    async with await AsyncConnection.connect(db_url, autocommit=True) as ear:
        await ear.execute(f"listen {CHANNEL}")

        async def heard() -> list[str]:
            return [n.payload async for n in ear.notifies(timeout=1, stop_after=1)]

        async with pool.connection() as conn:
            org = await _owner(conn)
            a = await create_org_slot(conn, org, TERMS)
            b = await create_org_slot(conn, org, TERMS)
        assert await heard() == []  # a new slot has no screen to tell
        async with pool.connection() as conn:
            await approve_slot(conn, a.id)
        assert await heard() == [str(a.id)]
        async with pool.connection() as conn:
            await reject_slot(conn, b.id, "Too small")
        assert await heard() == [str(b.id)]
        async with pool.connection() as conn:  # the owner's edit: back to pending
            await update_slot(conn, org.id, b.id, "Checkout", "Asia/Tokyo")
        assert await heard() == [str(b.id)]
        async with pool.connection() as conn:  # another org's edit changes nothing: nobody told
            await update_slot(conn, uuid4(), a.id, "Checkout", "Asia/Tokyo")
        assert await heard() == []

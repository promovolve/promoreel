"""0049: the database says advertiser, owner, venue and integration, and keeps every row. The rows
before it are written in raw SQL with the old names: the app's own code no longer knows them."""

import shutil
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest

from promoreel.db import migrate, open_pool


async def test_0049_renames_tables_and_columns_and_keeps_every_row(
    db_url: str, bare_schema: str, tmp_path: Path
) -> None:
    src = Path(migrate.__code__.co_filename).parent / "migrations"
    for f in src.glob("*.sql"):
        if f.name < "0049":
            shutil.copy(f, tmp_path)
    p = await open_pool(db_url, schema=bare_schema)
    try:
        await migrate(p, tmp_path)
        async with p.connection() as conn:

            async def one(sql: LiteralString, *args: object) -> Any:
                cur = await conn.execute(sql, args)
                row = await cur.fetchone()
                assert row
                return row[0] if len(row) == 1 else tuple(row)

            org = await one("insert into orgs (name, side) values ('Mart', 'both') returning id")
            integration = await one(
                "insert into retailers (name, scan_page, key_hash, org_id)"
                " values ('Mart', 'https://mart.example/scan', 'h', %s) returning id",
                org,
            )
            await conn.execute(
                "insert into retailer_accounts (org_id, account) values (%s, 'acct_1')", (org,)
            )
            await conn.execute(
                "insert into brand_cards (org_id, customer, brand) values (%s, 'cus_1', 'visa')",
                (org,),
            )
            venue = await one(
                "insert into stores (org_id, name) values (%s, 'Shibuya') returning id", org
            )
            slot = await one(
                "insert into slots (name, org_id, retailer_id) values ('Till', %s, %s)"
                " returning id",
                org, integration,
            )  # fmt: skip
            screen = await one(
                "insert into screens (slot_id, store_id, token_hash) values (%s, %s, 't')"
                " returning id",
                slot, venue,
            )  # fmt: skip
            io = await one(
                "insert into ios (brand_id, retailer_org_id) values (%s, %s) returning id",
                org,
                org,
            )
            await conn.execute(
                "insert into stripe_payouts (id, retailer_org_id, amount)"
                " values ('po_1', %s, 100)",
                (org,),
            )
            owner = await one(
                "insert into orgs (name, side) values ('Hall', 'retailer') returning id"
            )
            user = await one("insert into users (email) values ('o@example.com') returning id")
            await conn.execute(
                "insert into sessions (token_hash, user_id, side) values ('s', %s, 'retailer')",
                (user,),
            )
            asked = await one(
                "insert into side_requests (org_id, side) values (%s, 'brand') returning id", owner
            )
        shutil.copy(src / "0049_general_names.sql", tmp_path)
        assert await migrate(p, tmp_path) == ["0049_general_names.sql"]
        async with p.connection() as conn:
            assert await one("select count(*) from integrations where id = %s", integration) == 1
            assert (
                await one("select card_brand from advertiser_cards where org_id = %s", org)
                == "visa"
            )
            assert await one("select advertiser_id, owner_org_id from ios where id = %s", io) == (
                org,
                org,
            )
            assert await one("select integration_id from slots where id = %s", slot) == integration
            assert await one("select venue_id from screens where id = %s", screen) == venue
            assert await one("select count(*) from venues where id = %s", venue) == 1
            assert await one("select count(*) from owner_accounts where org_id = %s", org) == 1
            assert await one("select owner_org_id from stripe_payouts where id = 'po_1'") == org
            assert await one("select side from orgs where id = %s", owner) == "owner"
            assert await one("select side from orgs where id = %s", org) == "both"
            assert await one("select side from sessions where token_hash = 's'") == "owner"
            assert await one("select side from side_requests where id = %s", asked) == "advertiser"
            with pytest.raises(psycopg.errors.CheckViolation):
                await conn.execute("update orgs set side = 'retailer' where id = %s", (owner,))
    finally:
        await p.close()

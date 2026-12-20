from pathlib import Path

import pytest
from psycopg_pool import AsyncConnectionPool

from exports import MP4, creative, make_export, vast
from promoreel.creatives import IngestError, get_creative, ingest
from promoreel.media import Media


def media(tmp_path: Path) -> Media:
    return Media(tmp_path / "media", "http://media.test")


async def test_ingest_reads_the_export(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    overlay, tag = make_export(tmp_path / "export")
    async with pool.connection() as conn:
        c = await ingest(conn, media(tmp_path), overlay, tag)
        assert c.video_url == MP4
        assert c.click_through == "https://advertiser.example/"
        assert c.ad_parameters == '{"skipOffset":5}'
        assert c.creative["layers"][2] == creative()["layers"][2]
        assert await get_creative(conn, c.sha256) == c


async def test_assets_are_stored_by_hash_and_paths_rewritten(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    overlay, tag = make_export(tmp_path / "export")
    m = media(tmp_path)
    async with pool.connection() as conn:
        c = await ingest(conn, m, overlay, tag)
    logo = c.creative["layers"][0]["content"]["src"]
    assert logo.startswith("/media/assets/") and logo.endswith(".png")  # no origin: it may move
    assert (m.root / "assets" / logo.rsplit("/", 1)[1]).read_bytes() == b"PNG-logo"
    assert c.creative["layers"][1]["content"]["src"] == "https://cdn.example/x.png"
    font = c.creative["fonts"][0]["src"]
    assert font.startswith("/media/assets/") and font.endswith(".ttf")
    assert (m.root / "assets" / font.rsplit("/", 1)[1]).read_bytes() == b"TTF-brand"


async def test_ingesting_twice_is_one_row(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    overlay, tag = make_export(tmp_path / "export")
    async with pool.connection() as conn:
        a = await ingest(conn, media(tmp_path), overlay, tag)
        b = await ingest(conn, media(tmp_path), overlay, tag)
        assert a.sha256 == b.sha256
        cur = await conn.execute("select count(*) from creatives")
        assert await cur.fetchone() == (1,)


async def test_strings_keep_lt_and_script_end(pool: AsyncConnectionPool, tmp_path: Path) -> None:
    text = {"id": "t", "content": {"kind": "text", "text": "a</script>b <3"}}
    overlay, tag = make_export(tmp_path / "export", creative(layers=[text]))
    async with pool.connection() as conn:
        c = await ingest(conn, media(tmp_path), overlay, tag)
    assert c.creative["layers"][0]["content"]["text"] == "a</script>b <3"


@pytest.mark.parametrize("src", ["assets/../../secret", "/etc/passwd", "assets/x.exe"])
async def test_refuses_paths_outside_assets(
    pool: AsyncConnectionPool, tmp_path: Path, src: str
) -> None:
    bad = {"id": "i", "content": {"kind": "image", "src": src}}
    overlay, tag = make_export(tmp_path / "export", creative(layers=[bad]))
    async with pool.connection() as conn:
        with pytest.raises(IngestError, match=r"layers\[0\]\.content\.src"):
            await ingest(conn, media(tmp_path), overlay, tag)


@pytest.mark.parametrize("id", ["Card 1", "", "x" * 65, None])
async def test_refuses_a_question_card_whose_answers_cant_be_counted(
    pool: AsyncConnectionPool, tmp_path: Path, id: object
) -> None:
    q = {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}
    overlay, tag = make_export(tmp_path / "export", creative(layers=[{"id": id, "content": q}]))
    async with pool.connection() as conn:
        with pytest.raises(IngestError, match=r"layers\[0\]\.id"):
            await ingest(conn, media(tmp_path), overlay, tag)


async def test_a_card_with_the_editors_ids_is_kept(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    q = {"kind": "card", "question": "Tried it?", "choices": ["Yes", "No"]}
    other = {"id": "Not a card id", "content": {"kind": "text", "text": "Hi"}}
    overlay, tag = make_export(
        tmp_path / "export", creative(layers=[{"id": "card-3", "content": q}, other])
    )
    async with pool.connection() as conn:
        assert (await ingest(conn, media(tmp_path), overlay, tag)).creative["layers"][0][
            "id"
        ] == "card-3"


async def test_refuses_an_export_without_creative_or_mp4(
    pool: AsyncConnectionPool, tmp_path: Path
) -> None:
    async with pool.connection() as conn:
        overlay, tag = make_export(tmp_path / "a", script=False)
        with pytest.raises(IngestError, match="creative"):
            await ingest(conn, media(tmp_path), overlay, tag)
        overlay, tag = make_export(tmp_path / "b", vast_xml=vast(mp4=None))
        with pytest.raises(IngestError, match="MediaFile"):
            await ingest(conn, media(tmp_path), overlay, tag)


@pytest.mark.parametrize(
    ("xml", "field"),
    [
        (vast(mp4="{{BASE}}clip.mp4"), "MediaFile"),
        (vast(click="javascript:alert(1)"), "ClickThrough"),
    ],
)
async def test_refuses_a_video_or_click_through_that_is_not_http(
    pool: AsyncConnectionPool, tmp_path: Path, xml: str, field: str
) -> None:
    overlay, tag = make_export(tmp_path / "export", vast_xml=xml)
    async with pool.connection() as conn:
        with pytest.raises(IngestError, match=field):
            await ingest(conn, media(tmp_path), overlay, tag)

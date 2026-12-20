# ruff: noqa: N803  (the stub takes boto3's keyword names)
import base64
import hashlib
import time
from pathlib import Path
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from promoreel.assets import (
    BAD_SVG,
    FOREIGN_SVG,
    MAX_ASSET,
    AssetError,
    check,
    put_content_type,
    register,
    registered,
)
from promoreel.media import Media
from promoreel.r2 import R2, r2_from_env

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
FILES = {
    "png": PNG,
    "jpg": b"\xff\xd8\xff\xe0JFIF",
    "jpeg": b"\xff\xd8\xff\xe0JFIF",
    "webp": b"RIFF\x10\x00\x00\x00WEBPVP8 ",
    "woff2": b"wOF2\x00\x01",
    "ttf": b"\x00\x01\x00\x00\x00\x0a",
    "svg": b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>',
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def svg(inner: str, attrs: str = "") -> bytes:
    ns = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
    return f"<svg {ns} {attrs}>{inner}</svg>".encode()


def refused(data: bytes, message: str | None = None) -> None:
    with pytest.raises(AssetError) as e:
        check(data, sha(data), "svg")
    if message:
        assert str(e.value) == message


def test_check_accepts_real_files() -> None:
    for ext, data in FILES.items():
        check(data, sha(data), ext)
    check(b"true\x00", sha(b"true\x00"), "ttf")


def test_check_refuses_mismatch() -> None:
    data = FILES["png"]
    with pytest.raises(AssetError, match="doesn't match"):
        check(data, sha(b"other"), "png")
    html = b"<html>"
    with pytest.raises(AssetError, match="doesn't match"):
        check(html, sha(html), "png")
    with pytest.raises(AssetError, match="doesn't match"):
        check(b"OTTO\x00", sha(b"OTTO\x00"), "ttf")
    with pytest.raises(AssetError, match="doesn't match"):
        check(b"RIFF\x10\x00\x00\x00WAVE", sha(b"RIFF\x10\x00\x00\x00WAVE"), "webp")
    big = b"\x89PNG\r\n\x1a\n" + b"0" * MAX_ASSET
    with pytest.raises(AssetError, match="larger than 10 MB"):
        check(big, sha(big), "png")
    with pytest.raises(AssetError, match="Only PNG"):
        check(data, sha(data), "gif")
    with pytest.raises(AssetError, match="Only PNG"):
        check(data, sha(data), "PNG")


def test_svg_rule() -> None:
    msg = BAD_SVG
    for bad in (
        "<script>alert(1)</script>",
        "<svg:script xmlns:svg='http://www.w3.org/2000/svg'>x</svg:script>",
        "<foreignObject><div/></foreignObject>",
        "<ForeignObject/>",
        '<rect onload="x()"/>',
        '<rect ONCLICK="x()"/>',
        '<a href="javascript:alert(1)"/>',
        '<a href="  JaVaScRiPt:alert(1)"/>',
        '<a xlink:href="https://x"/>',
        '<a href="//x.example/a"/>',
        '<image href="http://x/a.png"/>',
        '<rect style="fill:url(https://x/a)"/>',
        '<rect fill="url(https://x/a)"/>',
        '<rect style="fill:u\\72l(https://x/a)"/>',
        "<style>@import 'https://x/a.css';</style>",
        "<style>a{background:url(https://x/a.png)}</style>",
        '<set attributeName="href" to="javascript:alert(1)"/>',
        '<set attributeName="xlink:href" to="javascript:alert(1)"/>',
        '<set attributeName="XLINK:HREF" to="javascript:alert(1)"/>',
        '<animate attributeName="onclick" values="x"/>',
    ):
        refused(svg(bad), msg)
    refused(svg("", 'onload="x()"'), msg)
    refused(svg("<a href='#a'/><a href='https://x'/>"), msg)
    for ok in (
        '<a href="#a"/>',
        '<use xlink:href="#a"/>',
        '<image href="data:image/png;base64,AAAA"/>',
        '<rect style="fill:url(#g)"/>',
        "<rect fill=\"url( '#g' )\"/>",
        "<style>a{fill:url(#g)}</style>",
    ):
        d = svg(ok)
        check(d, sha(d), "svg")


def test_svg_namespaces() -> None:
    probe = (
        b'<h:svg xmlns:h="http://www.w3.org/1999/xhtml">'
        b'<h:iframe src="javascript:alert(document.domain)"/></h:svg>'
    )
    refused(probe, FOREIGN_SVG)
    refused(b"<svg><rect/></svg>", FOREIGN_SVG)  # no xmlns: not an image/svg+xml document
    refused(svg('<rect xmlns:x="urn:x" x:y="1"/>'), FOREIGN_SVG)
    refused(svg('<p xmlns="http://www.w3.org/1999/xhtml">x</p>'), FOREIGN_SVG)
    refused(svg('<math xmlns="http://www.w3.org/1998/Math/MathML"/>'), FOREIGN_SVG)
    d = svg('<rect xml:space="preserve"/>')
    check(d, sha(d), "svg")


INKSCAPE = (
    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
    ' xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"'
    ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
    ' xmlns:cc="http://creativecommons.org/ns#" xmlns:dc="http://purl.org/dc/elements/1.1/"'
    ' inkscape:version="1.2" sodipodi:docname="logo.svg">'
    '<sodipodi:namedview id="nv" inkscape:zoom="2"/>'
    '<g inkscape:label="Layer 1" inkscape:groupmode="layer"><rect width="1" height="1"/></g>'
    '<metadata><rdf:RDF><cc:Work rdf:about=""><dc:format>image/svg+xml</dc:format>'
    "<dc:title>Logo</dc:title></cc:Work></rdf:RDF></metadata></svg>"
)


def test_svg_from_inkscape_passes() -> None:
    d = INKSCAPE.encode()
    check(d, sha(d), "svg")
    # the usual refusals still apply to the allowed namespaces' neighbours
    refused(INKSCAPE.replace("<rect", '<rect onload="x()"').encode(), BAD_SVG)
    refused(INKSCAPE.replace("<sodipodi:namedview", "<sodipodi:script").encode(), BAD_SVG)
    refused(INKSCAPE.replace("</svg>", "<script/></svg>").encode(), BAD_SVG)


def test_svg_metadata_namespaces_only_inside_metadata() -> None:
    rdf = 'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
    refused(svg(f"<rdf:RDF {rdf}/>"), FOREIGN_SVG)
    refused(svg(f'<rect {rdf} rdf:about=""/>'), FOREIGN_SVG)
    d = svg(f'<metadata><rdf:RDF {rdf} rdf:about=""/></metadata>')
    check(d, sha(d), "svg")


def test_svg_refused_before_parsing() -> None:
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><svg>&b;&b;&b;</svg>'
    )
    t = time.monotonic()
    refused(bomb, FOREIGN_SVG)
    refused(b"<!doctype svg><svg/>", FOREIGN_SVG)
    refused(b"<!eNtItY x 'y'><svg/>")
    assert time.monotonic() - t < 1


def test_svg_not_svg() -> None:
    m = "The file doesn't match its name."
    refused(b"<html/>", m)
    refused(b"<svg", m)
    refused(b"\xff\xfe<\x00s\x00v\x00g\x00/\x00>\x00", m)
    refused(b"", m)
    refused(("<svg>" * 100000).encode())  # deep nesting does not blow up


def test_put_content_type() -> None:
    assert put_content_type("svg") == "application/octet-stream"
    assert put_content_type("png") == "image/png"
    assert put_content_type("ttf") == "font/ttf"


def test_r2_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    names = [
        "PROMOREEL_R2_ACCOUNT_ID",
        "PROMOREEL_R2_ACCESS_KEY_ID",
        "PROMOREEL_R2_SECRET_ACCESS_KEY",
        "PROMOREEL_R2_BUCKET",
        "PROMOREEL_R2_PUBLIC_URL",
    ]
    for n in names:
        monkeypatch.delenv(n, raising=False)
    assert r2_from_env() is None
    monkeypatch.setenv(names[0], "acct")
    monkeypatch.setenv(names[1], "key")
    with pytest.raises(
        ValueError,
        match="incomplete, missing: PROMOREEL_R2_SECRET_ACCESS_KEY, "
        "PROMOREEL_R2_BUCKET, PROMOREEL_R2_PUBLIC_URL",
    ):
        r2_from_env()
    monkeypatch.setenv(names[2], "secret")
    monkeypatch.setenv(names[3], "b")
    monkeypatch.setenv(names[4], "https://cdn.example/")
    r2 = r2_from_env()
    assert r2 and (r2.bucket, r2.public_url) == ("b", "https://cdn.example")


class Stub:
    """Same method names as boto3's S3 client; objects live in a dict."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.hooks: dict[str, Any] = {}  # "get_object" / "iter_end": called as the object is read
        self.sizes: dict[str, int] = {}  # head_object overrides

    def generate_presigned_url(self, ClientMethod: str, **kw: Any) -> str:
        self.calls.append(("generate_presigned_url", {"ClientMethod": ClientMethod, **kw}))
        return f"https://r2.example/{kw['Params']['Key']}?signed"

    def get_object(self, Bucket: str, Key: str, **kw: Any) -> Any:
        from botocore.exceptions import ClientError

        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        self.hooks.get("get_object", lambda: None)()
        if "IfMatch" in kw and kw["IfMatch"] != self.etag(Key):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")
        data = self.objects[Key][0]
        calls = self.calls
        hooks = self.hooks

        class Body:
            def read(self, n: int = -1) -> bytes:
                if n < 0:
                    calls.append(("read_unlimited", {}))
                return data if n < 0 else data[:n]

            def iter_chunks(self, size: int) -> Any:
                calls.append(("iter_chunks", {"size": size}))
                for i in range(0, len(data), size):
                    yield data[i : i + size]
                hooks.get("iter_end", lambda: None)()

        return {"Body": Body()}

    def head_object(self, Bucket: str, Key: str) -> Any:
        from botocore.exceptions import ClientError

        self.calls.append(("head_object", {"Key": Key}))
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {
            "ContentLength": self.sizes.get(Key, len(self.objects[Key][0])),
            "ETag": self.etag(Key),
        }

    def etag(self, key: str) -> str:
        return '"' + hashlib.md5(self.objects[key][0]).hexdigest() + '"'

    def copy_object(self, **kw: Any) -> None:
        from botocore.exceptions import ClientError

        assert kw["Bucket"] == "bkt" and kw["CopySource"]["Bucket"] == "bkt"
        if kw["CopySourceIfMatch"] != self.etag(kw["CopySource"]["Key"]):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "CopyObject")
        keys = ("Key", "ContentType", "ContentDisposition", "MetadataDirective")
        self.calls.append(
            ("copy_object", {k: kw[k] for k in keys} | {"Source": kw["CopySource"]["Key"]})
        )
        self.objects[kw["Key"]] = (self.objects[kw["CopySource"]["Key"]][0], kw["ContentType"])

    def put_object(
        self, Bucket: str, Key: str, Body: bytes, ContentType: str, ContentDisposition: str
    ) -> None:
        assert ContentDisposition == "attachment"
        self.calls.append(("put_object", {"Key": Key, "ContentType": ContentType}))
        self.objects[Key] = (Body, ContentType)

    def delete_object(self, Bucket: str, Key: str) -> None:
        self.calls.append(("delete_object", {"Key": Key}))
        self.objects.pop(Key, None)


def test_r2_methods() -> None:
    s = Stub()
    r2 = R2(s, "bkt", "https://cdn.example")
    url = r2.presign_put("assets/a.png", "image/png", 5)
    assert url == "https://r2.example/assets/a.png?signed"
    assert s.calls[0] == (
        "generate_presigned_url",
        {
            "ClientMethod": "put_object",
            "Params": {
                "Bucket": "bkt",
                "Key": "assets/a.png",
                "ContentType": "image/png",
                "ContentLength": 5,
            },
            "ExpiresIn": 600,
        },
    )
    assert r2.get("assets/a.png") is None  # missing is None, not an error
    r2.put("assets/a.png", b"abc", "image/png")
    assert r2.get("assets/a.png") == b"abc"
    assert r2.get("assets/a.png", limit=2) == b"ab"
    r2.delete("assets/a.png")
    assert r2.get("assets/a.png") is None


def test_media_absolute_uses_r2_public_url(tmp_path: Path) -> None:
    c = {"layers": [{"content": {"kind": "image", "src": "/media/assets/x.png"}}]}
    on = Media(tmp_path, "https://app.example", r2=R2(Stub(), "b", "https://cdn.example"))
    got = on.absolute(c)
    assert got["layers"][0]["content"]["src"] == "https://cdn.example/assets/x.png"
    off = Media(tmp_path, "https://app.example").absolute(c)
    assert off["layers"][0]["content"]["src"] == "https://app.example/media/assets/x.png"


def test_media_put_writes_to_r2_too(tmp_path: Path) -> None:
    s = Stub()
    m = Media(tmp_path, "https://app.example", r2=R2(s, "b", "https://cdn.example"))
    path = m.put(b"wOF2abc", "woff2")
    assert path == f"/media/assets/{sha(b'wOF2abc')}.woff2"
    assert s.objects[f"assets/{sha(b'wOF2abc')}.woff2"] == (b"wOF2abc", "font/woff2")


async def test_register_is_idempotent(pool: AsyncConnectionPool) -> None:
    h = "a" * 64
    async with pool.connection() as conn:
        assert not await registered(conn, h, "png")
        await register(conn, h, "png")
        await register(conn, h, "png")
        assert await registered(conn, h, "png")
        assert not await registered(conn, h, "jpg")


async def test_r2_register_video_gone_mid_register(
    pool: AsyncConnectionPool, db_url: str, schema: str, tmp_path: Path
) -> None:
    from test_ad_routes import MP4, advertiser, login, r2_ui

    u, _ = await advertiser(pool, "a@example.com")
    stub = Stub()
    up = "4" * 32
    stub.objects[f"uploads/{up}"] = (MP4, "application/octet-stream")
    head = stub.head_object

    def head_then_drop(Bucket: str, Key: str) -> Any:
        found = head(Bucket, Key)
        del stub.objects[Key]  # the staged video vanishes after head_object succeeded
        return found

    stub.head_object = head_then_drop
    async with r2_ui(db_url, schema, tmp_path, stub) as http:
        http.headers["Accept-Language"] = "en"
        await login(pool, http, u)
        r = await http.post(
            "/api/assets/register", json={"sha256": sha(MP4), "ext": "mp4", "upload": up}
        )
    assert (r.status_code, r.json()) == (400, {"error": "The upload didn't arrive. Try again."})
    async with pool.connection() as conn:
        assert not await registered(conn, sha(MP4), "mp4")

"""Cloudflare R2 (S3 API) for advertisers' assets: the browser PUTs to a presigned URL."""

import os
from dataclasses import dataclass
from collections.abc import Iterator
from typing import Any

from botocore.exceptions import ClientError

R2_VARS = (
    "PROMOREEL_R2_ACCOUNT_ID",
    "PROMOREEL_R2_ACCESS_KEY_ID",
    "PROMOREEL_R2_SECRET_ACCESS_KEY",
    "PROMOREEL_R2_BUCKET",
    "PROMOREEL_R2_PUBLIC_URL",
)


@dataclass(frozen=True)
class R2:
    client: Any  # a boto3 S3 client; a stub in tests
    bucket: str
    public_url: str  # where browsers read the bucket, no trailing slash

    def presign_put(self, key: str, content_type: str, length: int) -> str:
        """A PUT URL for 10 minutes; R2 refuses a PUT whose type or length differs."""
        url: str = self.client.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": content_type,
                "ContentLength": length,
            },
            ExpiresIn=600,
        )
        return url

    def get(self, key: str, limit: int | None = None) -> bytes | None:
        """The object (at most `limit` bytes of it), or None when there is none."""
        try:
            body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
        data: bytes = body.read() if limit is None else body.read(limit)
        return data

    def head(self, key: str) -> tuple[int, str] | None:
        """The object's length and ETag, or None when there is none."""
        try:
            h = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
        return int(h["ContentLength"]), str(h["ETag"])

    def chunks(self, key: str, etag: str) -> Iterator[bytes]:
        """The object in 1 MiB pieces, never all in memory; ClientError 412 if it changed."""
        body = self.client.get_object(Bucket=self.bucket, Key=key, IfMatch=etag)["Body"]
        yield from body.iter_chunks(1 << 20)

    def copy(self, src_key: str, dst_key: str, content_type: str, etag: str) -> None:
        """Server-side copy of the object as it had `etag`; no bytes pass through here."""
        self.client.copy_object(
            Bucket=self.bucket,
            Key=dst_key,
            CopySource={"Bucket": self.bucket, "Key": src_key},
            CopySourceIfMatch=etag,
            ContentType=content_type,
            ContentDisposition="attachment",
            MetadataDirective="REPLACE",
        )

    def put(self, key: str, data: bytes, content_type: str) -> None:
        # attachment: <img> and @font-face ignore it, opening the URL itself downloads
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            ContentDisposition="attachment",
        )

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


def r2_from_env() -> R2 | None:
    """R2 when all five settings are set, None (disk) when none are; some is a startup error."""
    e = os.environ
    if not any(e.get(k) for k in R2_VARS):
        return None
    missing = [k for k in R2_VARS if not e.get(k)]
    if missing:
        raise ValueError(f"R2 settings are incomplete, missing: {', '.join(missing)}")
    import boto3

    client = boto3.client(  # pyright: ignore[reportUnknownMemberType]
        "s3",
        endpoint_url=f"https://{e['PROMOREEL_R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=e["PROMOREEL_R2_ACCESS_KEY_ID"],
        aws_secret_access_key=e["PROMOREEL_R2_SECRET_ACCESS_KEY"],
        region_name="auto",
    )
    return R2(client, e["PROMOREEL_R2_BUCKET"], e["PROMOREEL_R2_PUBLIC_URL"].rstrip("/"))

"""Report storage on S3-compatible object storage (MinIO locally, S3/R2 in prod).

Layout, tenant-prefixed so a bucket policy or a lifecycle rule can target one
tenant::

    tenants/{tenant_id}/runs/{run_id}/input.json    the request, for reproducibility
    tenants/{tenant_id}/runs/{run_id}/report.json
    tenants/{tenant_id}/runs/{run_id}/report.md
    tenants/{tenant_id}/runs/{run_id}/report.html

``runs.report_key`` stores the ``.../runs/{run_id}/`` prefix of the bundle.
"""

from __future__ import annotations

import json
import uuid
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .settings import Settings, get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

REPORT_FORMATS: dict[str, tuple[str, str]] = {
    "json": ("report.json", "application/json; charset=utf-8"),
    "md": ("report.md", "text/markdown; charset=utf-8"),
    "html": ("report.html", "text/html; charset=utf-8"),
}
_INPUT_NAME = "input.json"


class ReportNotFound(LookupError):
    """The requested object does not exist in the bucket."""


def run_prefix(tenant_id: uuid.UUID, run_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/runs/{run_id}/"


def _client(settings: Settings, endpoint_url: str | None) -> S3Client:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=30,
        ),
    )


class ReportStore:
    """Reads and writes run bundles. Every method takes the tenant explicitly."""

    def __init__(self, settings: Settings) -> None:
        self._bucket = settings.s3_bucket
        self._ttl = settings.report_url_ttl_seconds
        self._client = _client(settings, settings.s3_endpoint_url)
        # Signing is offline, so a second client pointed at the public endpoint
        # yields URLs a customer can reach even when we talk to the store over
        # a private hostname (``minio:9000`` inside docker-compose).
        public = settings.s3_public_endpoint_url or settings.s3_endpoint_url
        self._signer = _client(settings, public)

    # -- lifecycle -------------------------------------------------------

    def ensure_bucket(self) -> None:
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._client.create_bucket(Bucket=self._bucket)

    # -- writes ----------------------------------------------------------

    def _put(self, key: str, body: bytes, content_type: str) -> None:
        self._client.put_object(Bucket=self._bucket, Key=key, Body=body, ContentType=content_type)

    def put_input(self, tenant_id: uuid.UUID, run_id: uuid.UUID, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._put(run_prefix(tenant_id, run_id) + _INPUT_NAME, body, "application/json")

    def put_report_bundle(
        self, tenant_id: uuid.UUID, run_id: uuid.UUID, *, md: str, json_text: str, html: str
    ) -> str:
        """Write all three formats and return the bundle prefix for ``runs.report_key``."""
        prefix = run_prefix(tenant_id, run_id)
        for fmt, text in (("json", json_text), ("md", md), ("html", html)):
            name, content_type = REPORT_FORMATS[fmt]
            self._put(prefix + name, text.encode("utf-8"), content_type)
        return prefix

    # -- reads -----------------------------------------------------------

    def _get(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise ReportNotFound(key) from None
            raise
        return response["Body"].read()

    def get_input(self, tenant_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self._get(run_prefix(tenant_id, run_id) + _INPUT_NAME))
        return data

    def get_report(self, tenant_id: uuid.UUID, run_id: uuid.UUID, fmt: str) -> tuple[bytes, str]:
        """The report body and its content type."""
        name, content_type = REPORT_FORMATS[fmt]
        return self._get(run_prefix(tenant_id, run_id) + name), content_type

    def signed_report_url(self, tenant_id: uuid.UUID, run_id: uuid.UUID, fmt: str) -> str:
        name, _ = REPORT_FORMATS[fmt]
        return self._signer.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": run_prefix(tenant_id, run_id) + name},
            ExpiresIn=self._ttl,
        )

    def ping(self) -> None:
        self._client.head_bucket(Bucket=self._bucket)


@lru_cache
def get_report_store() -> ReportStore:
    return ReportStore(get_settings())

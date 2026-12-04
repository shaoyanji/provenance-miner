"""Runtime configuration. Every value comes from the environment.

There are deliberately no defaults for credentials or connection strings: a
service that starts with a guessed database URL is worse than one that refuses
to start. ``.env.example`` documents every variable.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # -- connections (required) ----------------------------------------
    database_url: str
    redis_url: str
    s3_endpoint_url: str | None = None  # None means real AWS S3
    s3_public_endpoint_url: str | None = None  # host clients use for signed URLs
    s3_region: str = "us-east-1"
    s3_bucket: str
    s3_access_key_id: str
    s3_secret_access_key: str

    # -- behaviour ------------------------------------------------------
    log_level: str = "INFO"
    queue_name: str = "runs"
    run_timeout_seconds: int = Field(default=300, ge=1)
    report_url_ttl_seconds: int = Field(default=900, ge=1)
    max_body_bytes: int = Field(default=8_000_000, ge=1)
    max_candidates_per_run: int = Field(default=5_000, ge=1)
    max_source_urls_per_run: int = Field(default=50, ge=1)
    # How many claims one fetched page may contribute. Used to reserve quota
    # for URL-sourced runs, which have no candidates at submit time.
    max_claims_per_page: int = Field(default=20, ge=1)
    # A run row is committed before its job is enqueued. If the API dies in
    # between, the row stays queued and keeps reserving quota; the reaper fails
    # anything queued longer than this.
    stale_queued_run_seconds: int = Field(default=900, ge=60)

    # -- billing (optional: without a secret key the billing endpoints are off) --
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_api_base: str | None = None  # only set to point at stripe-mock
    stripe_meter_event_name: str = "pm_claims"
    # Where Stripe sends the customer back to after checkout or the portal.
    billing_return_url: str = "http://localhost:8000/"

    # -- worker fetching -------------------------------------------------
    fetch_cache_dir: str = "/tmp/provminer-cache"  # noqa: S108 - overridable scratch dir
    fetch_cache_ttl_seconds: int = Field(default=3600, ge=0)
    fetch_min_interval_seconds: float = Field(default=1.0, ge=0)
    fetch_timeout_seconds: float = Field(default=15.0, gt=0)
    fetch_max_bytes: int = Field(default=5_000_000, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # populated from the environment

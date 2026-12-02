"""API behaviour against real Postgres, Redis and MinIO."""

from __future__ import annotations

import hashlib
import re
import uuid

import pytest

from pmcloud import repositories as repo
from pmcloud.plans import billing_period
from pmcloud.queue import get_queue

pytestmark = pytest.mark.integration


def assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "request_id"}
    assert error["code"] == code
    assert error["message"]
    assert error["request_id"] == response.headers["x-request-id"]
    return error


# -- health -------------------------------------------------------------------


def test_healthz(client) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_checks_postgres_and_redis(client) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}


def test_readyz_fails_when_a_dependency_is_down(client, monkeypatch) -> None:
    from pm_api.routes import health

    def down() -> None:
        raise ConnectionError("redis is down")

    monkeypatch.setattr(health, "_check_redis", down)
    response = client.get("/readyz")
    error = assert_error(response, 503, "internal_error")
    assert error["message"] == "not ready: redis"


# -- request ids and the error shape ------------------------------------------


def test_every_response_has_a_request_id(client, tenant) -> None:
    for response in (
        client.get("/healthz"),
        client.get("/v1/runs", headers=tenant.auth),
        client.get("/v1/runs"),
        client.get("/no/such/route"),
        client.post("/v1/mine", headers=tenant.auth, content=b"{not json"),
    ):
        assert re.fullmatch(r"req_[0-9a-f]{32}", response.headers["x-request-id"])


def test_safe_caller_request_id_is_echoed_and_unsafe_one_replaced(client) -> None:
    assert (
        client.get("/healthz", headers={"X-Request-Id": "abc-123"}).headers["x-request-id"]
        == "abc-123"
    )
    replaced = client.get("/healthz", headers={"X-Request-Id": "bad id\twith junk" * 9})
    assert replaced.headers["x-request-id"].startswith("req_")


def test_unknown_route_and_wrong_method_use_the_error_shape(client) -> None:
    assert_error(client.get("/v1/nope"), 404, "not_found")
    assert_error(client.put("/healthz"), 405, "validation_error")


def test_unhandled_exception_becomes_internal_error(client, tenant, monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(repo.runs, "list_page", boom)
    error = assert_error(client.get("/v1/runs", headers=tenant.auth), 500, "internal_error")
    assert "secret" not in error["message"]


def test_oversized_body_is_rejected(client, tenant, monkeypatch) -> None:
    body = b'{"query": "x", "candidates": [], "pad": "' + b"a" * 8_000_001 + b'"}'
    assert_error(
        client.post("/v1/mine", headers=tenant.auth, content=body), 413, "validation_error"
    )


# -- authentication -----------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer not-a-key"},
        {"Authorization": "Bearer pm_live_" + "x" * 43},
    ],
)
def test_bad_credentials_are_unauthorized(client, headers) -> None:
    assert_error(client.get("/v1/runs", headers=headers), 401, "unauthorized")


def test_key_is_stored_only_as_sha256(tenant, db) -> None:
    assert tenant.key.startswith("pm_live_")
    keys = repo.api_keys.list_for_tenant(db, tenant.id)
    assert len(keys) == 1
    assert keys[0].key_hash == hashlib.sha256(tenant.key.encode()).hexdigest()
    assert tenant.key not in repr(vars(keys[0]))
    assert tenant.key == "pm_live_" + keys[0].prefix + tenant.key[16:]
    assert len(keys[0].prefix) == 8


def test_key_lifecycle_plaintext_shown_once(client, tenant) -> None:
    created = client.post("/v1/keys", headers=tenant.auth, json={"name": "ci"})
    assert created.status_code == 201, created.text
    body = created.json()
    new_key = body["key"]
    assert new_key.startswith("pm_live_") and new_key != tenant.key
    assert body["scopes"] == ["mine", "read"]

    new_auth = {"Authorization": f"Bearer {new_key}"}
    assert client.get("/v1/runs", headers=new_auth).status_code == 200

    listed = client.get("/v1/keys", headers=tenant.auth)
    assert listed.status_code == 200
    assert {k["name"] for k in listed.json()["data"]} == {"default", "ci"}
    assert new_key not in listed.text and "key_hash" not in listed.text
    assert all("key" not in k for k in listed.json()["data"])

    assert client.delete(f"/v1/keys/{body['id']}", headers=tenant.auth).status_code == 204
    assert_error(client.get("/v1/runs", headers=new_auth), 401, "unauthorized")
    # Revoking is idempotent; the row is kept, marked revoked, for audit.
    assert client.delete(f"/v1/keys/{body['id']}", headers=tenant.auth).status_code == 204
    revoked = [
        k
        for k in client.get("/v1/keys", headers=tenant.auth).json()["data"]
        if k["id"] == body["id"]
    ]
    assert revoked[0]["revoked_at"] is not None
    assert_error(client.delete(f"/v1/keys/{uuid.uuid4()}", headers=tenant.auth), 404, "not_found")


def test_scopes_are_enforced_and_cannot_be_escalated(client, tenant, mine_body) -> None:
    read_only = client.post(
        "/v1/keys", headers=tenant.auth, json={"name": "ro", "scopes": ["read"]}
    ).json()["key"]
    auth = {"Authorization": f"Bearer {read_only}"}
    assert client.get("/v1/runs", headers=auth).status_code == 200
    assert_error(client.post("/v1/mine", headers=auth, json=mine_body), 403, "forbidden")
    assert_error(client.get("/v1/keys", headers=auth), 403, "forbidden")

    # A mine+read key that somehow reaches key creation still cannot mint 'keys'.
    with_keys = client.post(
        "/v1/keys", headers=tenant.auth, json={"name": "k", "scopes": ["keys", "read"]}
    ).json()["key"]
    assert_error(
        client.post(
            "/v1/keys",
            headers={"Authorization": f"Bearer {with_keys}"},
            json={"name": "esc", "scopes": ["mine"]},
        ),
        403,
        "forbidden",
    )


# -- POST /v1/mine ------------------------------------------------------------


def test_mine_returns_201_with_a_queued_run(client, tenant, mine_body) -> None:
    response = client.post("/v1/mine", headers=tenant.auth, json=mine_body)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["poll_url"] == f"/v1/runs/{body['id']}"
    assert body["id"] in get_queue().job_ids

    run = client.get(body["poll_url"], headers=tenant.auth).json()
    assert run["status"] == "queued"
    assert run["input_count"] == 3
    assert run["summary"] is None and run["report_url"] is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.pop("query"),
        lambda b: b.update(query="   "),
        lambda b: b.pop("candidates"),
        lambda b: b.update(candidates=[]),
        lambda b: b.update(source={"urls": ["https://example.com/"]}),  # both inputs
        lambda b: b.update(surprise=1),
        lambda b: b["candidates"][0].pop("claim"),
        lambda b: b["candidates"][0].update(confidence=7),
        lambda b: b.update(config={"min_confidence": 2}),
        lambda b: b.update(config={"no_such_option": 1}),
        lambda b: b.update(config={"dedupe_strategy": "telepathy"}),
        lambda b: b.update(webhook_url="http://169.254.169.254/hook"),
    ],
)
def test_mine_validation(client, tenant, mine_body, mutate) -> None:
    mutate(mine_body)
    assert_error(
        client.post("/v1/mine", headers=tenant.auth, json=mine_body), 422, "validation_error"
    )


def test_mine_rejects_too_many_candidates(client, tenant, mine_body) -> None:
    mine_body["candidates"] = [
        {"claim": f"Claim number {i} about batteries.", "url": f"https://example.com/{i}"}
        for i in range(5_001)
    ]
    assert_error(
        client.post("/v1/mine", headers=tenant.auth, json=mine_body), 422, "validation_error"
    )


def test_url_sources_need_a_paid_plan(client, tenant) -> None:
    body = {"query": "q", "source": {"urls": ["https://example.com/"]}}
    assert_error(client.post("/v1/mine", headers=tenant.auth, json=body), 402, "plan_required")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:6379/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.8/",
        "file:///etc/passwd",
        "http://[::1]/",
    ],
)
def test_private_source_urls_are_rejected_at_the_api(client, make_tenant, url) -> None:
    paid = make_tenant("starter")
    body = {"query": "q", "source": {"urls": ["https://example.com/", url]}}
    error = assert_error(
        client.post("/v1/mine", headers=paid.auth, json=body), 422, "validation_error"
    )
    assert "source.urls" in error["message"]


# -- quota --------------------------------------------------------------------


def test_run_quota_is_enforced(client, tenant, db, mine_body) -> None:
    repo.usage.record(db, tenant.id, run_id=None, kind="run", quantity=100, period=billing_period())
    db.commit()
    error = assert_error(
        client.post("/v1/mine", headers=tenant.auth, json=mine_body), 429, "quota_exceeded"
    )
    assert "100 runs" in error["message"]
    assert client.get("/v1/runs", headers=tenant.auth).json()["data"] == []


def test_claim_quota_counts_the_request_itself(client, tenant, db, mine_body) -> None:
    repo.usage.record(
        db, tenant.id, run_id=None, kind="claim", quantity=4_998, period=billing_period()
    )
    db.commit()
    assert_error(
        client.post("/v1/mine", headers=tenant.auth, json=mine_body), 429, "quota_exceeded"
    )
    mine_body["candidates"] = mine_body["candidates"][:2]
    assert client.post("/v1/mine", headers=tenant.auth, json=mine_body).status_code == 201


def test_queued_runs_count_against_quota(client, tenant, db, mine_body) -> None:
    repo.usage.record(db, tenant.id, run_id=None, kind="run", quantity=99, period=billing_period())
    db.commit()
    assert client.post("/v1/mine", headers=tenant.auth, json=mine_body).status_code == 201
    # Nothing has been billed for the first run yet, but it is in flight.
    assert_error(
        client.post("/v1/mine", headers=tenant.auth, json=mine_body), 429, "quota_exceeded"
    )


def test_last_months_usage_does_not_count(client, tenant, db, mine_body) -> None:
    from datetime import date

    repo.usage.record(
        db, tenant.id, run_id=None, kind="run", quantity=10_000, period=date(2020, 1, 1)
    )
    db.commit()
    assert client.post("/v1/mine", headers=tenant.auth, json=mine_body).status_code == 201


# -- runs ---------------------------------------------------------------------


def test_runs_are_invisible_to_other_tenants(client, make_tenant, mine_body, work) -> None:
    alice, bob = make_tenant(), make_tenant()
    run_id = client.post("/v1/mine", headers=alice.auth, json=mine_body).json()["id"]
    work()
    assert client.get(f"/v1/runs/{run_id}", headers=alice.auth).json()["status"] == "succeeded"

    assert_error(client.get(f"/v1/runs/{run_id}", headers=bob.auth), 404, "not_found")
    assert_error(client.get(f"/v1/runs/{run_id}/report", headers=bob.auth), 404, "not_found")
    assert_error(client.post(f"/v1/runs/{run_id}/cancel", headers=bob.auth), 404, "not_found")
    assert client.get("/v1/runs", headers=bob.auth).json() == {"data": [], "next_cursor": None}
    alice_keys = client.get("/v1/keys", headers=alice.auth).json()["data"]
    assert_error(
        client.delete(f"/v1/keys/{alice_keys[0]['id']}", headers=bob.auth), 404, "not_found"
    )
    assert client.get("/v1/runs", headers=alice.auth).status_code == 200


def test_get_run_not_found_and_bad_id(client, tenant) -> None:
    assert_error(client.get(f"/v1/runs/{uuid.uuid4()}", headers=tenant.auth), 404, "not_found")
    assert_error(client.get("/v1/runs/not-a-uuid", headers=tenant.auth), 422, "validation_error")


def test_list_runs_paginates_newest_first(client, tenant, mine_body) -> None:
    ids = [
        client.post("/v1/mine", headers=tenant.auth, json=mine_body).json()["id"] for _ in range(5)
    ]
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = client.get("/v1/runs", headers=tenant.auth, params=params).json()
        seen += [r["id"] for r in page["data"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == ids[::-1]

    assert_error(
        client.get("/v1/runs", headers=tenant.auth, params={"cursor": "garbage"}),
        422,
        "validation_error",
    )
    assert_error(
        client.get("/v1/runs", headers=tenant.auth, params={"limit": 1000}),
        422,
        "validation_error",
    )
    queued = client.get("/v1/runs", headers=tenant.auth, params={"status": "queued"}).json()
    assert len(queued["data"]) == 5
    done = client.get("/v1/runs", headers=tenant.auth, params={"status": "succeeded"}).json()
    assert done["data"] == []


def test_report_is_not_available_before_the_run_finishes(client, tenant, mine_body) -> None:
    run_id = client.post("/v1/mine", headers=tenant.auth, json=mine_body).json()["id"]
    error = assert_error(
        client.get(f"/v1/runs/{run_id}/report", headers=tenant.auth), 404, "not_found"
    )
    assert "queued" in error["message"]
    assert_error(
        client.get(f"/v1/runs/{run_id}/report?format=pdf", headers=tenant.auth),
        422,
        "validation_error",
    )


def test_cancel_queued_run_is_never_processed_or_billed(
    client, tenant, mine_body, work, db
) -> None:
    run_id = client.post("/v1/mine", headers=tenant.auth, json=mine_body).json()["id"]
    cancelled = client.post(f"/v1/runs/{run_id}/cancel", headers=tenant.auth)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["finished_at"] is not None
    # Cancelling again is a no-op, not an error.
    assert client.post(f"/v1/runs/{run_id}/cancel", headers=tenant.auth).status_code == 200

    work()
    assert client.get(f"/v1/runs/{run_id}", headers=tenant.auth).json()["status"] == "cancelled"
    assert repo.usage.list_for_run(db, tenant.id, uuid.UUID(run_id)) == []
    assert repo.usage.totals(db, tenant.id, billing_period())["run"] == 0


def test_cancel_finished_run_conflicts(client, tenant, mine_body, work) -> None:
    run_id = client.post("/v1/mine", headers=tenant.auth, json=mine_body).json()["id"]
    work()
    assert_error(
        client.post(f"/v1/runs/{run_id}/cancel", headers=tenant.auth), 409, "validation_error"
    )

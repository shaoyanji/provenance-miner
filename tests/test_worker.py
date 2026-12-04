"""The worker job against real Postgres, Redis and MinIO."""

from __future__ import annotations

import json
import logging
import time
import uuid

import pytest

from pm_worker import jobs, sources
from pmcloud import repositories as repo
from pmcloud.logging import JsonFormatter
from pmcloud.plans import billing_period
from pmcloud.queue import enqueue_run
from pmcloud.storage import get_report_store
from provminer import Candidate, FetchError, Source

pytestmark = pytest.mark.integration


def submit(client, tenant, body) -> uuid.UUID:
    response = client.post("/v1/mine", headers=tenant.auth, json=body)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def usage_for(db, tenant, run_id) -> dict[str, int]:
    return {e.kind: e.quantity for e in repo.usage.list_for_run(db, tenant.id, run_id)}


def test_run_succeeds_and_writes_the_bundle(client, tenant, mine_body, work, db) -> None:
    run_id = submit(client, tenant, mine_body)
    work()

    run = repo.runs.get(db, tenant.id, run_id)
    assert run.status == "succeeded"
    assert (run.accepted, run.rejected, run.input_count) == (2, 1, 3)
    assert run.started_at and run.finished_at and run.error is None
    assert run.report_key == f"tenants/{tenant.id}/runs/{run_id}/"

    store = get_report_store()
    report = json.loads(store.get_report(tenant.id, run_id, "json")[0])
    assert len(report["evidence"]) == 2
    assert [r["reason"] for r in report["rejections"]] == ["duplicate"]
    md = store.get_report(tenant.id, run_id, "md")[0].decode()
    assert "## Rejection log" in md and "`duplicate`" in md
    html, content_type = store.get_report(tenant.id, run_id, "html")
    assert content_type.startswith("text/html") and b"<html" in html.lower()

    assert usage_for(db, tenant, run_id) == {"run": 1, "claim": 3}


def test_run_config_reaches_the_pipeline(client, tenant, mine_body, work, db) -> None:
    mine_body["config"] = {"min_confidence": 0.9}
    run_id = submit(client, tenant, mine_body)
    work()
    run = repo.runs.get(db, tenant.id, run_id)
    assert run.status == "succeeded"
    assert run.accepted == 0 and run.rejected == 3
    report = json.loads(get_report_store().get_report(tenant.id, run_id, "json")[0])
    assert "low_confidence" in {r["reason"] for r in report["rejections"]}


def test_known_claims_are_rejected_as_not_novel(client, tenant, mine_body, work, db) -> None:
    mine_body["known"] = [mine_body["candidates"][1]["claim"]]
    run_id = submit(client, tenant, mine_body)
    work()
    report = json.loads(get_report_store().get_report(tenant.id, run_id, "json")[0])
    assert "already_known" in {r["reason"] for r in report["rejections"]}


def test_a_retried_job_cannot_double_bill(client, tenant, mine_body, work, db) -> None:
    run_id = submit(client, tenant, mine_body)
    work()
    before = repo.usage.totals(db, tenant.id, billing_period())

    # Redeliver the same job, as RQ would after a worker crash...
    enqueue_run(run_id=run_id, tenant_id=tenant.id, request_id=None, timeout_seconds=30)
    work()
    # ...and replay the billing write directly, as a crash after commit would.
    for kind in ("run", "claim"):
        assert not repo.usage.record(
            db, tenant.id, run_id=run_id, kind=kind, quantity=999, period=billing_period()
        )
    db.commit()

    assert repo.usage.totals(db, tenant.id, billing_period()) == before
    assert usage_for(db, tenant, run_id) == {"run": 1, "claim": 3}


def test_usage_unique_index_exists(db) -> None:
    from pmcloud.models import UsageEvent

    unique = [i for i in UsageEvent.__table__.indexes if i.unique]
    assert [[c.name for c in i.columns] for i in unique] == [["run_id", "kind"]]


def test_run_over_the_time_limit_is_failed_and_not_billed(
    client, tenant, mine_body, work, db, monkeypatch
) -> None:
    def too_slow(items):
        time.sleep(30)

    # The worker forks its work horse, so the patch is inherited by the job.
    monkeypatch.setattr(jobs, "candidates_from_input", too_slow)
    run_id = submit(client, tenant, mine_body)
    # Re-queue the same run with a 1s limit instead of the default 300s.
    from pmcloud.queue import cancel_job

    cancel_job(run_id)
    enqueue_run(run_id=run_id, tenant_id=tenant.id, request_id=None, timeout_seconds=1)

    started = time.monotonic()
    work()
    assert time.monotonic() - started < 15

    run = repo.runs.get(db, tenant.id, run_id)
    assert run.status == "failed"
    assert run.error == "run exceeded the hard time limit of 1s"
    assert run.finished_at is not None
    assert usage_for(db, tenant, run_id) == {}
    response = client.get(f"/v1/runs/{run_id}", headers=tenant.auth).json()
    assert response["error"] == run.error and response["report_url"] is None


def test_default_time_limit_is_300_seconds(client, tenant, mine_body) -> None:
    from pmcloud.queue import get_queue
    from pmcloud.settings import get_settings

    run_id = submit(client, tenant, mine_body)
    assert get_settings().run_timeout_seconds == 300
    assert get_queue().fetch_job(str(run_id)).timeout == 300


def test_crashing_run_is_failed_with_the_error_and_not_billed(
    client, tenant, mine_body, work, db, monkeypatch
) -> None:
    def explode(items):
        raise RuntimeError("pipeline blew up")

    monkeypatch.setattr(jobs, "candidates_from_input", explode)
    run_id = submit(client, tenant, mine_body)
    work()
    run = repo.runs.get(db, tenant.id, run_id)
    assert run.status == "failed"
    assert run.error == "RuntimeError: pipeline blew up"
    assert usage_for(db, tenant, run_id) == {}
    # A failed run frees its quota reservation.
    assert repo.runs.in_flight(db, tenant.id) == (0, 0)


def test_run_cancelled_mid_flight_discards_the_result(
    client, tenant, mine_body, db, monkeypatch
) -> None:
    run_id = submit(client, tenant, mine_body)
    real = jobs.candidates_from_input

    def cancel_then_continue(items):
        with jobs.session_scope() as session:
            assert repo.runs.mark_cancelled(session, tenant.id, run_id) is not None
        return real(items)

    monkeypatch.setattr(jobs, "candidates_from_input", cancel_then_continue)
    jobs.process_run(str(run_id), str(tenant.id))

    run = repo.runs.get(db, tenant.id, run_id)
    assert run.status == "cancelled"
    assert usage_for(db, tenant, run_id) == {}


def test_job_for_another_tenants_run_does_nothing(client, make_tenant, mine_body, db) -> None:
    alice, mallory = make_tenant(), make_tenant()
    run_id = submit(client, alice, mine_body)
    jobs.process_run(str(run_id), str(mallory.id))
    assert repo.runs.get(db, alice.id, run_id).status == "queued"


# -- URL sources --------------------------------------------------------------

PAGE = b"""<html><head><title>Battery news</title></head><body><article>
<p>QuantumScape shipped B-sample solid state battery cells to automakers in October 2024.</p>
<p>Toyota said it plans to launch solid state battery vehicles by 2027 with Idemitsu.</p>
</article></body></html>"""


def test_url_source_run_fetches_through_the_guard(
    client, make_tenant, work, db, monkeypatch, tmp_path
) -> None:
    paid = make_tenant("starter")
    opened: list[str] = []

    def fake_guarded_open(url, timeout, user_agent, *, max_bytes):
        opened.append(url)
        if url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        return PAGE

    monkeypatch.setattr(sources, "guarded_open", fake_guarded_open)
    monkeypatch.setattr(sources, "check_url", lambda url: url)
    monkeypatch.setenv("FETCH_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FETCH_MIN_INTERVAL_SECONDS", "0")
    from pmcloud.settings import get_settings

    get_settings.cache_clear()
    try:
        body = {
            "query": "solid state battery",
            "source": {"urls": ["https://news.example.com/batteries"]},
        }
        run_id = submit(client, paid, body)
        work()
    finally:
        get_settings.cache_clear()

    run = repo.runs.get(db, paid.id, run_id)
    assert run.status == "succeeded", run.error
    assert run.accepted >= 1
    assert usage_for(db, paid, run_id)["fetch"] == 1
    report = json.loads(get_report_store().get_report(paid.id, run_id, "json")[0])
    assert all(
        e["source"]["url"] == "https://news.example.com/batteries" for e in report["evidence"]
    )


def test_every_fetch_goes_through_the_guarded_opener(monkeypatch, tmp_path) -> None:
    """The library's default opener (plain urllib) must never be used."""
    from pmcloud.settings import get_settings
    from provminer import fetchers

    def forbidden(*args, **kwargs):
        raise AssertionError("unguarded urllib opener was used")

    monkeypatch.setattr(fetchers.urllib.request, "urlopen", forbidden)
    seen: list[str] = []

    def fake_guarded_open(url, timeout, user_agent, *, max_bytes):
        seen.append(url)
        return b"User-agent: *\nAllow: /\n" if url.endswith("robots.txt") else PAGE

    monkeypatch.setattr(sources, "guarded_open", fake_guarded_open)
    monkeypatch.setattr(sources, "check_url", lambda url: url)
    settings = get_settings().model_copy(
        update={"fetch_cache_dir": str(tmp_path), "fetch_min_interval_seconds": 0.0}
    )
    gathered = sources.fetch_candidates(
        ["https://news.example.com/a"], "solid state battery", uuid.uuid4(), settings
    )
    assert gathered.candidates and gathered.fetched == 1
    assert "https://news.example.com/a" in seen
    assert any(u.endswith("/robots.txt") for u in seen), "robots.txt bypassed the guard"


def test_blocked_urls_are_not_fetched_and_land_in_the_rejection_log(monkeypatch, tmp_path) -> None:
    from pmcloud.settings import get_settings

    def forbidden(*args, **kwargs):
        raise AssertionError("a blocked URL was fetched")

    monkeypatch.setattr(sources, "guarded_open", forbidden)
    settings = get_settings().model_copy(update={"fetch_cache_dir": str(tmp_path)})
    urls = ["http://169.254.169.254/latest/meta-data/", "http://localhost:5432/", "ftp://x.com/"]
    gathered = sources.fetch_candidates(urls, "q", uuid.uuid4(), settings)

    assert gathered.candidates == [] and gathered.fetched == 0
    assert [e.url for e in gathered.errors] == urls
    assert all("SSRF guard" in e.reason for e in gathered.errors)


def test_fetch_errors_become_rejections() -> None:
    from provminer import Pipeline

    report = Pipeline("q").run([])
    jobs._record_fetch_errors(
        report, sources.Gathered([], [FetchError("http://10.0.0.1/", "blocked by SSRF guard: x")])
    )
    assert len(report.rejections) == 1
    assert report.rejections[0].source_url == "http://10.0.0.1/"
    assert "SSRF guard" in report.to_markdown()


def test_candidates_round_trip() -> None:
    [candidate] = sources.candidates_from_input(
        [
            {
                "claim": "A claim.",
                "url": "https://e.com/a",
                "publisher": "E",
                "tags": ["x"],
                "confidence": 0.8,
                "excerpt": "A claim.",
            }
        ]
    )
    assert candidate == Candidate(
        claim="A claim.",
        source=Source(url="https://e.com/a", publisher="E"),
        tags=["x"],
        confidence=0.8,
        excerpt="A claim.",
    )


# -- logging ------------------------------------------------------------------


def test_job_logs_are_json_with_run_tenant_and_request_ids(
    client, tenant, mine_body, caplog
) -> None:
    run_id = submit(client, tenant, mine_body)
    with caplog.at_level(logging.INFO, logger="pm_worker.jobs"):
        jobs.process_run(str(run_id), str(tenant.id), "req_abc")

    lines = [
        json.loads(JsonFormatter().format(r)) for r in caplog.records if r.name == "pm_worker.jobs"
    ]
    assert [line["msg"] for line in lines] == ["run started", "run succeeded"]
    for line in lines:
        assert line["run_id"] == str(run_id)
        assert line["tenant_id"] == str(tenant.id)
        assert line["request_id"] == "req_abc"
        assert line["level"] == "info" and line["ts"]
    assert lines[1]["accepted"] == 2 and lines[1]["rejected"] == 1


def test_api_access_log_carries_request_and_tenant_ids(client, tenant, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="pm_api.access"):
        response = client.get("/v1/runs", headers=tenant.auth)
    [record] = [r for r in caplog.records if r.name == "pm_api.access"]
    line = json.loads(JsonFormatter().format(record))
    assert line["request_id"] == response.headers["x-request-id"]
    assert line["tenant_id"] == str(tenant.id)
    assert (line["method"], line["path"], line["status"]) == ("GET", "/v1/runs", 200)

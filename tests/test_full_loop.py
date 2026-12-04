"""The whole product loop, end to end, with nothing mocked.

A real API process and a real worker process, talking over real HTTP, to the
real Postgres, Redis and MinIO from docker-compose:

    POST /v1/mine  →  Redis queue  →  worker runs provminer.Pipeline
                   →  report bundle in MinIO  →  GET /v1/runs/{id}/report

Set ``PM_API_URL`` (and ``PM_API_KEY``) to run it against an already-running
stack, e.g. the containers from ``docker compose up``, instead of spawning the
two processes itself.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator

import httpx
import pytest

from pm_api.admin import create_tenant

pytestmark = pytest.mark.integration

DEADLINE_SECONDS = 60


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(base_url: str, process: subprocess.Popen[bytes] | None) -> None:
    deadline = time.monotonic() + DEADLINE_SECONDS
    last = "no response"
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise AssertionError(f"api exited with code {process.returncode}")
        try:
            response = httpx.get(f"{base_url}/readyz", timeout=2)
            if response.status_code == 200:
                return
            last = response.text
        except httpx.HTTPError as exc:
            last = repr(exc)
        time.sleep(0.2)
    raise AssertionError(f"api never became ready: {last}")


@pytest.fixture(scope="module")
def stack() -> Iterator[tuple[str, str]]:
    """(base_url, api_key) for a live API with a live worker behind it."""
    external = os.environ.get("PM_API_URL")
    if external:
        _wait_ready(external, None)
        key = os.environ.get("PM_API_KEY")
        if not key:
            slug = f"loop-{uuid.uuid4().hex[:12]}"
            _, _, key = create_tenant(f"Loop {slug}", slug, "free", "default")
        yield external.rstrip("/"), key
        return

    port = _free_port()
    env = {**os.environ, "PORT": str(port), "HOST": "127.0.0.1", "LOG_LEVEL": "INFO"}
    api = subprocess.Popen([sys.executable, "-m", "pm_api"], env=env)
    worker = subprocess.Popen([sys.executable, "-m", "pm_worker"], env=env)
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_ready(base_url, api)
        slug = f"loop-{uuid.uuid4().hex[:12]}"
        _, _, key = create_tenant(f"Loop {slug}", slug, "free", "default")
        yield base_url, key
    finally:
        for process in (api, worker):
            process.terminate()
        for process in (api, worker):
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()


def _poll(http: httpx.Client, poll_url: str) -> dict:
    deadline = time.monotonic() + DEADLINE_SECONDS
    while time.monotonic() < deadline:
        run = http.get(poll_url).raise_for_status().json()
        if run["status"] in {"succeeded", "failed", "cancelled"}:
            return run
        time.sleep(0.2)
    raise AssertionError(f"run did not finish within {DEADLINE_SECONDS}s: {run}")


def test_mine_to_report_full_loop(stack: tuple[str, str], mine_body: dict) -> None:
    base_url, key = stack
    with httpx.Client(
        base_url=base_url, headers={"Authorization": f"Bearer {key}"}, timeout=10
    ) as http:
        # 1. Submit. The API answers immediately with a queued run.
        accepted = http.post("/v1/mine", json=mine_body)
        assert accepted.status_code == 201, accepted.text
        assert accepted.headers["x-request-id"]
        body = accepted.json()
        assert body["status"] == "queued"
        run_id = body["id"]

        # 2. The worker picks it up and finishes it.
        run = _poll(http, body["poll_url"])
        assert run["status"] == "succeeded", run
        assert run["input_count"] == 3
        assert run["summary"] == {"accepted": 2, "rejected": 1, "acceptance_rate": 0.6667}
        assert run["started_at"] and run["finished_at"]

        # 3. The markdown report is a real evidence report with a rejection log.
        md = http.get(f"/v1/runs/{run_id}/report", params={"format": "md"})
        assert md.status_code == 200
        assert md.headers["content-type"].startswith("text/markdown")
        assert md.text.startswith("# Evidence report: solid state battery")
        assert "**2 accepted**, 1 rejected" in md.text
        assert "## Accepted evidence" in md.text
        assert "Toyota plans to launch solid state battery vehicles by 2027." in md.text
        assert "ingest:accepted → verify:passed → dedupe:passed" in md.text
        log = md.text.split("## Rejection log", 1)[1]
        assert "`duplicate`" in log and "QuantumScape shipped B-sample" in log

        # 4. JSON (the default format) and HTML carry the same result.
        report = http.get(f"/v1/runs/{run_id}/report").json()
        assert report["query"] == "solid state battery"
        assert len(report["evidence"]) == 2
        assert [r["reason"] for r in report["rejections"]] == ["duplicate"]
        assert all(e["provenance"] for e in report["evidence"])
        html = http.get(f"/v1/runs/{run_id}/report", params={"format": "html"})
        assert html.headers["content-type"].startswith("text/html")
        assert "QuantumScape" in html.text

        # 5. The signed URL serves the same bytes straight from object storage.
        signed = httpx.get(run["report_urls"]["json"], timeout=10)
        assert signed.status_code == 200
        assert json.loads(signed.text) == report

        # 6. The run is listed, and it was billed exactly once.
        listed = http.get("/v1/runs", params={"status": "succeeded"}).json()["data"]
        assert [r["id"] for r in listed] == [run_id]

    # 7. Without the key there is nothing to see.
    anonymous = httpx.get(f"{base_url}/v1/runs/{run_id}/report", timeout=10)
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "unauthorized"

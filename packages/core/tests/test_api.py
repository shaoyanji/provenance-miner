from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from provminer.api import BadRequest, MemoryStore, build_server, mine


def payload(**over) -> dict:
    base = {
        "query": "energy",
        "candidates": [
            {"claim": "EU gas storage at 94 percent in November 2026", "url": "https://e.com/a", "confidence": 0.9}
        ],
    }
    base.update(over)
    return base


class TestMine:
    def test_accepts_a_valid_request(self):
        store = MemoryStore()
        got = mine(payload(), store)
        assert got["report"]["summary"]["accepted"] == 1
        assert got["id"]

    def test_stores_the_report(self):
        store = MemoryStore()
        got = mine(payload(), store)
        assert store.get(got["id"]) is not None

    def test_requires_query(self):
        with pytest.raises(BadRequest, match="'query' is required"):
            mine({"candidates": [{"claim": "x", "url": "https://e.com"}]}, MemoryStore())

    def test_rejects_blank_query(self):
        with pytest.raises(BadRequest, match="non-empty"):
            mine(payload(query="   "), MemoryStore())

    def test_requires_candidates(self):
        with pytest.raises(BadRequest, match="'candidates' is required"):
            mine({"query": "q"}, MemoryStore())

    def test_rejects_empty_candidates(self):
        with pytest.raises(BadRequest, match="must not be empty"):
            mine(payload(candidates=[]), MemoryStore())

    def test_candidate_needs_claim_and_url(self):
        with pytest.raises(BadRequest, match="needs 'claim' and 'url'"):
            mine(payload(candidates=[{"claim": "x"}]), MemoryStore())

    def test_candidate_must_be_object(self):
        with pytest.raises(BadRequest, match="must be an object"):
            mine(payload(candidates=["nope"]), MemoryStore())

    def test_confidence_must_be_number(self):
        with pytest.raises(BadRequest, match="'confidence' must be a number"):
            mine(payload(candidates=[{"claim": "x", "url": "https://e.com", "confidence": "high"}]), MemoryStore())

    def test_known_must_be_strings(self):
        with pytest.raises(BadRequest, match="'known' must be a list of strings"):
            mine(payload(known=[1, 2]), MemoryStore())

    def test_config_applied(self):
        got = mine(payload(config={"min_confidence": 0.95}), MemoryStore())
        assert got["report"]["summary"]["accepted"] == 0

    def test_config_bad_type(self):
        with pytest.raises(BadRequest, match="config.max_age_days must be a int"):
            mine(payload(config={"max_age_days": "soon"}), MemoryStore())

    def test_blocked_domains(self):
        got = mine(payload(config={"blocked_domains": ["e.com"]}), MemoryStore())
        assert got["report"]["summary"]["accepted"] == 0

    def test_since_window(self):
        got = mine(
            payload(
                candidates=[{"claim": "gas at 94 percent", "url": "https://e.com/a", "observed_at": "2020-01-01T00:00:00Z"}],
                config={"max_age_days": 0, "since": "2026-01-01T00:00:00Z"},
            ),
            MemoryStore(),
        )
        assert got["report"]["rejections"][0]["reason"] == "out_of_scope"


class TestMemoryStore:
    def test_put_get(self):
        s = MemoryStore()
        s.put("abc", {"query": "q", "summary": {"accepted": 1, "rejected": 0}})
        assert s.get("abc")["query"] == "q"

    def test_missing(self):
        assert MemoryStore().get("nope") is None

    def test_list(self):
        s = MemoryStore()
        s.put("a", {"query": "q1", "summary": {"accepted": 1, "rejected": 2}})
        listed = s.list()
        assert listed[0]["id"] == "a"
        assert listed[0]["accepted"] == 1


@pytest.fixture
def server():
    httpd = build_server("127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _url(httpd, path: str) -> str:
    host, port = httpd.server_address[:2]
    return f"http://{host}:{port}{path}"


def _post(url: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


class TestHTTPAPI:
    def test_healthz(self, server):
        status, body = _get(_url(server, "/healthz"))
        assert status == 200
        assert body["status"] == "ok"

    def test_post_mine_creates_report(self, server):
        status, body = _post(_url(server, "/mine"), payload())
        assert status == 201
        assert body["report"]["summary"]["accepted"] == 1

    def test_get_report_roundtrip(self, server):
        _, created = _post(_url(server, "/mine"), payload())
        status, body = _get(_url(server, f"/report/{created['id']}"))
        assert status == 200
        assert body["report"]["query"] == "energy"

    def test_get_missing_report_404(self, server):
        status, body = _get(_url(server, "/report/doesnotexist"))
        assert status == 404
        assert "not found" in body["error"]

    def test_list_reports(self, server):
        _post(_url(server, "/mine"), payload())
        status, body = _get(_url(server, "/reports"))
        assert status == 200
        assert len(body["reports"]) >= 1

    def test_bad_json_400(self, server):
        req = urllib.request.Request(
            _url(server, "/mine"), data=b"{not json", headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("expected an error")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

    def test_missing_field_400(self, server):
        status, body = _post(_url(server, "/mine"), {"query": "q"})
        assert status == 400
        assert "candidates" in body["error"]

    def test_unknown_path_404(self, server):
        status, _ = _get(_url(server, "/nope"))
        assert status == 404

    def test_post_unknown_path_404(self, server):
        status, _ = _post(_url(server, "/nope"), {})
        assert status == 404

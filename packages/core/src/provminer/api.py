"""A small HTTP API over the pipeline. Stdlib only.

    POST /mine          body: {"query": "...", "candidates": [...], "known": [...], "config": {...}}
                        → 201 {"id": "...", "report": {...}}
    GET  /report/{id}   → 200 {"id": "...", "report": {...}} | 404
    GET  /reports       → 200 {"reports": [{"id", "query", "accepted", "rejected"}]}
    GET  /healthz       → 200 {"status": "ok"}

Reports are held in memory. That is the honest scope for a single-process
service: it is a demo surface and a seam for a real store, not a database. The
``Store`` protocol is where you would put one.

Run it with ``provminer serve --port 8080``.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol
from urllib.parse import urlparse

from .models import Source
from .pipeline import Candidate, Pipeline, PipelineConfig

_REPORT_PATH = re.compile(r"^/report/(?P<id>[A-Za-z0-9_-]{1,64})$")


class Store(Protocol):
    def put(self, report_id: str, payload: dict[str, Any]) -> None: ...
    def get(self, report_id: str) -> dict[str, Any] | None: ...
    def list(self) -> list[dict[str, Any]]: ...


@dataclass
class MemoryStore:
    """In-process report store. Thread-safe, unbounded, and honest about it."""

    _items: dict[str, dict[str, Any]] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def put(self, report_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._items[report_id] = payload

    def get(self, report_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._items.get(report_id)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for rid, payload in self._items.items():
                summary = payload.get("summary", {})
                out.append(
                    {
                        "id": rid,
                        "query": payload.get("query", ""),
                        "accepted": summary.get("accepted", 0),
                        "rejected": summary.get("rejected", 0),
                    }
                )
            return out


class BadRequest(Exception):
    """A request the API refuses, with a message safe to return to the caller."""


def _candidate_from_dict(item: Any, index: int) -> Candidate:
    if not isinstance(item, dict):
        raise BadRequest(f"candidates[{index}] must be an object")
    if "claim" not in item or "url" not in item:
        raise BadRequest(f"candidates[{index}] needs 'claim' and 'url'")
    claim, url = item["claim"], item["url"]
    if not isinstance(claim, str) or not isinstance(url, str):
        raise BadRequest(f"candidates[{index}] 'claim' and 'url' must be strings")
    try:
        confidence = float(item.get("confidence", 0.5))
    except (TypeError, ValueError):
        raise BadRequest(f"candidates[{index}] 'confidence' must be a number") from None
    return Candidate(
        claim=claim,
        source=Source(
            url=url,
            title=str(item.get("title", "")),
            publisher=str(item.get("publisher", "")),
            published_at=str(item.get("published_at", "")),
        ),
        observed_at=str(item.get("observed_at", "")),
        excerpt=str(item.get("excerpt", "")),
        tags=[str(t) for t in item.get("tags", []) or []],
        confidence=confidence,
        extraction_note=str(item.get("extraction_note", "")),
    )


_CONFIG_FIELDS = {
    "max_age_days": int,
    "duplicate_threshold": float,
    "known_threshold": float,
    "min_confidence": float,
    "min_impact": float,
    "since": str,
    "until": str,
}


def _config_from_dict(raw: Any) -> PipelineConfig:
    if raw is None:
        return PipelineConfig()
    if not isinstance(raw, dict):
        raise BadRequest("'config' must be an object")
    kwargs: dict[str, Any] = {}
    for key, caster in _CONFIG_FIELDS.items():
        if key not in raw:
            continue
        try:
            kwargs[key] = caster(raw[key])
        except (TypeError, ValueError):
            raise BadRequest(f"config.{key} must be a {caster.__name__}") from None
    if "blocked_domains" in raw:
        domains = raw["blocked_domains"]
        if not isinstance(domains, list):
            raise BadRequest("config.blocked_domains must be a list")
        kwargs["blocked_domains"] = tuple(str(d) for d in domains)
    return PipelineConfig(**kwargs)


def mine(payload: Any, store: Store) -> dict[str, Any]:
    """Run one mine request. Pure function of the payload and the store."""
    if not isinstance(payload, dict):
        raise BadRequest("body must be a JSON object")

    query = payload.get("query")
    if not isinstance(query, str) or not query.strip():
        raise BadRequest("'query' is required and must be a non-empty string")

    raw_candidates = payload.get("candidates")
    if not isinstance(raw_candidates, list):
        raise BadRequest("'candidates' is required and must be a list")
    if not raw_candidates:
        raise BadRequest("'candidates' must not be empty")

    known = payload.get("known", [])
    if not isinstance(known, list) or not all(isinstance(k, str) for k in known):
        raise BadRequest("'known' must be a list of strings")

    config = _config_from_dict(payload.get("config"))
    candidates = [_candidate_from_dict(c, i) for i, c in enumerate(raw_candidates)]

    report = Pipeline(query, config).run(candidates, known)
    body = report.to_dict()
    report_id = secrets.token_urlsafe(9)
    store.put(report_id, body)
    return {"id": report_id, "report": body}


def make_handler(store: Store) -> type[BaseHTTPRequestHandler]:
    """Build a request handler bound to ``store``."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "provminer/0.4"

        def log_message(self, fmt: str, *args: Any) -> None:  # quieter tests
            pass

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: int, message: str) -> None:
            self._send(status, {"error": message})

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/healthz", "/health"):
                self._send(200, {"status": "ok"})
                return
            if path == "/reports":
                self._send(200, {"reports": store.list()})
                return
            m = _REPORT_PATH.match(path)
            if m:
                found = store.get(m.group("id"))
                if found is None:
                    self._error(404, "report not found")
                    return
                self._send(200, {"id": m.group("id"), "report": found})
                return
            self._error(404, "not found")

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path != "/mine":
                self._error(404, "not found")
                return

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._error(400, "invalid Content-Length")
                return
            if length <= 0:
                self._error(400, "empty body")
                return
            if length > 8_000_000:
                self._error(413, "body too large")
                return

            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw)
            except ValueError:
                self._error(400, "body is not valid JSON")
                return

            try:
                result = mine(payload, store)
            except BadRequest as exc:
                self._error(400, str(exc))
                return
            except ValueError as exc:
                self._error(422, str(exc))
                return
            self._send(201, result)

    return Handler


def build_server(host: str = "127.0.0.1", port: int = 8080, store: Store | None = None) -> ThreadingHTTPServer:
    """Create (but do not start) a server. ``port=0`` picks a free port."""
    return ThreadingHTTPServer((host, port), make_handler(store or MemoryStore()))


def serve(host: str = "127.0.0.1", port: int = 8080) -> None:
    """Run the API until interrupted."""
    httpd = build_server(host, port)
    actual = httpd.server_address[1]
    print(f"provminer api listening on http://{host}:{actual}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

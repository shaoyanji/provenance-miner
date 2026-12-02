from __future__ import annotations

from provminer.models import Evidence, Gate, MiningReport, ProvenanceStep, Rejection, RejectionReason, Source
from provminer.viewer import render_html, render_html_from_dict, report_json, write_html


def sample_report() -> MiningReport:
    r = MiningReport(query="energy catalysts")
    r.evidence = [
        Evidence(
            claim="Nordex received a 1.2 GW order <script>alert(1)</script>",
            source=Source(url="https://example.com/nordex", title="Nordex order"),
            observed_at="2026-11-18T09:00:00Z",
            confidence=0.82,
            impact=0.77,
            excerpt="180 turbines.",
            extraction_note="page-claims",
            provenance=[
                ProvenanceStep(Gate.INGEST, "accepted"),
                ProvenanceStep(Gate.VERIFY, "passed"),
            ],
        )
    ]
    r.rejections = [
        Rejection("I think prices fall", RejectionReason.OPINION, Gate.VERIFY, "opinion marker"),
        Rejection("dup claim", RejectionReason.DUPLICATE, Gate.DEDUPE, "identical fingerprint"),
    ]
    return r.finish()


class TestRenderHTML:
    def test_is_a_complete_document(self):
        html = render_html(sample_report())
        assert html.startswith("<!doctype html>")
        assert "</html>" in html

    def test_contains_query(self):
        assert "energy catalysts" in render_html(sample_report())

    def test_shows_accepted_claim(self):
        assert "Nordex received a 1.2 GW order" in render_html(sample_report())

    def test_shows_rejection_log(self):
        html = render_html(sample_report())
        assert "Rejection log" in html
        assert "opinion" in html
        assert "duplicate" in html

    def test_escapes_html_in_claims(self):
        html = render_html(sample_report())
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html

    def test_shows_impact(self):
        assert "impact 0.77" in render_html(sample_report())

    def test_shows_provenance_chain(self):
        assert "ingest:accepted" in render_html(sample_report())

    def test_shows_extraction_note(self):
        assert "page-claims" in render_html(sample_report())

    def test_empty_report(self):
        html = render_html(MiningReport(query="nothing"))
        assert "Nothing passed every gate" in html
        assert "Nothing was rejected" in html

    def test_custom_title(self):
        assert "<title>Custom</title>" in render_html(sample_report(), title="Custom")

    def test_no_external_resources(self):
        html = render_html(sample_report())
        assert "http://" not in html.replace("https://example.com", "")
        assert "<script" not in html.lower()

    def test_has_dark_mode(self):
        assert "prefers-color-scheme: dark" in render_html(sample_report())


class TestRenderFromDict:
    def test_roundtrip_from_dict(self):
        data = sample_report().to_dict()
        html = render_html_from_dict(data)
        assert "Nordex received" in html
        assert "opinion" in html

    def test_handles_missing_fields(self):
        html = render_html_from_dict({"query": "q", "evidence": [], "rejections": []})
        assert "q" in html


class TestWriteHTML:
    def test_writes_file(self, tmp_path):
        p = tmp_path / "r.html"
        write_html(sample_report(), str(p))
        assert p.exists()
        assert "energy catalysts" in p.read_text(encoding="utf-8")


class TestReportJson:
    def test_is_valid_json(self):
        import json

        parsed = json.loads(report_json(sample_report()))
        assert parsed["query"] == "energy catalysts"
        assert parsed["summary"]["accepted"] == 1

from __future__ import annotations

import pytest

from provminer.models import Gate, RejectionReason, Source
from provminer.pipeline import Candidate, Pipeline, PipelineConfig, run_pipeline


def cand(claim: str, url: str = "https://example.com/a", **kw) -> Candidate:
    return Candidate(claim=claim, source=Source(url=url), **kw)


class TestIngestGate:
    def test_rejects_empty_claim(self):
        r = run_pipeline("q", [cand("   ")])
        assert r.rejections[0].reason == RejectionReason.NO_SOURCE
        assert r.rejections[0].gate == Gate.INGEST

    def test_rejects_non_http_url(self):
        r = run_pipeline("q", [Candidate("a b c", Source(url="ftp://x"))])
        assert r.rejections[0].reason == RejectionReason.NO_SOURCE

    def test_rejects_blocked_domain(self):
        cfg = PipelineConfig(blocked_domains=("spam.example",))
        r = run_pipeline("q", [cand("a b c", "https://spam.example/x")], config=cfg)
        assert r.rejections[0].reason == RejectionReason.UNVERIFIABLE


class TestVerifyGate:
    def test_rejects_opinion_markers(self):
        r = run_pipeline("q", [cand("I think gas prices will fall")])
        assert r.rejections[0].reason == RejectionReason.OPINION
        assert r.rejections[0].gate == Gate.VERIFY

    def test_rejects_stale_evidence(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent", observed_at="2020-01-01T00:00:00Z")])
        assert r.rejections[0].reason == RejectionReason.STALE

    def test_accepts_fresh_evidence(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent", observed_at="2026-11-01T00:00:00Z")])
        assert len(r.evidence) == 1

    def test_rejects_unparseable_time(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent", observed_at="last tuesday")])
        assert r.rejections[0].reason == RejectionReason.UNVERIFIABLE

    def test_age_check_can_be_disabled(self):
        cfg = PipelineConfig(max_age_days=0)
        r = run_pipeline("q", [cand("gas storage at 94 percent", observed_at="1999-01-01T00:00:00Z")], config=cfg)
        assert len(r.evidence) == 1


class TestDedupeGate:
    def test_rejects_exact_duplicate(self):
        c = "Nordex won a 1.2 GW order in Spain"
        r = run_pipeline("q", [cand(c), cand(c, "https://other.com/x")])
        assert len(r.evidence) == 1
        assert r.rejections[0].reason == RejectionReason.DUPLICATE

    def test_rejects_near_duplicate(self):
        a = "Nordex won a 1.2 GW turbine order in Spain in November"
        b = "Nordex won a 1.2 GW turbine order in Spain in November 2026"
        r = run_pipeline("q", [cand(a), cand(b, "https://other.com/x")])
        assert len(r.evidence) == 1
        assert r.rejections[0].reason == RejectionReason.DUPLICATE

    def test_keeps_distinct_claims(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent"), cand("power price 82 eur", "https://b.com/x")])
        assert len(r.evidence) == 2


class TestNoveltyGate:
    def test_rejects_already_known(self):
        known = ["EU gas storage was at 94 percent of capacity in November 2026"]
        r = run_pipeline("q", [cand("EU gas storage at 94 percent of capacity in November 2026")], known=known)
        assert r.rejections[0].reason == RejectionReason.ALREADY_KNOWN
        assert r.rejections[0].gate == Gate.NOVELTY

    def test_accepts_genuinely_new(self):
        known = ["EU gas storage was at 94 percent of capacity in November 2026"]
        r = run_pipeline("q", [cand("Nordex won a 1.2 GW order in Spain")], known=known)
        assert len(r.evidence) == 1


class TestScoreGate:
    def test_rejects_low_confidence(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent", confidence=0.1)])
        assert r.rejections[0].reason == RejectionReason.LOW_CONFIDENCE

    def test_accepts_at_threshold(self):
        cfg = PipelineConfig(min_confidence=0.3)
        r = run_pipeline("q", [cand("gas storage at 94 percent", confidence=0.3)], config=cfg)
        assert len(r.evidence) == 1


class TestProvenance:
    def test_accepted_evidence_has_full_chain(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent")])
        gates = [s.gate for s in r.evidence[0].provenance]
        assert gates == [Gate.INGEST, Gate.VERIFY, Gate.DEDUPE, Gate.NOVELTY, Gate.SCORE]

    def test_report_finish_sets_timestamp(self):
        r = run_pipeline("q", [])
        assert r.finished_at != ""


class TestReportShape:
    def test_json_is_serialisable(self):
        import json

        r = run_pipeline("q", [cand("gas storage at 94 percent")])
        parsed = json.loads(r.to_json())
        assert parsed["summary"]["accepted"] == 1
        assert parsed["evidence"][0]["fingerprint"]
        assert parsed["evidence"][0]["provenance"][0]["gate"] == "ingest"

    def test_pipeline_is_reusable_across_runs(self):
        p = Pipeline("q")
        p.run([cand("gas storage at 94 percent")])
        r2 = p.run([cand("power price 82 eur", "https://b.com/x")])
        # The second run appends to the same report, so both are present.
        assert len(r2.evidence) == 2

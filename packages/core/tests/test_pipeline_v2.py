from __future__ import annotations

import pytest

from provminer.models import Gate, RejectionReason, Source
from provminer.pipeline import Candidate, Pipeline, PipelineConfig, run_pipeline
from provminer.similarity import StaticSimilarity
from provminer.text import EntityResolver


def cand(claim: str, url: str = "https://example.com/a", **kw) -> Candidate:
    return Candidate(claim=claim, source=Source(url=url), **kw)


class TestWindowing:
    def test_since_rejects_earlier(self):
        cfg = PipelineConfig(max_age_days=0, since="2026-01-01T00:00:00Z")
        r = run_pipeline("q", [cand("gas at 94 percent", observed_at="2025-06-01T00:00:00Z")], config=cfg)
        assert r.rejections[0].reason == RejectionReason.OUT_OF_SCOPE
        assert r.rejections[0].gate == Gate.VERIFY

    def test_since_accepts_later(self):
        cfg = PipelineConfig(max_age_days=0, since="2026-01-01T00:00:00Z")
        r = run_pipeline("q", [cand("gas at 94 percent", observed_at="2026-06-01T00:00:00Z")], config=cfg)
        assert len(r.evidence) == 1

    def test_until_rejects_at_or_after(self):
        cfg = PipelineConfig(max_age_days=0, until="2026-01-01T00:00:00Z")
        r = run_pipeline("q", [cand("gas at 94 percent", observed_at="2026-01-01T00:00:00Z")], config=cfg)
        assert r.rejections[0].reason == RejectionReason.OUT_OF_SCOPE

    def test_until_accepts_before(self):
        cfg = PipelineConfig(max_age_days=0, until="2026-01-01T00:00:00Z")
        r = run_pipeline("q", [cand("gas at 94 percent", observed_at="2025-06-01T00:00:00Z")], config=cfg)
        assert len(r.evidence) == 1

    def test_both_bounds(self):
        cfg = PipelineConfig(max_age_days=0, since="2026-01-01T00:00:00Z", until="2026-12-01T00:00:00Z")
        r = run_pipeline(
            "q",
            [
                cand("alpha beta 1", observed_at="2025-06-01T00:00:00Z"),
                cand("gamma delta 2", "https://b.com/x", observed_at="2026-06-01T00:00:00Z"),
                cand("epsilon zeta 3", "https://c.com/x", observed_at="2027-06-01T00:00:00Z"),
            ],
            config=cfg,
        )
        assert len(r.evidence) == 1
        assert len(r.rejections) == 2

    def test_bad_since_raises(self):
        cfg = PipelineConfig(since="not a date")
        with pytest.raises(ValueError, match="config.since"):
            run_pipeline("q", [cand("gas at 94 percent", observed_at="2026-06-01T00:00:00Z")], config=cfg)


class TestNumericConflictGuard:
    def test_different_numbers_are_not_duplicates(self):
        r = run_pipeline("q", [cand("EU gas storage at 94 percent"), cand("EU gas storage at 84 percent", "https://b.com/x")])
        assert len(r.evidence) == 2

    def test_same_number_different_format_is_duplicate(self):
        r = run_pipeline("q", [cand("EU gas storage at 94 percent"), cand("EU gas storage at 0.94", "https://b.com/x")])
        assert len(r.evidence) == 1
        assert r.rejections[0].reason == RejectionReason.DUPLICATE

    def test_guard_can_be_disabled(self):
        cfg = PipelineConfig(numeric_conflict_guard=False, duplicate_threshold=0.5)
        r = run_pipeline(
            "q",
            [cand("EU gas storage at 94 percent"), cand("EU gas storage at 84 percent", "https://b.com/x")],
            config=cfg,
        )
        assert len(r.evidence) == 1


class TestEntityResolution:
    def test_aliases_make_duplicates(self):
        cfg = PipelineConfig(resolver=EntityResolver({"nordex": ["nordex se"]}))
        r = run_pipeline(
            "q",
            [cand("Nordex SE won a 1.2 GW order"), cand("Nordex won a 1.2 GW order", "https://b.com/x")],
            config=cfg,
        )
        assert len(r.evidence) == 1


class TestPluggableSimilarity:
    def test_custom_similarity_drives_dedupe(self):
        cfg = PipelineConfig(similarity=StaticSimilarity({("alpha", "beta"): 0.99}))
        r = run_pipeline("q", [cand("alpha"), cand("beta", "https://b.com/x")], config=cfg)
        assert len(r.evidence) == 1
        assert r.rejections[0].reason == RejectionReason.DUPLICATE

    def test_custom_similarity_drives_novelty(self):
        cfg = PipelineConfig(similarity=StaticSimilarity({("alpha", "known thing"): 0.99}))
        r = run_pipeline("q", [cand("alpha")], known=["known thing"], config=cfg)
        assert r.rejections[0].reason == RejectionReason.ALREADY_KNOWN

    def test_default_engine_is_jaccard(self):
        p = Pipeline("q")
        assert p._similarity.name == "jaccard"


class TestImpactScoring:
    def test_impact_is_recorded(self):
        r = run_pipeline("q", [cand("Nordex won a 1.2 GW order in November 2026", confidence=0.9, observed_at="2026-11-18T00:00:00Z")])
        assert 0.0 < r.evidence[0].impact <= 1.0

    def test_impact_in_json(self):
        r = run_pipeline("q", [cand("gas at 94 percent", confidence=0.9)])
        assert "impact" in r.to_dict()["evidence"][0]

    def test_higher_confidence_raises_impact(self):
        p = Pipeline("q")
        low = p.impact(cand("gas at 94 percent", confidence=0.4))
        high = p.impact(cand("gas at 94 percent", confidence=0.9))
        assert high > low

    def test_fresher_evidence_scores_higher(self):
        p = Pipeline("q")
        fresh = p.impact(cand("gas at 94 percent", observed_at="2026-11-30T00:00:00Z"))
        old = p.impact(cand("gas at 94 percent", observed_at="2026-09-01T00:00:00Z"))
        assert fresh > old

    def test_specificity_counts_numbers_and_entities(self):
        p = Pipeline("q")
        vague = p._specificity("something happened")
        specific = p._specificity("Nordex SE won a 1.2 GW order in Aragon in November 2026")
        assert specific > vague

    def test_min_impact_rejects(self):
        cfg = PipelineConfig(min_impact=0.99)
        r = run_pipeline("q", [cand("gas at 94 percent", confidence=0.5)], config=cfg)
        assert r.rejections[0].reason == RejectionReason.LOW_CONFIDENCE
        assert "impact" in r.rejections[0].detail

    def test_min_impact_zero_disables(self):
        cfg = PipelineConfig(min_impact=0.0)
        r = run_pipeline("q", [cand("gas at 94 percent", confidence=0.5)], config=cfg)
        assert len(r.evidence) == 1

    def test_impact_weights_are_normalised(self):
        p = Pipeline("q", PipelineConfig(impact_weights=(1.0, 1.0, 1.0)))
        assert 0.0 <= p.impact(cand("gas at 94 percent", confidence=0.5)) <= 1.0


class TestExtractionNote:
    def test_note_survives_to_evidence(self):
        r = run_pipeline("q", [cand("gas at 94 percent", extraction_note="page-claims")])
        assert r.evidence[0].extraction_note == "page-claims"
        assert r.to_dict()["evidence"][0]["extraction_note"] == "page-claims"


# --- Regression tests for the review findings -----------------------------


class TestWindowRequiresDates:
    """A requested window must not silently widen to "everything undated"."""

    def test_undated_candidate_is_rejected_when_since_is_set(self):
        cfg = PipelineConfig(since="2026-01-01T00:00:00Z")
        r = run_pipeline("q", [cand("gas storage at 94 percent")], config=cfg)
        assert len(r.evidence) == 0
        assert r.rejections[0].reason == RejectionReason.OUT_OF_SCOPE
        assert "no observed_at" in r.rejections[0].detail

    def test_undated_candidate_is_rejected_when_until_is_set(self):
        cfg = PipelineConfig(until="2026-12-31T00:00:00Z")
        r = run_pipeline("q", [cand("gas storage at 94 percent")], config=cfg)
        assert len(r.evidence) == 0
        assert r.rejections[0].reason == RejectionReason.OUT_OF_SCOPE

    def test_undated_candidate_is_accepted_without_a_window(self):
        r = run_pipeline("q", [cand("gas storage at 94 percent")])
        assert len(r.evidence) == 1

    def test_dated_candidate_inside_the_window_still_passes(self):
        cfg = PipelineConfig(since="2026-01-01T00:00:00Z", until="2026-12-31T00:00:00Z")
        r = run_pipeline(
            "q",
            [cand("gas storage at 94 percent", observed_at="2026-11-01T00:00:00Z")],
            config=cfg,
        )
        assert len(r.evidence) == 1


class TestBlockedDomainMatchesHostname:
    """A blocklist entry must catch the host whatever the port or userinfo."""

    def test_blocked_domain_with_port_is_rejected(self):
        cfg = PipelineConfig(blocked_domains=("example.com",))
        r = run_pipeline("q", [cand("a b c", "https://example.com:8443/x")], config=cfg)
        assert r.rejections[0].reason == RejectionReason.UNVERIFIABLE

    def test_blocked_domain_with_userinfo_is_rejected(self):
        cfg = PipelineConfig(blocked_domains=("example.com",))
        r = run_pipeline("q", [cand("a b c", "https://user:pw@example.com/x")], config=cfg)
        assert r.rejections[0].reason == RejectionReason.UNVERIFIABLE

    def test_a_different_host_is_still_allowed(self):
        cfg = PipelineConfig(blocked_domains=("example.com",))
        r = run_pipeline("q", [cand("a b c", "https://notexample.com/x")], config=cfg)
        assert len(r.evidence) == 1

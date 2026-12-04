from __future__ import annotations

import pytest

from provminer.models import (
    Evidence,
    Gate,
    MiningReport,
    Rejection,
    RejectionReason,
    Source,
    fingerprint,
    jaccard,
    normalise,
    tokens,
)


class TestNormalise:
    def test_lowercases_and_strips_punctuation(self):
        assert normalise("Solar Output, 12%!") == "solar output 12"

    def test_collapses_whitespace(self):
        assert normalise("a   b\n\tc") == "a b c"


class TestTokens:
    def test_drops_stopwords(self):
        assert tokens("the price of the gas") == ["price", "gas"]

    def test_drops_single_characters(self):
        assert tokens("a b c price") == ["price"]


class TestFingerprint:
    def test_word_order_does_not_matter(self):
        a = fingerprint("Solar output rose 12% in Q3")
        b = fingerprint("in Q3 solar output rose 12%")
        assert a == b

    def test_different_claims_differ(self):
        assert fingerprint("gas storage at 94%") != fingerprint("gas storage at 84%")

    def test_is_stable_across_calls(self):
        c = "Nordex won a 1.2 GW order"
        assert fingerprint(c) == fingerprint(c)


class TestJaccard:
    def test_identical_is_one(self):
        assert jaccard("alpha beta gamma", "alpha beta gamma") == 1.0

    def test_disjoint_is_zero(self):
        assert jaccard("alpha beta", "gamma delta") == 0.0

    def test_partial_overlap(self):
        # {alpha,beta,gamma} vs {alpha,beta,delta} → 2 shared / 4 union
        assert jaccard("alpha beta gamma", "alpha beta delta") == pytest.approx(0.5)

    def test_empty_is_zero(self):
        assert jaccard("", "alpha beta") == 0.0


class TestSource:
    def test_requires_url(self):
        with pytest.raises(ValueError):
            Source(url="")

    def test_domain_extraction(self):
        assert Source(url="https://example.com/a/b").domain == "example.com"

    def test_domain_ignores_port_path(self):
        # The hostname is what a blocklist matches on, so the port must not be
        # part of it: a blocked "example.com" has to catch :8443 too.
        assert Source(url="http://sub.example.org:8080/x").domain == "sub.example.org"

    def test_domain_ignores_userinfo(self):
        assert Source(url="https://user:pw@example.com/x").domain == "example.com"

    def test_domain_of_garbage_is_empty(self):
        assert Source(url="not a url").domain == ""


class TestEvidence:
    def test_fingerprint_matches_claim(self):
        e = Evidence(
            claim="Gas storage at 94%",
            source=Source(url="https://example.com"),
            observed_at="2026-11-01T00:00:00Z",
            confidence=0.9,
        )
        assert e.fingerprint == fingerprint("Gas storage at 94%")

    def test_to_dict_rounds_confidence(self):
        e = Evidence(
            claim="storage ninety four percent",
            source=Source(url="https://example.com"),
            observed_at="2026-11-01T00:00:00Z",
            confidence=0.123456789,
        )
        assert e.to_dict()["confidence"] == 0.1235


class TestMiningReport:
    def test_acceptance_rate(self):
        r = MiningReport(query="q")
        r.evidence = [
            Evidence("alpha beta", Source(url="https://e.com"), "2026-01-01T00:00:00Z", 0.9)
        ]
        r.rejections = [
            Rejection("gamma delta", RejectionReason.OPINION, Gate.VERIFY),
            Rejection("epsilon zeta", RejectionReason.STALE, Gate.VERIFY),
        ]
        assert r.acceptance_rate == pytest.approx(1 / 3)

    def test_empty_report_has_zero_rate(self):
        assert MiningReport(query="q").acceptance_rate == 0.0

    def test_rejection_counts_sorted(self):
        r = MiningReport(query="q")
        r.rejections = [
            Rejection("alpha", RejectionReason.OPINION, Gate.VERIFY),
            Rejection("beta", RejectionReason.OPINION, Gate.VERIFY),
            Rejection("gamma", RejectionReason.STALE, Gate.VERIFY),
        ]
        assert list(r.rejection_counts().items()) == [("opinion", 2), ("stale", 1)]

    def test_markdown_contains_both_sections(self):
        r = MiningReport(query="q")
        r.evidence = [
            Evidence("alpha beta", Source(url="https://e.com"), "2026-01-01T00:00:00Z", 0.9)
        ]
        r.rejections = [Rejection("gamma delta", RejectionReason.OPINION, Gate.VERIFY, "marker")]
        md = r.to_markdown()
        assert "## Accepted evidence" in md
        assert "## Rejection log" in md
        assert "opinion" in md

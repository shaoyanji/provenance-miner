from __future__ import annotations

import pytest

from provminer.calibration import (
    Band,
    Outcome,
    calibrate,
    outcomes_from_report,
)
from provminer.models import Evidence, MiningReport, Source


def out(conf: float, held: bool, claim: str = "c") -> Outcome:
    return Outcome(claim, conf, held)


class TestOutcome:
    def test_rejects_out_of_range(self):
        with pytest.raises(ValueError, match="confidence must be in"):
            Outcome("c", 1.5, True)

    def test_accepts_bounds(self):
        Outcome("c", 0.0, False)
        Outcome("c", 1.0, True)


class TestBand:
    def test_hit_rate(self):
        b = Band(0.8, 0.9, total=10, held=8)
        assert b.hit_rate == pytest.approx(0.8)

    def test_empty_hit_rate(self):
        assert Band(0.8, 0.9).hit_rate == 0.0

    def test_gap_positive_when_overconfident(self):
        b = Band(0.8, 0.9, total=10, held=5)
        assert b.gap > 0

    def test_gap_negative_when_underconfident(self):
        b = Band(0.8, 0.9, total=10, held=10)
        assert b.gap < 0

    def test_label(self):
        assert Band(0.8, 0.9).label == "0.8–0.9"


class TestCalibrate:
    def test_buckets_by_band(self):
        r = calibrate([out(0.85, True), out(0.85, False), out(0.55, True)])
        bands = {b.label: b for b in r.bands}
        assert bands["0.8–0.9"].total == 2
        assert bands["0.5–0.6"].total == 1

    def test_upper_edge_goes_to_last_band(self):
        r = calibrate([out(1.0, True)])
        assert r.bands[-1].total == 1

    def test_zero_goes_to_first_band(self):
        r = calibrate([out(0.0, False)])
        assert r.bands[0].total == 1

    def test_totals(self):
        r = calibrate([out(0.9, True), out(0.9, True), out(0.4, False)])
        assert r.total == 3
        assert r.held == 2
        assert r.hit_rate == pytest.approx(2 / 3)

    def test_mean_confidence(self):
        r = calibrate([out(0.4, True), out(0.8, True)])
        assert r.mean_confidence == pytest.approx(0.6)

    def test_brier_perfect(self):
        r = calibrate([out(1.0, True), out(0.0, False)])
        assert r.brier == pytest.approx(0.0)

    def test_brier_coinflip(self):
        r = calibrate([out(0.5, True), out(0.5, False)])
        assert r.brier == pytest.approx(0.25)

    def test_empty(self):
        r = calibrate([])
        assert r.total == 0
        assert r.brier == 0.0
        assert r.mean_confidence == 0.0

    def test_requires_two_edges(self):
        with pytest.raises(ValueError, match="at least two"):
            calibrate([], bands=(0.5,))

    def test_requires_ascending(self):
        with pytest.raises(ValueError, match="ascending"):
            calibrate([], bands=(0.9, 0.5))

    def test_worst_band(self):
        r = calibrate([out(0.85, False), out(0.85, False), out(0.55, True)])
        worst = r.worst_band
        assert worst is not None
        assert worst.label == "0.8–0.9"

    def test_no_worst_band_when_all_underconfident(self):
        r = calibrate([out(0.55, True), out(0.55, True)])
        assert r.worst_band is None


class TestCalibrationMarkdown:
    def test_renders_table(self):
        md = calibrate([out(0.85, True), out(0.85, False)]).to_markdown()
        assert "| Band | n | Held |" in md
        assert "0.8–0.9" in md

    def test_empty_message(self):
        assert "No outcomes recorded" in calibrate([]).to_markdown()

    def test_names_overconfident_band(self):
        md = calibrate([out(0.85, False), out(0.85, False)]).to_markdown()
        assert "Overconfident band" in md

    def test_clean_message_when_calibrated(self):
        md = calibrate([out(0.55, True), out(0.55, True)]).to_markdown()
        assert "No band is overconfident" in md


class TestOutcomesFromReport:
    def test_uses_verdicts_by_fingerprint(self):
        r = MiningReport(query="q")
        e = Evidence("gas storage at 94 percent", Source(url="https://e.com"), "2026-11-01T00:00:00Z", 0.9)
        r.evidence = [e]
        got = outcomes_from_report(r, {e.fingerprint: True})
        assert len(got) == 1
        assert got[0].held is True
        assert got[0].confidence == 0.9

    def test_skips_unjudged(self):
        r = MiningReport(query="q")
        r.evidence = [Evidence("x", Source(url="https://e.com"), "", 0.9)]
        assert outcomes_from_report(r, {}) == []


# --- Regression test for the review finding -------------------------------


class TestBandUsesMeanConfidence:
    """A wide band must be judged on what was actually claimed."""

    def test_mean_confidence_is_used_not_the_midpoint(self):
        b = Band(0.0, 0.5, total=2, held=0, confidence_sum=0.98)
        # midpoint would be 0.25; the real mean is 0.49
        assert b.mean_confidence == pytest.approx(0.49)
        assert b.gap == pytest.approx(0.49)

    def test_a_wide_band_can_show_overconfidence(self):
        # Two outcomes at 0.49 that both failed: the midpoint hides this.
        report = calibrate([Outcome("a", 0.49, False), Outcome("b", 0.49, False)])
        band = report.bands[0]
        assert band.mean_confidence == pytest.approx(0.49)
        assert band.gap > 0.4

    def test_band_without_confidence_data_falls_back_to_midpoint(self):
        b = Band(0.8, 0.9, total=10, held=5)
        assert b.mean_confidence == pytest.approx(0.85)

    def test_to_dict_exposes_mean_confidence(self):
        b = Band(0.0, 0.5, total=1, held=1, confidence_sum=0.4)
        assert b.to_dict()["mean_confidence"] == pytest.approx(0.4)

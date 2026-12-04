from __future__ import annotations

import pytest

from provminer.similarity import (
    EmbeddingSimilarity,
    HybridSimilarity,
    JaccardSimilarity,
    StaticSimilarity,
    best_match,
    cosine,
)
from provminer.text import EntityResolver


class TestCosine:
    def test_identical_is_one(self):
        assert cosine([1, 2, 3], [1, 2, 3]) == pytest.approx(1.0)

    def test_orthogonal_is_zero(self):
        assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)

    def test_opposite_clamps_to_zero(self):
        assert cosine([1, 0], [-1, 0]) == 0.0

    def test_zero_vector_is_zero(self):
        assert cosine([0, 0], [1, 1]) == 0.0

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError, match="length mismatch"):
            cosine([1, 2], [1, 2, 3])


class TestJaccardSimilarity:
    def test_identical(self):
        assert JaccardSimilarity().score("alpha beta", "alpha beta") == 1.0

    def test_disjoint(self):
        assert JaccardSimilarity().score("alpha beta", "gamma delta") == 0.0

    def test_numeric_aware_matches_fraction_to_percent(self):
        s = JaccardSimilarity(numeric_aware=True)
        assert s.score("gas storage at 94%", "gas storage at 0.94") == 1.0

    def test_numeric_aware_off_does_not(self):
        s = JaccardSimilarity(numeric_aware=False)
        assert s.score("gas storage at 94 percent", "gas storage at 0.94") < 1.0

    def test_entity_resolution(self):
        r = EntityResolver({"nordex": ["nordex se"]})
        s = JaccardSimilarity(resolver=r)
        assert s.score("Nordex SE won the order", "Nordex won the order") == 1.0

    def test_empty_is_zero(self):
        assert JaccardSimilarity().score("", "alpha") == 0.0


class TestEmbeddingSimilarity:
    @staticmethod
    def _embed(text: str):
        # A toy embedding: character-count buckets. Deterministic, no model.
        vec = [0.0] * 8
        for ch in text.lower():
            if ch.isalpha():
                vec[ord(ch) % 8] += 1.0
        return vec

    def test_identical_text_is_one(self):
        s = EmbeddingSimilarity(embed=self._embed)
        assert s.score("gas storage", "gas storage") == pytest.approx(1.0)

    def test_caches_vectors(self):
        calls = []

        def embed(text):
            calls.append(text)
            return [1.0, 0.0]

        s = EmbeddingSimilarity(embed=embed)
        s.score("a", "b")
        s.score("a", "b")
        assert calls == ["a", "b"]

    def test_numeric_guard_blocks_conflicting_numbers(self):
        s = EmbeddingSimilarity(embed=lambda t: [1.0, 0.0], guard_numbers=True)
        assert s.score("storage at 94%", "storage at 84%") == 0.0

    def test_numeric_guard_can_be_disabled(self):
        s = EmbeddingSimilarity(embed=lambda t: [1.0, 0.0], guard_numbers=False)
        assert s.score("storage at 94%", "storage at 84%") == pytest.approx(1.0)


class TestHybridSimilarity:
    def test_takes_the_max(self):
        h = HybridSimilarity([StaticSimilarity({("a", "b"): 0.2}), StaticSimilarity({("a", "b"): 0.9})])
        assert h.score("a", "b") == 0.9

    def test_empty_parts_is_zero(self):
        assert HybridSimilarity([]).score("a", "b") == 0.0


class TestStaticSimilarity:
    def test_lookup_both_directions(self):
        s = StaticSimilarity({("a", "b"): 0.7})
        assert s.score("a", "b") == 0.7
        assert s.score("b", "a") == 0.7

    def test_default(self):
        assert StaticSimilarity(default=0.1).score("x", "y") == 0.1


class TestBestMatch:
    def test_returns_highest(self):
        s = StaticSimilarity({("q", "a"): 0.3, ("q", "b"): 0.8})
        score, item = best_match("q", ["a", "b"], s)
        assert score == 0.8
        assert item == "b"

    def test_empty_set(self):
        assert best_match("q", [], JaccardSimilarity()) == (0.0, "")

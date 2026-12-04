"""Pluggable similarity for the dedupe and novelty gates.

v0.0.1 hard-coded Jaccard over raw tokens inside the pipeline. That made the
gates impossible to improve without editing them. This module is the seam: a
``Similarity`` is anything that can score two claims in ``[0, 1]``, and the
pipeline takes one as configuration.

Three implementations ship, all dependency-free:

``JaccardSimilarity``   token-set overlap, optionally numeric- and entity-aware
``EmbeddingSimilarity`` cosine over caller-supplied vectors (bring your own model)
``HybridSimilarity``    max of several, so a lexical *or* a semantic match fires

``EmbeddingSimilarity`` deliberately does not bundle a model. It takes an
``embed`` callable, so you can wire in OpenAI, sentence-transformers, or a local
hashing trick without this library growing a dependency or a network call.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from .models import tokens
from .text import EntityResolver, canonical_tokens, numbers_conflict


class Similarity(Protocol):
    """Anything that can score how alike two claims are."""

    name: str

    def score(self, a: str, b: str) -> float: ...


@dataclass
class JaccardSimilarity:
    """Token-set overlap.

    With ``numeric_aware`` (the default) numbers and entity names are
    canonicalised first, so ``94%`` matches ``0.94`` and ``Nordex SE`` matches
    ``Nordex``. With it off this is exactly the v0.0.1 behaviour.
    """

    numeric_aware: bool = True
    resolver: EntityResolver | None = None
    name: str = "jaccard"

    def _tokens(self, text: str) -> set[str]:
        if not self.numeric_aware and self.resolver is None:
            return set(tokens(text))
        return set(canonical_tokens(text, resolver=self.resolver, numeric_aware=self.numeric_aware))

    def score(self, a: str, b: str) -> float:
        ta, tb = self._tokens(a), self._tokens(b)
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / len(ta | tb)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity, clamped to ``[0, 1]``.

    Negative similarity is clamped to zero: two claims that point in opposite
    directions are not "0% alike", they are simply unrelated, and a negative
    number in a threshold comparison is a bug waiting to happen.
    """
    if len(a) != len(b):
        raise ValueError(f"vector length mismatch: {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


@dataclass
class EmbeddingSimilarity:
    """Cosine over vectors from a caller-supplied ``embed`` function.

    ``EmbeddingSimilarity(embed=my_model.encode)``. Vectors are cached per
    claim string, so a run over a thousand candidates embeds each distinct
    claim once.

    ``guard_numbers`` (on by default) refuses to call two claims similar when
    they assert conflicting numbers, however close their vectors are. That is
    the failure mode embeddings have and token overlap does not: ``"94%"`` and
    ``"84%"`` sit almost on top of each other in vector space.
    """

    embed: Callable[[str], Sequence[float]]
    guard_numbers: bool = True
    name: str = "embedding"
    _cache: dict[str, Sequence[float]] = field(default_factory=dict, init=False, repr=False)

    def _vec(self, text: str) -> Sequence[float]:
        if text not in self._cache:
            self._cache[text] = list(self.embed(text))
        return self._cache[text]

    def score(self, a: str, b: str) -> float:
        if self.guard_numbers and numbers_conflict(a, b):
            return 0.0
        return cosine(self._vec(a), self._vec(b))


@dataclass
class HybridSimilarity:
    """The maximum of several similarities.

    A duplicate is a duplicate if *either* the words match *or* the meaning
    does. Taking the max means adding an embedding model can only ever catch
    more duplicates, never lose one the lexical check already found.
    """

    parts: Sequence[Similarity]
    name: str = "hybrid"

    def score(self, a: str, b: str) -> float:
        if not self.parts:
            return 0.0
        return max(p.score(a, b) for p in self.parts)


@dataclass
class StaticSimilarity:
    """A fixed table of scores, for tests and for replaying a recorded run."""

    table: Mapping[tuple[str, str], float] = field(default_factory=dict)
    default: float = 0.0
    name: str = "static"

    def score(self, a: str, b: str) -> float:
        return self.table.get((a, b), self.table.get((b, a), self.default))


def best_match(
    claim: str,
    against: Sequence[str],
    similarity: Similarity,
) -> tuple[float, str]:
    """Highest-scoring candidate in ``against``, and its score.

    Returns ``(0.0, "")`` for an empty comparison set.
    """
    best_score, best_item = 0.0, ""
    for other in against:
        s = similarity.score(claim, other)
        if s > best_score:
            best_score, best_item = s, other
    return best_score, best_item

"""Text canonicalisation: numeric-aware tokens and entity resolution.

The v0.0.1 fingerprint compares *words*. That is enough to collapse
``"in Q3, solar output rose 12%"`` onto ``"Solar output rose 12% in Q3"``, but it
fails on the two things that actually differ between syndicated copies of the
same fact:

* **Number formatting.** ``94%``, ``94 percent``, ``94 pct`` and ``0.94`` are one
  claim written four ways. Token overlap sees four different strings.
* **Entity naming.** ``Nordex``, ``Nordex SE`` and ``NORDEX SE`` are one company.

This module fixes both, without a dependency and without a model:

``canonical_tokens``   content tokens with numbers and entities normalised
``numeric_facts``      the set of canonical numbers a claim asserts
``EntityResolver``     alias table + corporate-suffix stripping

Nothing here changes :func:`provminer.models.fingerprint`. That function is the
v0.0.1 contract and stays byte-stable; the numeric-aware path is opt-in through
:class:`provminer.similarity.JaccardSimilarity` and ``PipelineConfig``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# stopwords
# --------------------------------------------------------------------------

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "for",
        "from",
        "had",
        "has",
        "have",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    ]
)

# --------------------------------------------------------------------------
# numeric canonicalisation
# --------------------------------------------------------------------------

# Units we recognise after a number. Order matters: longest first so
# "eur/mwh" wins over "eur".
_UNITS: tuple[str, ...] = (
    "eur/mwh",
    "usd/mwh",
    "gbp/mwh",
    "eur/mw",
    "usd/mw",
    "twh",
    "gwh",
    "mwh",
    "kwh",
    "gw",
    "mw",
    "kw",
    "bn",
    "billion",
    "million",
    "mn",
    "tn",
    "tonnes",
    "tonne",
    "tons",
    "ton",
    "kg",
    "km",
    "mm",
    "cm",
    "hz",
    "c",
    "k",
)

_UNIT_ALIASES: Mapping[str, str] = {
    "%": "pct",
    "billion": "bn",
    "million": "mn",
    "mn": "mn",
    "tn": "tn",
    "tonnes": "t",
    "tonne": "t",
    "tons": "t",
    "ton": "t",
    "percent": "pct",
    "pct": "pct",
    "percentage": "pct",
}

# A number, optionally followed by a percent sign or a unit word.
_NUMBER = re.compile(
    r"(?<![\w.])"
    r"(?P<num>-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"\s*"
    r"(?P<unit>%|percent|pct|percentage|" + "|".join(re.escape(u) for u in _UNITS) + r")?"
    r"(?![\w])",
    re.IGNORECASE,
)

_NON_WORD = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")


def _fmt(value: float) -> str:
    """Render a float without a trailing ``.0`` and without float noise."""
    if value == int(value):
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _canonical_number(num: str, unit: str | None) -> str | None:
    """Turn one numeric match into a canonical token, or ``None`` to drop it.

    ``94%`` / ``94 percent`` / ``0.94`` all become ``94pct``.
    ``1.2 GW`` becomes ``1.2gw``. A bare ``2026`` stays ``2026``.
    """
    raw = num.replace(",", "")
    try:
        value = float(raw)
    except ValueError:  # pragma: no cover - regex guarantees a number
        return None

    unit = (unit or "").lower()
    unit = _UNIT_ALIASES.get(unit, unit)

    if unit == "pct":
        # An explicit percent value is already a percentage: "0.5%" means half
        # a percent, not 50%. Only a *bare* decimal below 1 is a fraction that
        # should be scaled, and that case is handled below.
        return f"{_fmt(value)}pct"

    # A bare decimal below 1 with no unit is a fraction of something: treat it
    # as a percentage so "0.94" and "94%" meet.
    if not unit and value < 1 and "." in raw:
        return f"{_fmt(value * 100)}pct"

    if unit:
        return f"{_fmt(value)}{unit}"
    return _fmt(value)


def numeric_facts(text: str) -> frozenset[str]:
    """The canonical numbers a claim asserts, as a set.

    ``numeric_facts("EU gas storage at 94%")`` → ``{"94pct"}``
    ``numeric_facts("EU gas storage at 0.94")`` → ``{"94pct"}``
    """
    out: set[str] = set()
    for m in _NUMBER.finditer(text):
        tok = _canonical_number(m.group("num"), m.group("unit"))
        if tok is not None:
            out.add(tok)
    return frozenset(out)


def numbers_conflict(a: str, b: str) -> bool:
    """True when two claims assert incompatible numbers.

    Two claims conflict when they share a numeric *dimension* (the unit) but
    disagree on the value: ``94%`` vs ``84%`` conflict, ``94%`` vs ``82 EUR/MWh``
    do not. A claim with no numbers never conflicts.
    """
    fa, fb = numeric_facts(a), numeric_facts(b)
    if not fa or not fb:
        return False
    by_unit_a = _by_unit(fa)
    by_unit_b = _by_unit(fb)
    shared = set(by_unit_a) & set(by_unit_b)
    if not shared:
        return False
    return any(by_unit_a[u] != by_unit_b[u] for u in shared)


def _by_unit(facts: Iterable[str]) -> dict[str, frozenset[str]]:
    """Group canonical numeric tokens by their unit suffix."""
    groups: dict[str, set[str]] = {}
    for f in facts:
        m = re.match(r"^-?[\d.]+(?P<unit>[a-z/]*)$", f)
        unit = m.group("unit") if m else ""
        groups.setdefault(unit, set()).add(f)
    return {u: frozenset(v) for u, v in groups.items()}


# --------------------------------------------------------------------------
# entity resolution
# --------------------------------------------------------------------------

# Corporate suffixes that carry no identity. Stripped from the *end* of a
# multi-token entity only, so "AG" inside a sentence is untouched.
_CORP_SUFFIXES: frozenset[str] = frozenset(
    {
        "se",
        "inc",
        "ltd",
        "limited",
        "gmbh",
        "ag",
        "corp",
        "corporation",
        "plc",
        "sa",
        "nv",
        "bv",
        "spa",
        "co",
        "company",
        "group",
        "holdings",
        "holding",
        "llc",
        "lp",
        "kk",
        "oy",
        "ab",
        "as",
        "asa",
    }
)


@dataclass
class EntityResolver:
    """Maps surface forms of an entity onto one canonical name.

    ``EntityResolver({"nordex": ["nordex se", "nordex ag"]})`` makes
    ``"Nordex SE"`` and ``"NORDEX AG"`` both resolve to ``nordex``.

    With no aliases supplied it still strips corporate suffixes, so
    ``"Nordex SE"`` → ``nordex`` and ``"Siemens AG"`` → ``siemens``.
    """

    aliases: Mapping[str, Sequence[str]] = field(default_factory=dict)
    strip_suffixes: bool = True
    _lookup: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._lookup = {}
        for canonical, variants in self.aliases.items():
            key = _norm_entity(canonical)
            self._lookup[key] = key
            for v in variants:
                self._lookup[_norm_entity(v)] = key

    def resolve(self, token: str) -> str:
        """Canonical form of one token or short phrase."""
        key = _norm_entity(token)
        if key in self._lookup:
            return self._lookup[key]
        if self.strip_suffixes:
            stripped = _strip_suffix(key)
            if stripped != key:
                return self._lookup.get(stripped, stripped)
        return key

    def resolve_tokens(self, toks: Sequence[str]) -> list[str]:
        """Resolve adjacent tokens that form a known multi-word entity.

        Corporate suffixes are dropped rather than rewritten, so ``"Nordex SE"``
        and ``"Nordex AG"`` both reduce to ``["nordex"]``.
        """
        out: list[str] = []
        i = 0
        while i < len(toks):
            matched = False
            # Try the longest phrase first (up to 4 tokens).
            for span in range(min(4, len(toks) - i), 1, -1):
                phrase = " ".join(toks[i : i + span])
                key = _norm_entity(phrase)
                if key in self._lookup:
                    out.append(self._lookup[key])
                    i += span
                    matched = True
                    break
            if matched:
                continue

            tok = toks[i]
            # A corporate suffix is only meaningless when it is acting as a
            # suffix, i.e. it directly follows the name it belongs to. Standalone
            # "group" or "company" can carry meaning ("the group reported..."),
            # so dropping those would make distinct claims look identical to the
            # similarity and novelty gates.
            # A suffix needs a name in front of it. "the group reported" has an
            # article there, so "group" is a noun and must be kept.
            is_suffix_position = (
                bool(out)
                and out[-1] not in _CORP_SUFFIXES
                and out[-1] not in STOPWORDS
            )
            if self.strip_suffixes and is_suffix_position and tok in _CORP_SUFFIXES:
                i += 1
                continue

            resolved = self.resolve(tok)
            if self.strip_suffixes and is_suffix_position and resolved in _CORP_SUFFIXES:
                i += 1
                continue
            out.append(resolved)
            i += 1
        return out


def _norm_entity(text: str) -> str:
    return _WS.sub(" ", _NON_WORD.sub(" ", text.lower())).strip()


def _strip_suffix(key: str) -> str:
    parts = key.split()
    while len(parts) > 1 and parts[-1] in _CORP_SUFFIXES:
        parts.pop()
    return " ".join(parts)


# --------------------------------------------------------------------------
# canonical tokens
# --------------------------------------------------------------------------

_DEFAULT_RESOLVER = EntityResolver()


def canonical_tokens(
    text: str,
    *,
    resolver: EntityResolver | None = None,
    numeric_aware: bool = True,
    drop_numbers: bool = False,
) -> list[str]:
    """Content tokens with numbers and entity names normalised.

    ``canonical_tokens("EU gas storage at 94 percent")``
        → ``["eu", "gas", "storage", "94pct"]``
    ``canonical_tokens("EU gas storage at 0.94")``
        → ``["eu", "gas", "storage", "94pct"]``
    ``canonical_tokens("Nordex SE won the order")``
        → ``["nordex", "won", "order"]``
    """
    res = resolver or _DEFAULT_RESOLVER

    # Pull numbers out first so punctuation stripping cannot mangle them.
    facts: list[str] = []
    if numeric_aware and not drop_numbers:
        for m in _NUMBER.finditer(text):
            tok = _canonical_number(m.group("num"), m.group("unit"))
            if tok is not None:
                facts.append(tok)

    # Strip the numeric spans and their units, then normalise what is left.
    residue = _NUMBER.sub(" ", text)
    words = [t for t in _NON_WORD.sub(" ", residue.lower()).split() if t]
    words = [w for w in words if w not in STOPWORDS and len(w) > 1]
    words = res.resolve_tokens(words)

    if numeric_aware and not drop_numbers:
        return words + facts
    return words


def canonical_key(
    text: str,
    *,
    resolver: EntityResolver | None = None,
    numeric_aware: bool = True,
) -> str:
    """Sorted, de-duplicated canonical token string — the identity of a claim."""
    return " ".join(sorted(set(canonical_tokens(text, resolver=resolver, numeric_aware=numeric_aware))))


def canonical_fingerprint(
    text: str,
    *,
    resolver: EntityResolver | None = None,
    numeric_aware: bool = True,
) -> str:
    """SHA-256 prefix of :func:`canonical_key`.

    Same shape as :func:`provminer.models.fingerprint` (16 hex chars) so the two
    are interchangeable in a report, but order-, filler-, number- and
    entity-insensitive.
    """
    import hashlib

    key = canonical_key(text, resolver=resolver, numeric_aware=numeric_aware)
    return hashlib.sha256(key.encode()).hexdigest()[:16]

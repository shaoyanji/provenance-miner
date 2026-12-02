"""Article body extraction and claim extraction.

A feed item gives you a headline and a link. A headline is not a claim: it is
often a fragment ("Nordex lands big order") with no number, no date and no
subject. v0.1.0 turns a *page* into *claims* in two steps:

1. :func:`extract_body` — pull the readable article text out of an HTML page,
   dropping nav, scripts, footers and boilerplate. A dependency-free
   readability heuristic: score blocks by text density and link density, keep
   the best one.
2. :func:`extract_claims` — split the body into sentences and keep the ones
   that assert something checkable: a subject, a number or a dated event, and
   no hedging.

Both are deterministic and offline. An optional LLM extractor
(:class:`LLMClaimExtractor`) wraps a caller-supplied ``complete`` function, so
a real model can be dropped in without this library taking a dependency, and
the model's reasoning is stored in the provenance chain rather than thrown away.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .models import Source
from .pipeline import Candidate

# --------------------------------------------------------------------------
# body extraction
# --------------------------------------------------------------------------

_SCRIPT_STYLE = re.compile(
    r"<(script|style|noscript|svg|iframe|form|nav|header|footer|aside)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCK = re.compile(r"<(p|div|article|section|li|blockquote|h[1-6])\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_LINK = re.compile(r"<a\b[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_WS = re.compile(r"\s+")


def _text_of(html: str) -> str:
    return _WS.sub(" ", _TAG.sub(" ", html)).strip()


def extract_body(html: str, *, min_words: int = 8) -> str:
    """Return the readable article text of an HTML page.

    Scores each block by ``words * (1 - link_density)`` and keeps the highest.
    Falls back to the whole document's text when no block qualifies, so a
    plain-text or unusual page still yields something.
    """
    cleaned = _COMMENT.sub(" ", html)
    cleaned = _SCRIPT_STYLE.sub(" ", cleaned)

    best_score = 0.0
    best_text = ""
    for m in _BLOCK.finditer(cleaned):
        inner = m.group(2)
        text = _text_of(inner)
        words = len(text.split())
        if words < min_words:
            continue
        link_words = sum(len(_text_of(a).split()) for a in _LINK.findall(inner))
        link_density = link_words / words if words else 1.0
        score = words * (1.0 - min(1.0, link_density))
        if score > best_score:
            best_score, best_text = score, text

    if best_text:
        return best_text
    return _text_of(cleaned)


# --------------------------------------------------------------------------
# claim extraction
# --------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")

# Hedges that mark a sentence as commentary rather than a fact.
_HEDGES = (
    "i think",
    "i believe",
    "in my opinion",
    "we think",
    "we believe",
    "could be",
    "might be",
    "may be",
    "perhaps",
    "arguably",
    "it seems",
    "seems likely",
    "probably",
    "hopefully",
    "in our view",
)

# Question and exclamation openers are almost never claims.
_NON_CLAIM_START = ("why ", "how ", "what ", "when ", "who ", "should ")

_NUMBER = re.compile(r"\d")
_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_DATE_HINT = re.compile(
    r"\b(" + "|".join(_MONTHS) + r")\b|\b(19|20)\d{2}\b|\bq[1-4]\b",
    re.IGNORECASE,
)


@dataclass
class ClaimExtraction:
    """One extracted claim plus why it was kept or dropped."""

    claim: str
    kept: bool
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {"claim": self.claim, "kept": self.kept, "reason": self.reason}


def split_sentences(text: str) -> list[str]:
    """Split prose into sentences, tolerating abbreviations and decimals."""
    # Protect common abbreviations and decimal points before splitting.
    guarded = re.sub(r"\b(Mr|Mrs|Ms|Dr|Inc|Ltd|Co|vs|etc|e\.g|i\.e)\.", r"\1<DOT>", text)
    guarded = re.sub(r"(\d)\.(\d)", r"\1<DOT>\2", guarded)
    parts = _SENTENCE_SPLIT.split(guarded)
    return [p.replace("<DOT>", ".").strip() for p in parts if p.strip()]


def is_claim_sentence(sentence: str, *, min_words: int = 4) -> tuple[bool, str]:
    """Decide whether a sentence asserts something checkable.

    Returns ``(kept, reason)``. The reason is what goes in the rejection log,
    so a dropped sentence is as auditable as a kept one.
    """
    s = sentence.strip()
    if not s:
        return False, "empty"
    words = s.split()
    if len(words) < min_words:
        return False, f"too short ({len(words)} words)"
    if s.endswith("?"):
        return False, "question"
    lowered = s.lower()
    if lowered.startswith(_NON_CLAIM_START):
        return False, "question-like opener"
    for hedge in _HEDGES:
        if hedge in lowered:
            return False, f"hedge {hedge!r}"
    if not (_NUMBER.search(s) or _DATE_HINT.search(s)):
        return False, "no number or date to check"
    return True, ""


def extract_claims(
    body: str,
    *,
    min_words: int = 4,
    max_claims: int = 40,
) -> list[ClaimExtraction]:
    """Every sentence of ``body``, marked kept or dropped with a reason."""
    out: list[ClaimExtraction] = []
    for sentence in split_sentences(body):
        kept, reason = is_claim_sentence(sentence, min_words=min_words)
        out.append(ClaimExtraction(sentence, kept, reason))
        if sum(1 for c in out if c.kept) >= max_claims:
            break
    return out


# --------------------------------------------------------------------------
# page → candidates
# --------------------------------------------------------------------------


@dataclass
class PageClaimExtractor:
    """An HTTP extractor: HTML page → one candidate per claim sentence.

    Drop-in for ``HTTPFetcher(extractor=PageClaimExtractor(...))``. Each
    candidate carries the page URL as its source, the page title, and the
    sentence as its claim — so the provenance chain points at a real document
    rather than at a headline.
    """

    confidence: float = 0.6
    min_words: int = 4
    max_claims: int = 20
    tags: tuple[str, ...] = ()
    name: str = "page-claims"

    def __call__(self, url: str, body: bytes) -> list[Candidate]:
        html = body.decode("utf-8", "replace")
        title = _page_title(html) or url
        text = extract_body(html)
        out: list[Candidate] = []
        for c in extract_claims(text, min_words=self.min_words, max_claims=self.max_claims):
            if not c.kept:
                continue
            out.append(
                Candidate(
                    claim=c.claim,
                    source=Source(url=url, title=title),
                    excerpt=text[:280],
                    tags=list(self.tags),
                    confidence=self.confidence,
                )
            )
        return out


_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _page_title(html: str) -> str:
    m = _TITLE.search(html)
    return _text_of(m.group(1)) if m else ""


# --------------------------------------------------------------------------
# optional LLM extractor
# --------------------------------------------------------------------------

_PROMPT = """Extract every checkable factual claim from the text below.

A checkable claim names a subject and asserts something with a number, a date,
or a concrete event. Skip opinions, predictions, questions and background.

Return one claim per line, no numbering, no commentary.

TEXT:
{text}
"""


@dataclass
class LLMClaimExtractor:
    """Claim extraction via a caller-supplied ``complete`` function.

    ``LLMClaimExtractor(complete=lambda prompt: my_model(prompt))``.

    The model's raw output is kept on each candidate's ``extraction_note`` so
    the provenance chain records *how* a claim was found, not just that it was.
    A model that returns nothing is not an error: the caller gets an empty list
    and can fall back to :class:`PageClaimExtractor`.
    """

    complete: Callable[[str], str]
    confidence: float = 0.65
    max_claims: int = 40
    tags: tuple[str, ...] = ()
    name: str = "llm-claims"

    def __call__(self, url: str, body: bytes) -> list[Candidate]:
        html = body.decode("utf-8", "replace")
        title = _page_title(html) or url
        text = extract_body(html)
        raw = self.complete(_PROMPT.format(text=text[:8000]))

        out: list[Candidate] = []
        for line in raw.splitlines():
            claim = line.strip().lstrip("-*0123456789. ").strip()
            if not claim or len(claim.split()) < 4:
                continue
            out.append(
                Candidate(
                    claim=claim,
                    source=Source(url=url, title=title),
                    excerpt=text[:280],
                    tags=list(self.tags),
                    confidence=self.confidence,
                    extraction_note=f"llm:{self.name}",
                )
            )
            if len(out) >= self.max_claims:
                break
        return out

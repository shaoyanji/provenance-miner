"""provenance-miner: sourced-fact extraction with a full audit trail."""

from .calibration import Band, CalibrationReport, Outcome, calibrate, outcomes_from_report
from .extract import (
    ClaimExtraction,
    LLMClaimExtractor,
    PageClaimExtractor,
    extract_body,
    extract_claims,
    is_claim_sentence,
    split_sentences,
)
from .fetchers import (
    Cache,
    FeedURLFetcher,
    FetchError,
    HTTPFetcher,
    JSONFileFetcher,
    RobotsPolicy,
    RSSFetcher,
    StaticFetcher,
    URLDirectoryFetcher,
)
from .models import (
    Evidence,
    Gate,
    MiningReport,
    ProvenanceStep,
    Rejection,
    RejectionReason,
    Source,
    fingerprint,
    jaccard,
    normalise,
    tokens,
)
from .pipeline import Candidate, Pipeline, PipelineConfig, run_pipeline
from .similarity import (
    EmbeddingSimilarity,
    HybridSimilarity,
    JaccardSimilarity,
    Similarity,
    StaticSimilarity,
    best_match,
    cosine,
)
from .text import (
    EntityResolver,
    canonical_fingerprint,
    canonical_key,
    canonical_tokens,
    numbers_conflict,
    numeric_facts,
)
from .viewer import render_html, write_html

__version__ = "0.4.0"

__all__ = [
    # core
    "Candidate",
    "Evidence",
    "Gate",
    "MiningReport",
    "Pipeline",
    "PipelineConfig",
    "ProvenanceStep",
    "Rejection",
    "RejectionReason",
    "Source",
    "fingerprint",
    "jaccard",
    "normalise",
    "run_pipeline",
    "tokens",
    # text
    "EntityResolver",
    "canonical_fingerprint",
    "canonical_key",
    "canonical_tokens",
    "numeric_facts",
    "numbers_conflict",
    # similarity
    "EmbeddingSimilarity",
    "HybridSimilarity",
    "JaccardSimilarity",
    "Similarity",
    "StaticSimilarity",
    "best_match",
    "cosine",
    # fetchers
    "Cache",
    "FeedURLFetcher",
    "FetchError",
    "HTTPFetcher",
    "JSONFileFetcher",
    "RSSFetcher",
    "RobotsPolicy",
    "StaticFetcher",
    "URLDirectoryFetcher",
    # extraction
    "ClaimExtraction",
    "LLMClaimExtractor",
    "PageClaimExtractor",
    "extract_body",
    "extract_claims",
    "is_claim_sentence",
    "split_sentences",
    # calibration
    "Band",
    "CalibrationReport",
    "Outcome",
    "calibrate",
    "outcomes_from_report",
    # viewer
    "render_html",
    "write_html",
    "__version__",
]

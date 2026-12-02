"""provenance-miner: sourced-fact extraction with a full audit trail."""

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

__version__ = "0.0.1"

__all__ = [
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
    "__version__",
]

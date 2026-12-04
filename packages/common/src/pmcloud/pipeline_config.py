"""Turn the JSON ``config`` stored on a run into a ``provminer.PipelineConfig``.

The API validates with this at submit time and the worker rebuilds with it at
run time, so a run is reproducible from its stored config alone.
"""

from __future__ import annotations

from typing import Any

from provminer import Pipeline, PipelineConfig

# JSON-representable PipelineConfig fields a customer may set.
CONFIG_FIELDS = frozenset(
    {
        "max_age_days",
        "duplicate_threshold",
        "known_threshold",
        "min_confidence",
        "min_impact",
        "blocked_domains",
        "since",
        "until",
        "numeric_conflict_guard",
    }
)


def build_pipeline_config(raw: dict[str, Any] | None) -> PipelineConfig:
    """Build a ``PipelineConfig``; raises ``ValueError`` on an unknown or bad field."""
    raw = raw or {}
    unknown = sorted(set(raw) - CONFIG_FIELDS)
    if unknown:
        raise ValueError(f"unknown config field(s): {', '.join(unknown)}")
    kwargs = dict(raw)
    if "blocked_domains" in kwargs:
        kwargs["blocked_domains"] = tuple(str(d).lower() for d in kwargs["blocked_domains"])
    config = PipelineConfig(**kwargs)
    # Pipeline's constructor validates the since/until window; fail here, not mid-run.
    Pipeline("validate", config)
    return config

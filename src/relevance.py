"""Weighted academic relevance scoring and dimension metadata."""

from typing import Any

from .models import AnalysisDimension

DIMENSION_WEIGHTS = {
    "topic_match": 0.30,
    "method_fit": 0.20,
    "results_value": 0.20,
    "novelty": 0.15,
    "transferability": 0.15,
}

DIMENSION_LABELS = {
    "topic_match": "Research question and topic match",
    "method_fit": "Method and theoretical fit",
    "results_value": "Value of results",
    "novelty": "Novelty and contribution",
    "transferability": "Transferability to current research",
}


def calculate_academic_score(
    dimensions: dict[str, AnalysisDimension],
) -> float:
    """Return a weighted mean, renormalizing over dimensions with evidence."""
    weighted_score = 0.0
    available_weight = 0.0
    for name, weight in DIMENSION_WEIGHTS.items():
        dimension = dimensions.get(name)
        if dimension is None or dimension.score is None:
            continue
        weighted_score += dimension.score * weight
        available_weight += weight
    if available_weight == 0:
        raise ValueError("At least one relevance dimension must have evidence")
    return round(weighted_score / available_weight, 1)


def validate_dimensions(value: Any) -> dict[str, AnalysisDimension]:
    """Validate the complete dimension schema returned by the LLM."""
    if not isinstance(value, dict) or set(value) != set(DIMENSION_WEIGHTS):
        raise ValueError(
            "dimensions must contain exactly: " + ", ".join(DIMENSION_WEIGHTS)
        )
    dimensions = {
        name: AnalysisDimension.model_validate(item) for name, item in value.items()
    }
    if not any(dimension.score is not None for dimension in dimensions.values()):
        raise ValueError("At least one relevance dimension must have evidence")
    return dimensions

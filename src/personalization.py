"""Explainable, bounded ranking adjustments from explicit paper feedback."""

import re
from collections import defaultdict
from typing import Any

MAX_FEEDBACK_ADJUSTMENT = 1.5
FEATURE_WEIGHTS = {
    "direction": 0.45,
    "keyword": 0.35,
    "feed": 0.10,
    "source": 0.10,
}


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())


def _features(paper: dict[str, Any]) -> dict[str, set[str]]:
    keywords = paper.get("keywords") or paper.get("tags") or []
    return {
        "direction": {_normalize(paper["direction"])}
        if paper.get("direction")
        else set(),
        "keyword": {
            _normalize(str(value)) for value in keywords if str(value).strip()
        },
        "feed": {_normalize(paper["feed_name"])} if paper.get("feed_name") else set(),
        "source": {_normalize(paper["source"])} if paper.get("source") else set(),
    }


def score_from_feedback(
    paper: dict[str, Any],
    feedback_rows: list[dict[str, Any]],
    max_adjustment: float = MAX_FEEDBACK_ADJUSTMENT,
) -> tuple[float, list[str]]:
    """Return a bounded score adjustment and human-readable matching reasons."""
    totals: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(lambda: [0, 0])
    )
    for row in feedback_rows:
        vote = int(row["vote"])
        for feature_type, values in _features(row).items():
            for value in values:
                totals[feature_type][value][0] += vote
                totals[feature_type][value][1] += 1

    candidate_features = _features(paper)
    weighted_preferences: list[tuple[float, float, str]] = []
    for feature_type, values in candidate_features.items():
        weight = FEATURE_WEIGHTS[feature_type]
        for value in values:
            total = totals[feature_type].get(value)
            if not total:
                continue
            preference = total[0] / (total[1] + 2.0)
            label = feature_type.replace("_", " ")
            weighted_preferences.append(
                (preference, weight, f"{label}: {value}")
            )

    if not weighted_preferences:
        return 0.0, []

    weight_sum = sum(weight for _, weight, _ in weighted_preferences)
    preference = sum(value * weight for value, weight, _ in weighted_preferences) / weight_sum
    adjustment = max(-max_adjustment, min(max_adjustment, preference * max_adjustment))
    reasons = [
        ("liked" if value > 0 else "disliked") + f" papers sharing {label}"
        for value, _, label in weighted_preferences
        if value != 0
    ]
    return round(adjustment, 2), reasons

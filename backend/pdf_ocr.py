"""Domain gate helper for uploaded PDFs."""
from __future__ import annotations

from backend.domain_guard import _domain_scores


def dominant_domains(text: str, ratio: float = 0.6) -> set[str]:
    """Domains scoring at least `ratio` of the top score; empty if no signal."""
    scores, _ = _domain_scores(text)
    top = max(scores.values(), default=0)
    if top <= 0:
        return set()
    return {d for d, s in scores.items() if s > 0 and s >= ratio * top}


def domain_score_map(text: str) -> dict[str, int]:
    """Keyword score per domain for a document's text."""
    scores, _ = _domain_scores(text)
    return dict(scores)

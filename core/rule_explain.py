"""Which of the person's own rules matched a piece of text, for answering "why there?".

Uses the index ``classify_project`` matches with, so the answer names the rules
that were really in play.
"""

from __future__ import annotations

from typing import Any, Dict, List

from core.domain import (
    _IMPACT_GENERIC,
    _IMPACT_URL,
    _IMPACT_URL_BROAD,
    _get_compiled_index,
    _matches_term,
    _prepare_haystack_and_word_set,
)


def matching_rules(text: str, profiles: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """``[{project, rule, kind}]``; kind is ``web_address``, ``broad_web_address``, ``tool_word`` or ``word``."""
    if not text:
        return []
    fast_terms, slow_terms, impacts, _issues = _get_compiled_index(profiles)
    haystack, words = _prepare_haystack_and_word_set(text.lower())
    matched = set(fast_terms.keys() & words)
    matched.update(term for term, _ in slow_terms if _matches_term(term, haystack, word_set=words))
    kinds = {_IMPACT_URL: "web_address", _IMPACT_URL_BROAD: "broad_web_address", _IMPACT_GENERIC: "tool_word"}
    found = {
        (profiles[idx]["name"], term, kinds.get(impact, "word"))
        for term in matched
        for idx, impact in impacts[term]
    }
    return [{"project": project, "rule": rule, "kind": kind} for project, rule, kind in sorted(found)]

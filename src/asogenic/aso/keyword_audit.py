"""Deterministic keyword-field audit; findings are literal comparisons, not indexing claims."""
from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from typing import Any

from asogenic.aso.listing_tokenizer import normalise
from asogenic.errors import validation_error
from asogenic.models.metadata import FIELD_LIMITS, MetadataField

_MAX_RECORDS = 100
_MAX_INPUT_LENGTH = 10000
_MAX_BLOCKED_TERMS = 200


def _tokens(value: str) -> list[str]:
    # Break on punctuation/symbols and whitespace without using CJK substring heuristics.
    chars = [ch if unicodedata.category(ch)[0] in {"L", "M", "N"} else " " for ch in value]
    return [normalise(token) for token in "".join(chars).split() if normalise(token)]


def _contains(words: list[str], target: list[str]) -> bool:
    # Whole-token boundaries prevent a short blocked term from matching inside another word.
    return bool(target) and (" " + " ".join(target) + " ") in (" " + " ".join(words) + " ")


def audit_keywords(records: list[dict[str, str]], blocked_terms: list[str] | None = None) -> dict[str, Any]:
    if not records or len(records) > _MAX_RECORDS:
        raise validation_error("records must contain between 1 and 100 locales", field_name="records")
    if blocked_terms is None:
        blocked_terms = []
    if len(blocked_terms) > _MAX_BLOCKED_TERMS or any(
        not isinstance(term, str) or not term.strip() or len(term) > 255 or not _tokens(term)
        for term in blocked_terms
    ):
        raise validation_error("blocked_terms must contain at most 200 non-empty terms", field_name="blocked_terms")
    parsed_blocked = [(term, _tokens(term)) for term in blocked_terms]
    locales_seen: set[str] = set()
    terms_by_locale: dict[str, set[str]] = {}
    tokens_by_locale: dict[str, set[str]] = {}
    results = []
    for record in records:
        if not isinstance(record, dict) or set(record) - {"locale", "name", "subtitle", "keywords"}:
            raise validation_error("records must contain only locale, name, subtitle and keywords", field_name="records")
        if not isinstance(record.get("locale"), str) or not record["locale"].strip():
            raise validation_error("each record needs a locale", field_name="records")
        if any(not isinstance(record.get(key, ""), str) or len(record.get(key, "")) > _MAX_INPUT_LENGTH
               for key in ("locale", "name", "subtitle", "keywords")):
            raise validation_error("record fields must be bounded strings", field_name="records")
        locale = record["locale"].strip()
        if locale.casefold() in locales_seen:
            raise validation_error("locale IDs must be unique", field_name="records")
        locales_seen.add(locale.casefold())
        field = record.get("keywords", "")
        phrases = [phrase.strip() for phrase in field.split(",") if phrase.strip()]
        normalized_phrases = [" ".join(_tokens(phrase)) for phrase in phrases]
        counts = Counter(p for p in normalized_phrases if p)
        keyword_tokens = [token for phrase in phrases for token in _tokens(phrase)]
        word_counts = Counter(keyword_tokens)
        all_tokens = {key: _tokens(record.get(key, "")) for key in ("name", "subtitle", "keywords")}
        name_tokens = set(all_tokens["name"])
        subtitle_tokens = set(all_tokens["subtitle"])
        used = len(field.encode("utf-8"))
        limit = FIELD_LIMITS[MetadataField.KEYWORDS].limit
        blocked = []
        for term, target in parsed_blocked:
            matched_fields = [key for key in ("name", "subtitle", "keywords")
                              if _contains(all_tokens[key], target)]
            if matched_fields:
                blocked.append({"term": term, "fields": matched_fields})
        results.append({
            "locale": locale, "keywords": field, "bytes_used": used, "byte_limit": limit,
            "bytes_remaining": max(0, limit - used), "over_limit": used > limit,
            "duplicate_phrases": sorted(key for key, count in counts.items() if count > 1),
            "repeated_tokens": sorted(key for key, count in word_counts.items() if count > 1),
            "overlap_with_name": sorted(set(keyword_tokens) & name_tokens),
            "overlap_with_subtitle": sorted(set(keyword_tokens) & subtitle_tokens),
            "blocked_matches": blocked,
            "empty_entries": sum(1 for part in field.split(",") if not part.strip()) if field else 0,
        })
        terms_by_locale[locale] = set(normalized_phrases) - {""}
        tokens_by_locale[locale] = set(keyword_tokens)
    across: dict[str, list[str]] = defaultdict(list)
    for locale, terms in terms_by_locale.items():
        for term in terms:
            across[term].append(locale)
    repeated = [{"phrase": phrase, "locales": sorted(locales)} for phrase, locales in sorted(across.items())
                if len(locales) > 1]
    cross_tokens: dict[str, list[str]] = defaultdict(list)
    for locale, tokens in tokens_by_locale.items():
        for token in tokens:
            cross_tokens[token].append(locale)
    repeated_tokens = [{"token": token, "locales": sorted(locales)}
                       for token, locales in sorted(cross_tokens.items()) if len(locales) > 1]
    return {"locales": results, "repeated_across_locales": repeated,
            "repeated_tokens_across_locales": repeated_tokens,
            "note": "Literal case/width/diacritic-folded comparisons are advisory; cross-locale repeats "
                    "are not necessarily redundant, and this report does not establish Apple indexing."}

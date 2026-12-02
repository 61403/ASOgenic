"""Client-supplied and live App Store metadata keyword audits."""
from __future__ import annotations

from typing import Any

from asogenic import context
from asogenic.aso.keyword_audit import audit_keywords
from asogenic.errors import validation_error


def audit_live_keywords(*, app_id: str, platform: str, locale_ids: list[str] | None = None,
                        blocked_terms: list[str] | None = None) -> dict[str, Any]:
    if locale_ids is not None and (not locale_ids or len(locale_ids) != len(set(locale_ids))):
        raise validation_error("locale_ids must be non-empty and unique when supplied", field_name="locale_ids")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    actual = client.fetch_all_localizations(resolved.app_info_id, resolved.version_id)
    selected = sorted(actual) if locale_ids is None else locale_ids
    missing = [locale for locale in selected if locale not in actual]
    records = [{"locale": locale, "name": actual[locale].name, "subtitle": actual[locale].subtitle,
                "keywords": actual[locale].keywords} for locale in selected if locale in actual]
    result = audit_keywords(records, blocked_terms) if records else {"locales": [], "repeated_across_locales": [], "repeated_tokens_across_locales": [],
                                                                     "note": "No requested locales were found."}
    return {"app_id": app_id, "platform": platform, "version_id": resolved.version_id,
            "source": "app_store_connect", "missing_locales": missing, **result}

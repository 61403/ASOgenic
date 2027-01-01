"""Phase 4 tools: Smart Localization (ASO) and source listing optimization. Source:
docs/interfaces/mcp-tools.md #Smart Localization / #Source listing optimization,
docs/use-cases/{06-smart-localization-aso,07-source-optimization}.md.

The client proposes wordings; these tools research, score, and assemble byte-exactly. The model
never selects keywords.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from asogenic import context, pool_signing
from asogenic.aso import (
    evidence_research,
    keyword_field_editor,
    local_research_plan,
    metadata_assembler,
)
from asogenic.aso.keyword_field_editor import Inserted
from asogenic.aso.listing_tokenizer import normalise
from asogenic.aso.storefront_catalog import (
    GroundingExpectation,
    KeywordFieldStyle,
    grounding_for_locale,
)
from asogenic.errors import validation_error
from asogenic.models.locales import APP_STORE_LOCALES, LOCALE_ALIASES, is_valid_locale
from asogenic.models.metadata import MetadataLocalization
from asogenic.release import info as release_info
from asogenic.tools.field_spec import BARRED_CONTENT_RULES
from asogenic.tools.pool_serde import (
    coverage_report_to_dict,
    pool_from_dict,
    pool_to_dict,
    ranked_app_to_dict,
)

MAX_SEEDS = 25
_SUPPORTED_GENRE_IDS = range(6000, 6027)
_GENERIC_SEEDS = {"doctor", "reports", "tracker", "free", "app", "apps", "tool", "tools"}
_PLATFORM_SEEDS = {"app store", "ios", "iphone", "ipad", "apple", "aso", "appstore"}
_FEATURE_JARGON = {"metadata", "localization", "keywords", "screenshot", "api", "mcp"}
_NON_LATIN_GENERIC_SEEDS = {
    "ゲーム", "無料", "アプリ", "앱", "무료", "게임", "تطبيق", "مجاني", "لعبة", "صحة",
}
_HEALTH_PATTERNS = {"diagnos", "symptom", "medical", "clinical", "doctor", "therapy", "treatment", "medication", "medicine", "glp-1", "glp1", "weight loss", "lose weight", "health", "wellness", "kymlo", "vona"}


def _validate_seed_count(seeds: list[str]) -> None:
    if len(seeds) > MAX_SEEDS:
        raise validation_error(
            f"too many seeds ({len(seeds)}); each seed fans out to multiple throttled network "
            f"calls, so the limit is {MAX_SEEDS} — narrow the seed list and call again",
            field_name="seeds",
            limit=MAX_SEEDS,
        )


def _validate_target_genre_id(target_genre_id: int | None) -> None:
    if target_genre_id is not None and (
        isinstance(target_genre_id, bool) or target_genre_id not in _SUPPORTED_GENRE_IDS
    ):
        raise validation_error(
            f"unsupported target_genre_id '{target_genre_id}'; expected an App Store genre ID from 6000 through 6026",
            field_name="target_genre_id",
        )


def _validate_research_locale(locale: str, field_name: str) -> None:
    if not is_valid_locale(locale):
        supported = [item.id for item in APP_STORE_LOCALES]
        aliases = ", ".join(f"{alias} -> {canonical}" for alias, canonical in LOCALE_ALIASES.items())
        market_guidance = ""
        if locale in {"en-IE", "en-NZ"}:
            market = "Ireland" if locale == "en-IE" else "New Zealand"
            market_guidance = (
                f" '{locale}' is a market-style tag, not a supported App Store locale ID. "
                "This tool derives the storefront from the locale: en-GB targets the UK and "
                "en-AU targets Australia. Neither is an exact substitute for " + market + "; "
                f"researching the {market} storefront requires a separate market input, which "
                "this tool does not currently support."
            )
        raise validation_error(
            f"unknown locale '{locale}'; supported locale IDs: {', '.join(supported)}. "
            f"{market_guidance + ' ' if market_guidance else ''}Accepted aliases: {aliases}.",
            field_name=field_name,
            detail={"supported_locales": supported,
                    "accepted_aliases": dict(LOCALE_ALIASES),
                    **({"market_guidance": market_guidance.strip()} if market_guidance else {})},
        )


_SEEDING_GUIDANCE = (
    "seeds must be real end-user search phrases for THIS app's job-to-be-done: the "
    "2-4 word queries a user would actually type (\"menopause symptom tracker\", "
    "\"hrt reminder\", \"hot flashes diary\"). Do NOT seed with isolated generic words "
    "(\"doctor\", \"reports\", \"tracker\", \"free\"), the brand/app name, competitor "
    "names, or feature jargon no one searches — each seed fans out through Apple "
    "autocomplete, so an off-target seed pulls a whole branch of unrelated results "
    "into the pool. 4-12 well-chosen phrases beat 25 loose ones."
)


def _fingerprint(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _seed_validation(
    seeds: list[str], *, brand_name: str | None, excluded_brand_terms: list[str] | None,
    allow_generic_seeds: bool,
) -> tuple[list[str], list[dict[str, str]], list[str]]:
    brand_keys = {re.sub(r"[^\w]+", " ", value.casefold()).strip() for value in [brand_name or "", *(excluded_brand_terms or [])] if value.strip()}
    accepted: list[str] = []
    warnings: list[dict[str, str]] = []
    rejected: list[str] = []
    for raw in seeds:
        seed = raw.strip()
        key = re.sub(r"[^\w]+", " ", seed.casefold()).strip()
        if not key:
            continue
        if key in brand_keys:
            warnings.append({"seed": seed, "code": "brand_or_competitor", "reason": "brand/app or competitor names are not research seeds"})
            rejected.append(seed)
        elif key in _GENERIC_SEEDS or key in _PLATFORM_SEEDS or key in _FEATURE_JARGON or seed.casefold() in _NON_LATIN_GENERIC_SEEDS:
            if allow_generic_seeds:
                warnings.append({"seed": seed, "code": "low_confidence_generic", "reason": "explicit override accepted a generic/platform/feature term"})
                accepted.append(seed)
            else:
                warnings.append({"seed": seed, "code": "generic_seed_rejected", "reason": "isolated generic, platform, or feature-jargon seeds require allow_generic_seeds=true"})
                rejected.append(seed)
        else:
            accepted.append(seed)
    return accepted, warnings, rejected


def _require_seeds(seeds: list[str]) -> None:
    if not [s for s in seeds if s.strip()]:
        raise validation_error(
            "seeds is required and must be non-empty. " + _SEEDING_GUIDANCE,
            field_name="seeds",
        )


def _known_brand_names(brand_name: str | None, excluded_brand_terms: list[str] | None) -> list[str]:
    names = list(excluded_brand_terms or [])
    if brand_name:
        names.append(brand_name)
    return names


async def research_keywords(
    *,
    bundle_id: str,
    locale: str,
    seeds: list[str],
    target_genre_id: int | None = None,
    brand_name: str | None = None,
    excluded_brand_terms: list[str] | None = None,
    allow_generic_seeds: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    _validate_research_locale(locale, "locale")
    _validate_target_genre_id(target_genre_id)
    _validate_seed_count(seeds)
    _require_seeds(seeds)
    accepted_seeds, warnings, rejected_inputs = _seed_validation(
        seeds, brand_name=brand_name, excluded_brand_terms=excluded_brand_terms,
        allow_generic_seeds=allow_generic_seeds,
    )
    if not accepted_seeds:
        raise validation_error("all seeds were rejected. " + _SEEDING_GUIDANCE, field_name="seeds")
    service = context.get_research_service()
    effective_target_genre_id = target_genre_id
    if effective_target_genre_id is None:
        effective_target_genre_id = await service.resolve_genre_id(bundle_id=bundle_id)
    request_fingerprint = _fingerprint({
        "bundle_id": bundle_id, "locale": locale, "seeds": sorted({s.casefold() for s in accepted_seeds}),
        "target_genre_id": effective_target_genre_id, "brand_name": brand_name,
        "excluded_brand_terms": sorted({s.casefold() for s in (excluded_brand_terms or [])}),
        "allow_generic_seeds": allow_generic_seeds,
    })
    seed_fingerprint = _fingerprint(sorted({s.casefold() for s in accepted_seeds}))
    if force_refresh:
        context.POOL_CACHE.delete(bundle_id=bundle_id, locale_id=locale)
    cached = None if force_refresh else context.POOL_CACHE.load(bundle_id=bundle_id, locale_id=locale, request_fingerprint=request_fingerprint)
    if cached is not None:
        cached = deepcopy(cached)
        _without_excluded_brands(cached, excluded_brand_terms)
        result = _research_observability(pool_to_dict(cached), request_fingerprint, seed_fingerprint, True, warnings, rejected_inputs, effective_target_genre_id, accepted_seeds)
        return pool_signing.sign_for_reuse(result)

    pool = await service.research(
        locale_id=locale,
        seeds=accepted_seeds,
        bundle_id=bundle_id,
        target_genre_id=effective_target_genre_id,
        known_brand_names=_known_brand_names(brand_name, excluded_brand_terms),
    )
    if pool.has_evidence:
        context.POOL_CACHE.save(deepcopy(pool), bundle_id=bundle_id, request_fingerprint=request_fingerprint)
    _without_excluded_brands(pool, excluded_brand_terms)
    result = _research_observability(pool_to_dict(pool), request_fingerprint, seed_fingerprint, False, warnings, rejected_inputs, effective_target_genre_id, accepted_seeds)
    diagnostics = service.last_diagnostics
    failure_counts = diagnostics.failure_counts if diagnostics is not None else {}
    throttle_signals = sum(failure_counts.get(key, 0) for key in ("rate_limited", "http_429", "http_403"))
    tenant_id = context.resolve_tenant_id()
    if throttle_signals >= 2 and tenant_id != context.LOCAL_TENANT_ID:
        # The signed plan is intentionally bounded to eight accepted seeds. Keep the original
        # pool intact and let the client recover the highest-priority portion locally.
        plan_seeds = accepted_seeds[: local_research_plan.MAX_HINT_SEED_REQUESTS]
        plan_fingerprint = _fingerprint({"request_fingerprint": request_fingerprint, "seeds": plan_seeds})
        plan = local_research_plan.issue_research_plan(
            tenant_id=tenant_id, bundle_id=bundle_id, locale=locale,
            accepted_seeds=plan_seeds, target_genre_id=effective_target_genre_id,
            brand_name=brand_name, excluded_brand_terms=list(excluded_brand_terms or []),
            allow_generic_seeds=allow_generic_seeds, request_fingerprint=plan_fingerprint,
        )
        result["local_research_fallback"] = {
            "recommended": True,
            "reason": "Repeated public Apple throttling signals limited hosted research.",
            "setup_required": False,
            "instructions": (
                "No new MCP, local installation, or credentials are needed. If you have existing "
                "local terminal, browser, or web-request capabilities, use them to execute the "
                "signed plan's bounded public Apple requests and submit the response-derived "
                "evidence to asogenic_complete_local_research. Otherwise continue with this partial result."
            ),
            "plan": plan,
        }
    return pool_signing.sign_for_reuse(result)


async def complete_local_research(*, plan: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    """Score bounded client-collected public Apple evidence and return a signed KeywordPool."""
    verified = local_research_plan.verify_research_plan(
        plan, tenant_id=context.resolve_tenant_id(),
    )
    request = verified["request"]
    pool = await evidence_research.research_from_evidence(
        locale_id=request["locale"], seeds=request["accepted_seeds"],
        target_genre_id=request["target_genre_id"], bundle_id=request["bundle_id"],
        known_brand_names=_known_brand_names(request["brand_name"], request["excluded_brand_terms"]),
        evidence=evidence, date_provider=lambda: datetime.now(UTC),
    )
    pool.research_details["evidence_origin"] = "client_collected"
    if pool.has_evidence:
        context.POOL_CACHE.save(
            deepcopy(pool), bundle_id=request["bundle_id"],
            request_fingerprint=request["request_fingerprint"],
        )
    _without_excluded_brands(pool, request["excluded_brand_terms"])
    seed_fingerprint = _fingerprint(sorted({s.casefold() for s in request["accepted_seeds"]}))
    result = _research_observability(
        pool_to_dict(pool), request["request_fingerprint"], seed_fingerprint,
        False, [], [], request["target_genre_id"], request["accepted_seeds"],
    )
    result["source"] = "client_collected_evidence"
    result["plan_id"] = verified["plan_id"]
    return pool_signing.sign_for_reuse(result)


def _research_observability(result: dict[str, Any], request_fingerprint: str, seed_fingerprint: str,
                            cache_hit: bool, warnings: list[dict[str, str]], rejected_inputs: list[str],
                            target_genre_id: int | None, accepted_seeds: list[str] | None = None) -> dict[str, Any]:
    pool = result.get("pool", result)
    terms = pool.get("terms", [])
    if grounding_for_locale(pool.get("locale_id", "")) is GroundingExpectation.NONE:
        warnings = [*warnings, {
            "code": "locale_research_unsupported",
            "reason": "Research is not currently supported for this locale; the fallback keyword style does not indicate script or tokenizer support. Use another supported research workflow and review localized terms manually.",
        }]
    evidence = [t for t in terms if t.get("sources") and any(s in {"autocomplete", "competitor", "sourceLocale"} for s in t["sources"])]
    possible_titles = []
    for term in terms:
        sources = term.get("sources", [])
        term["discovery_roles"] = [role for source, role in (("seed", "seed_input"), ("autocomplete", "autocomplete_candidate"),
                                                            ("competitor", "competitor_title")) if source in sources]
        term["new_relative_to_prior_research"] = None
        value = term.get("term", "")
        if (isinstance(value, str) and "autocomplete" in term.get("sources", [])
                and re.search(r"\S\s*(?::|\s[-–—]\s)\s*\S", value)):
            term["possible_app_title"] = True
            possible_titles.append(value)
    if possible_titles:
        warnings = [*warnings, {"code": "possible_app_titles",
                                "reason": "Some autocomplete phrases resemble app titles; check brand identity and exclusions before publishing."}]
    seed_evidence = [
        t for t in terms if "seed" in t.get("sources", [])
        and any(source in {"autocomplete", "competitor", "sourceLocale"} for source in t.get("sources", []))
        and (t.get("popularity") or 0) > 0 and (t.get("relevance") or 0) > 0
    ]
    seed_keys = {key for seed in (accepted_seeds or []) if (key := re.sub(r"[^\w]+", " ", seed.casefold()).strip())}
    evidence_keys = {
        key for term in seed_evidence
        if (key := re.sub(r"[^\w]+", " ", str(term.get("term", "")).casefold()).strip())
    }
    covered_seed_keys = {
        seed
        for seed in seed_keys
        if any(
            seed == key or seed in key or key in seed
            for key in evidence_keys
        )
    }
    category_evidence_status = "matched" if pool.get("category_name") else "no_matching_evidence"
    if target_genre_id is None:
        if category_evidence_status == "matched":
            category_evidence_status = "resolved_from_market"
        warnings = [*warnings, {
            "code": "target_genre_unresolved",
            "reason": "no target genre was supplied or resolved; any category evidence is market-derived and should not be treated as authoritative",
        }]
    if target_genre_id is not None and category_evidence_status == "no_matching_evidence":
        warnings = [*warnings, {
            "code": "target_genre_no_matching_evidence",
            "reason": "the requested App Store genre was applied, but the researched results contained no matching category evidence",
        }]
    if not terms:
        warnings = [*warnings, {
            "code": "no_usable_localized_terms",
            "reason": "market/category context was found, but no usable localized keyword terms were produced for the requested seeds",
        }]
    locale = str(pool.get("locale_id") or "")
    non_english_competitor_evidence = bool(
        terms and not (locale == "en" or locale.startswith("en-")) and
        any("competitor" in term.get("sources", []) for term in terms)
    )
    if non_english_competitor_evidence:
        warnings = [*warnings, {"code": "competitor_language_unverified",
                                "reason": "Competitor terms may be in another language; locale and app category do not verify term language. Review localized relevance before publishing."}]
    if terms and pool.get("grounding") == "none":
        warnings = [*warnings, {
            "code": "no_grounding",
            "reason": "returned terms did not meet the evidence bar for grounded localized research",
        }]
    elif terms and pool.get("grounding") == "weak":
        warnings = [*warnings, {
            "code": "weak_grounding",
            "reason": "the locale produced terms, but the available market evidence is below the full grounding bar; treat suggestions as exploratory",
        }]
    if terms and not evidence:
        warnings = [*warnings, {
            "code": "zero_seed_coverage",
            "reason": "the locale produced no autocomplete or market-evidence terms; verify that seeds use the storefront's script and language",
        }]
    if seed_keys and not covered_seed_keys:
        warnings = [*warnings, {
            "code": "zero_seed_coverage",
            "reason": "none of the accepted seeds survived as localized evidence; the returned terms are not seed-grounded",
        }]
    elif seed_keys and len(covered_seed_keys) < len(seed_keys):
        warnings = [*warnings, {
            "code": "partial_seed_coverage",
            "reason": f"only {len(covered_seed_keys)} of {len(seed_keys)} accepted seeds produced localized evidence",
        }]
    provenance = pool.get("research_provenance")
    if isinstance(provenance, dict):
        provenance.update({
            "locale": pool.get("locale_id"), "seed_inputs": list(accepted_seeds or []),
            "cache_hit": cache_hit,
            "candidate_sources": "Each term lists seed, autocomplete, competitor, or other observed sources.",
            "novelty": "Unknown: no prior research history or recommendation input was compared.",
            "coverage_gap": "Language is unverified; inspect warnings and seed coverage before using this market.",
            "market_coverage": [{"locale": pool.get("locale_id"), "market": provenance.get("market"),
                                 "grounding": pool.get("grounding"),
                                 "seed_coverage": len(covered_seed_keys) / len(seed_keys) if seed_keys else 0.0}],
        })
    report = result.get("report")
    if isinstance(report, dict) and not result.get("keywords"):
        warnings = [*warnings, {
            "code": "empty_keyword_field",
            "reason": "publish-field assembly produced no keywords; inspect report.dropped and the research warnings before treating the result as publishable",
        }]
        if terms:
            warnings.append({
                "code": "all_candidates_rejected",
                "reason": "researched terms were available but all candidates were rejected during publish-field assembly; inspect report.dropped for the applicable style, duplicate, or relevance reasons",
            })
    if isinstance(report, dict) and result.get("keywords"):
        selected = report.get("covered") or []
        if selected and not any("seed" in term.get("sources", []) for term in selected):
            warnings = [*warnings, {
                "code": "no_seed_terms_selected",
                "reason": "No selected keyword is seed-derived; review competitor or autocomplete fallback against the app intent before publishing.",
            }]
        if selected and all("competitor" in term.get("sources", []) and
                            not any(source in {"seed", "autocomplete"} for source in term.get("sources", []))
                            for term in selected):
            warnings = [*warnings, {
                "code": "competitor_only_output",
                "reason": "Every selected keyword is competitor-derived; review the field against the app intent before publishing.",
            }]
    grounding = pool.get("grounding")
    category_confidence = (
        1.0 if target_genre_id is not None and pool.get("category_name") and grounding == "full"
        else 0.5 if pool.get("category_name") else 0.0
    )
    selected_brands = [t["term"] for t in terms if t.get("is_brand_term")]
    ranked_brand_keys = {normalise(app.get("brand") or "") for app in pool.get("top_apps", [])}
    result.update({
        **release_info(),
        "request_fingerprint": request_fingerprint, "seed_fingerprint": seed_fingerprint,
        "cache_hit": cache_hit, "cache_key_version": "research-request-v2",
        "applied_target_genre_id": target_genre_id,
        "category_evidence_status": category_evidence_status,
        "category_confidence": category_confidence,
        "category_confidence_explanation": "Category evidence only; it does not verify language or keyword intent.",
        "research_confidence": "unverified" if non_english_competitor_evidence else "not_assessed",
        # A requested locale ID is not evidence that returned terms are in that language.
        # Without independent language verification, a nonempty pool's coverage is unknown.
        "locale_coverage": 0.0 if not terms else None,
        "locale_coverage_explanation": (
            "No keyword terms were returned for the requested locale." if not terms else
            "Language coverage is unverified; the storefront or locale ID alone does not prove term language."
        ),
        "seed_coverage": len(covered_seed_keys) / len(seed_keys) if seed_keys else 0.0,
        "warnings": warnings, "rejected_inputs": rejected_inputs,
        "selected_brand_terms": selected_brands,
        "brand_candidate_coverage": [
            {"term": term, "status": "ranked_app_available" if normalise(term) in ranked_brand_keys
             else "not_in_top_apps"}
            for term in selected_brands
        ],
        "grounding_explanation": ["market evidence present"] if evidence and pool.get("grounding") != "none" else [],
    })
    return result


def _without_excluded_brands(pool: Any, excluded_brand_terms: list[str] | None) -> list[str]:
    excluded = {re.sub(r"[^\w]+", " ", value.casefold()).strip() for value in (excluded_brand_terms or [])}
    excluded_parts = {
        part
        for value in excluded
        for part in value.split()
        if part
    }
    removed: list[str] = []
    kept = []
    for term in pool.terms:
        key = re.sub(r"[^\w]+", " ", term.term.casefold()).strip()
        if key in excluded or bool(set(key.split()) & excluded_parts):
            removed.append(term.term)
        else:
            kept.append(term)
    pool.terms[:] = kept
    return removed


async def resolve_genre(*, bundle_id: str) -> dict[str, Any]:
    service = context.get_research_service()
    genre_id, status = await service.resolve_genre_info(bundle_id=bundle_id)
    if genre_id is None:
        explanation = {
            "listing_not_found": "No public listing was found in the US storefront; the app may be unpublished or unavailable there.",
            "genre_not_provided": "The public listing did not provide a primary genre ID.",
            "lookup_failed": "The public listing lookup failed; retry before concluding the app is unpublished.",
        }[status]
        return {
            "genre_id": None,
            "status": status,
            "warning": explanation + " Supply a known genre ID for research if available.",
        }
    return {"genre_id": genre_id}


def assemble_locale(
    *,
    pool: dict[str, Any] | None = None,
    pool_ref: str | None = None,
    name_candidates: list[str],
    subtitle_candidates: list[str],
    current_name: str,
    current_subtitle: str,
    current_keywords: str = "",
    category_name: str | None = None,
    brand_name: str | None = None,
    excluded_brand_terms: list[str] | None = None,
    required_markets: list[str] | None = None,
) -> dict[str, Any]:
    verified_pool = pool_signing.verify(pool_signing.resolve_pool(pool=pool, pool_ref=pool_ref))
    if required_markets:
        market = (verified_pool.get("research_provenance") or {}).get("market")
        missing = sorted({item.upper() for item in required_markets} - ({str(market).upper()} if market else set()))
        if missing or verified_pool.get("grounding") == "none":
            raise validation_error("required markets lack grounded research in this signed pool: " + ", ".join(missing or required_markets), field_name="required_markets")
    pool_obj = pool_from_dict(verified_pool)
    identity = metadata_assembler.assemble_identity(
        pool=pool_obj,
        name_candidates=name_candidates,
        subtitle_candidates=subtitle_candidates,
        current_name=current_name,
        current_subtitle=current_subtitle,
    )
    keywords, report = metadata_assembler.assemble_keywords(
        pool=pool_obj,
        name=identity.name,
        subtitle=identity.subtitle,
        category_name=category_name,
        brand_name=brand_name,
        excluded_brand_terms=frozenset(excluded_brand_terms or []),
    )
    result = {
        "name": identity.name,
        "subtitle": identity.subtitle,
        "keywords": keywords,
        "report": coverage_report_to_dict(report),
    }
    warnings = list(verified_pool.get("warnings", []))
    if not keywords:
        warnings.append({
            "code": "empty_keyword_field",
            "reason": "No keyword field was assembled; inspect the coverage report and research warnings for terms already covered or rejected candidates.",
        })
    if not keywords and pool_obj.grounding.value == "none":
        warnings.append({
            "code": "no_grounding",
            "reason": "the supplied research pool has no grounded localized terms, so no publishable keyword field was assembled",
        })
    if warnings:
        result["warnings"] = warnings
    return result


def list_brand_candidates(*, pool: dict[str, Any] | None = None, pool_ref: str | None = None,
                          include_status: bool = False) -> list[dict[str, Any]] | dict[str, Any]:
    """The pool's top-ranked apps whose brand became a keyword term — the practical
    "brand-candidate" list once research has already run (KeywordPool only persists the
    top-20 ranked apps, not TopAppRanking's full 60-deep brand-candidate list)."""
    pool_obj = pool_from_dict(pool_signing.verify(pool_signing.resolve_pool(pool=pool, pool_ref=pool_ref)))
    terms: dict[str, str] = {}
    for term in pool_obj.terms:
        key = normalise(term.term)
        if term.is_brand_term and key:
            terms.setdefault(key, term.term)
    candidates = [ranked_app_to_dict(app) for app in pool_obj.top_apps
                  if app.brand and normalise(app.brand) in terms]
    if not include_status:
        return candidates
    returned_keys = {normalise(app["brand"]) for app in candidates}
    coverage = [{"term": term, "status": "ranked_app_available" if key in returned_keys else "not_in_top_apps"}
                for key, term in terms.items()]
    return {"candidates": candidates, "selected_terms": coverage, "total_selected": len(terms),
            "returned_count": len(candidates), "unmatched_count": sum(key not in returned_keys for key in terms),
            "complete": all(key in returned_keys for key in terms),
            "note": "Only retained top apps are returned; a missing match does not establish that the term is not a brand."}


def edit_keyword_field(
    *,
    field: str,
    term: str,
    action: str,
    style: str,
    covered_elsewhere: list[str] | None = None,
    is_brand_term: bool = False,
    is_autocomplete_confirmed: bool = False,
) -> dict[str, Any]:
    try:
        style_enum = KeywordFieldStyle(style)
    except ValueError as exc:
        valid = ", ".join(s.value for s in KeywordFieldStyle)
        raise validation_error(f"unknown style '{style}' (expected one of: {valid})", field_name="style") from exc
    if action == "insert":
        outcome = keyword_field_editor.insert(
            term,
            field=field,
            style=style_enum,
            covered_elsewhere=frozenset(covered_elsewhere or []),
            is_brand_term=is_brand_term,
            is_autocomplete_confirmed=is_autocomplete_confirmed,
        )
        if isinstance(outcome, Inserted):
            return {"field": outcome.field}
        return {"rejection_reason": outcome.reason.value}
    if action == "remove":
        return {"field": keyword_field_editor.remove(term, field=field)}
    raise validation_error(
        f"unknown action '{action}' (expected 'insert' or 'remove')", field_name="action"
    )


async def optimize_source_search(
    *,
    bundle_id: str,
    source_locale: str,
    current: dict[str, Any],
    seeds: list[str],
    target_genre_id: int | None = None,
    brand_name: str | None = None,
    excluded_brand_terms: list[str] | None = None,
    force_refresh: bool = False,
    allow_generic_seeds: bool = False,
) -> dict[str, Any]:
    """Deterministic assembly for the source listing itself, per
    docs/use-cases/07-source-optimization.md.

    `target_genre_id` is the client's authoritative App Store genre when known. If omitted,
    the genre is resolved from the app listing. `seeds` is REQUIRED. Provide real end-user search phrases for this app's
    job-to-be-done: the 2-4 word queries a user would actually type
    ("menopause symptom tracker", "hrt reminder", "hot flashes diary"). Do NOT seed
    with isolated generic words ("doctor", "reports", "tracker", "free"), the brand/app
    name, competitor names, or feature jargon no one searches - each seed fans out
    through Apple autocomplete, so an off-target seed pulls a whole branch of unrelated
    results into the pool. 4-12 well-chosen phrases beat 25 loose ones. Read `current`
    (name/subtitle/description) and the app's actual purpose to choose them; the current
    listing wording is a starting point, not a seed list."""
    _validate_research_locale(source_locale, "source_locale")
    _known_fields = {
        "name", "subtitle", "keywords", "promotional_text", "description", "whats_new",
        "marketing_url", "support_url", "privacy_policy_url", "privacy_choices_url", "privacy_policy_text",
    }
    current_content = MetadataLocalization(**{k: v for k, v in current.items() if k in _known_fields})

    _require_seeds(seeds)
    _validate_seed_count(seeds)
    accepted_seeds, warnings, rejected_inputs = _seed_validation(
        seeds, brand_name=brand_name, excluded_brand_terms=excluded_brand_terms,
        allow_generic_seeds=allow_generic_seeds,
    )
    if not accepted_seeds:
        raise validation_error("all seeds were rejected. " + _SEEDING_GUIDANCE, field_name="seeds")
    service = context.get_research_service()
    effective_target_genre_id = target_genre_id if target_genre_id is not None else await service.resolve_genre_id(bundle_id=bundle_id)
    request_fingerprint = _fingerprint({"bundle_id": bundle_id, "locale": source_locale, "seeds": sorted({s.casefold() for s in accepted_seeds}), "target_genre_id": effective_target_genre_id, "brand_name": brand_name, "excluded_brand_terms": sorted({s.casefold() for s in (excluded_brand_terms or [])}), "allow_generic_seeds": allow_generic_seeds})
    seed_fingerprint = _fingerprint(sorted({s.casefold() for s in accepted_seeds}))

    if force_refresh:
        context.POOL_CACHE.delete(bundle_id=bundle_id, locale_id=source_locale)

    cached = None if force_refresh else context.POOL_CACHE.load(bundle_id=bundle_id, locale_id=source_locale, request_fingerprint=request_fingerprint)
    if cached is not None:
        pool_obj = deepcopy(cached)
    else:
        pool_obj = await service.research(
            locale_id=source_locale,
            seeds=accepted_seeds,
            bundle_id=bundle_id,
            target_genre_id=effective_target_genre_id,
            known_brand_names=_known_brand_names(brand_name, excluded_brand_terms),
        )
        if pool_obj.has_evidence:
            context.POOL_CACHE.save(deepcopy(pool_obj), bundle_id=bundle_id, request_fingerprint=request_fingerprint)
    excluded = _without_excluded_brands(pool_obj, excluded_brand_terms)

    identity = metadata_assembler.assemble_identity(
        pool=pool_obj,
        name_candidates=[current_content.name],
        subtitle_candidates=[current_content.subtitle],
        current_name=current_content.name,
        current_subtitle=current_content.subtitle,
    )
    # optimize_source_search proposes keywords; it is not a title rewrite operation. Preserve
    # existing non-empty listing fields even when an invalid/overlong value cannot participate in
    # identity scoring, instead of silently returning a destructive blank field.
    if current_content.name or current_content.subtitle:
        identity = metadata_assembler.IdentityResult(
            name=current_content.name or identity.name,
            subtitle=current_content.subtitle or identity.subtitle,
            covered=identity.covered,
            alternatives=identity.alternatives,
        )
    keywords, report = metadata_assembler.assemble_keywords(
        pool=pool_obj,
        name=identity.name,
        subtitle=identity.subtitle,
        brand_name=brand_name,
        excluded_brand_terms=frozenset(excluded_brand_terms or []),
    )
    result: dict[str, Any] = {
        "name": identity.name,
        "subtitle": identity.subtitle,
        "keywords": keywords,
        "report": coverage_report_to_dict(report),
        "pool": pool_to_dict(pool_obj),
    }
    result["report"]["dropped"].extend({"term": term, "reason": "brandTermExcluded"} for term in excluded)
    result = _research_observability(result, request_fingerprint, seed_fingerprint, cached is not None, warnings, rejected_inputs, effective_target_genre_id, accepted_seeds)
    result["pool"].update({
        "request_fingerprint": request_fingerprint,
        "seed_fingerprint": seed_fingerprint,
        "cache_key_version": "research-request-v2",
    })
    result["pool"] = pool_signing.sign_for_reuse(result["pool"])
    result["pool_ref"] = result["pool"]["pool_ref"]
    return result


def get_conversion_guidance(*, locale: str, content: dict[str, Any]) -> dict[str, Any]:
    """Barred-content rules plus the current text, so the client can rewrite the description/
    promo text itself (that rewrite is AI and stays in the client)."""
    text = " ".join(str(content.get(key, "")) for key in ("name", "subtitle", "description", "promotional_text")).casefold()
    health_domain = any(marker in text for marker in _HEALTH_PATTERNS)
    domain_rules = [
        "flag and review diagnostic claims such as diagnosing causes, identifying conditions, or providing clinical answers",
        "do not guarantee symptom relief, treatment outcomes, or weight-loss results",
        "do not imply medication changes or that the app replaces a clinician or medical advice",
        "preserve existing medical disclaimers and require human review when rewriting health claims",
    ] if health_domain else []
    claim_warnings = []
    claim_markers = {
        "diagnos": "diagnostic claim", "guarantee": "guarantee claim", "symptom relief": "symptom-relief claim",
        "clinical": "clinical claim", "replaces medical advice": "replacement-of-care claim",
        "replace medical advice": "replacement-of-care claim", "glp-1": "medication claim", "weight loss": "weight-loss claim",
    }
    for marker, label in claim_markers.items():
        start = text.find(marker)
        if start >= 0:
            claim_warnings.append({"claim": label, "source_span": [start, start + len(marker)], "reason": "requires domain review"})
    return {
        **release_info(),
        "locale": locale,
        "barred_rules": BARRED_CONTENT_RULES,
        "domain": "health_medical" if health_domain else "general",
        "domain_rules": domain_rules,
        "claim_warnings": claim_warnings,
        "requires_disclaimer_review": health_domain,
        "current_description": content.get("description", ""),
        "current_promo": content.get("promotional_text", ""),
    }

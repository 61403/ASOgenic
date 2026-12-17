"""Public-safe MCP catalog groups shared by local and hosted servers.

This module contains only core tool registration. Runtime selection, authentication,
tenant management, and HTTP hosting stay in their respective adapters.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from asogenic.aso.keyword_audit import audit_keywords
from asogenic.logging_config import log_tool_call
from asogenic.tools import aso as aso_tools
from asogenic.tools import keyword_audit as audit_tools
from asogenic.tools import keyword_evidence as evidence_tools

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False}


def register_aso_catalog(server: FastMCP) -> None:
    """Register the shared keyword research and deterministic ASO tools."""

    @server.tool(name="asogenic_prepare_app_store_metadata", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_prepare_app_store_metadata")
    async def asogenic_prepare_app_store_metadata(
        app_id: str, platform: str, locale: str, seeds: list[str], target_genre_id: int | None = None,
        brand_name: str | None = None, excluded_brand_terms: list[str] | None = None,
    ) -> dict[str, Any]:
        """Prepare App Store metadata, listing, ASO keywords, subtitle and promotional text for release.

        Reads the App Store Connect source, researches keywords, drafts a search field, validates
        character limits and checks release readiness. It never publishes or submits. Review the
        result and approve any later write separately. Research may update the local cache; existing
        session drafts and approvals are preserved. This does not create a publishing session. To
        start one, call asogenic_fetch_source first; fetching replaces any existing locale draft.
        Supply the source locale and descriptive seeds.
        """
        from asogenic.errors import validation_error
        from asogenic.tools import auth_discovery, publish, readiness

        source = auth_discovery.fetch_source(app_id=app_id, platform=platform, locale=locale, _store_session=False)
        source["session_stored"] = False
        source["next_action"] = ("This read did not create or update a publishing session. Before approval, "
                                 "call asogenic_fetch_source for this locale; fetching replaces any existing "
                                 "draft and approval, so preserve or review them first.")
        content = source.get("content")
        if not isinstance(content, dict):
            raise validation_error("the requested source locale has no existing metadata", field_name="locale")
        draft = await aso_tools.optimize_source_search(
            bundle_id=app_id, source_locale=locale, current=content, seeds=seeds,
            target_genre_id=target_genre_id, brand_name=brand_name, excluded_brand_terms=excluded_brand_terms,
        )
        proposed = {**content, "name": draft["name"], "subtitle": draft["subtitle"], "keywords": draft["keywords"]}
        validation = publish.validate_record(record=proposed)
        release = readiness.get_release_readiness(app_id=app_id, platform=platform)
        return {"source": source, "draft": proposed, "research": draft,
                "validation": validation, "readiness": release, "published": False}

    @server.tool(name="asogenic_audit_keywords", annotations=_READ_ONLY)
    @log_tool_call("asogenic_audit_keywords")
    def asogenic_audit_keywords(
        records: list[dict[str, str]], blocked_terms: list[str] | None = None
    ) -> dict[str, Any]:
        """Audit supplied locale metadata for byte usage, literal duplicates, name/subtitle
        overlap, blocked terms and cross-locale repetition. Comparisons are advisory and do not
        assert indexing or imply cross-locale repetition is harmful. Does not contact Apple."""
        return audit_keywords(records, blocked_terms)

    @server.tool(name="asogenic_audit_live_keywords", annotations=_READ_ONLY)
    @log_tool_call("asogenic_audit_live_keywords")
    def asogenic_audit_live_keywords(
        app_id: str, platform: str, locale_ids: list[str] | None = None,
        blocked_terms: list[str] | None = None,
    ) -> dict[str, Any]:
        """Read current App Store Connect metadata and run the same advisory keyword audit.
        Omit locale_ids for all populated locales; missing requested locales are reported."""
        return audit_tools.audit_live_keywords(
            app_id=app_id, platform=platform, locale_ids=locale_ids, blocked_terms=blocked_terms
        )

    @server.tool(name="asogenic_prepare_keyword_evidence", annotations=_READ_ONLY)
    @log_tool_call("asogenic_prepare_keyword_evidence")
    def asogenic_prepare_keyword_evidence(
        observations: list[dict[str, Any]], pool: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Validate and group client-supplied research by market, preserving source, date, metric,
        value, and original scale. Inputs are unverified and never alter ASOgenic scores or trigger
        Apple Ads changes. Pass explicit source_type and market for each observation. Optionally
        supply a signed research pool to show matching estimates separately for its exact market
        and locale; scores and observations are never combined."""
        return evidence_tools.prepare_keyword_evidence(observations=observations, pool=pool)

    @server.tool(name="asogenic_research_keywords", annotations=_READ_ONLY)
    @log_tool_call("asogenic_research_keywords")
    async def asogenic_research_keywords(
        bundle_id: str,
        locale: str,
        seeds: list[str],
        target_genre_id: int | None = None,
        brand_name: str | None = None,
        excluded_brand_terms: list[str] | None = None,
        allow_generic_seeds: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Research one locale using Apple autocomplete and iTunes Search. Pass the returned
        pool_ref to assemble_locale or list_brand_candidates to reuse the exact signed pool.
        References are scoped to this workspace and can expire or be evicted.
        """
        return await aso_tools.research_keywords(
            bundle_id=bundle_id,
            locale=locale,
            seeds=seeds,
            target_genre_id=target_genre_id,
            brand_name=brand_name,
            excluded_brand_terms=excluded_brand_terms,
            allow_generic_seeds=allow_generic_seeds,
            force_refresh=force_refresh,
        )

    @server.tool(name="asogenic_complete_local_research", annotations=_READ_ONLY)
    @log_tool_call("asogenic_complete_local_research")
    async def asogenic_complete_local_research(
        plan: dict[str, Any], evidence: dict[str, Any]
    ) -> dict[str, Any]:
        """Score raw public Apple research evidence collected locally under an ASOgenic plan."""
        return await aso_tools.complete_local_research(plan=plan, evidence=evidence)

    @server.tool(name="asogenic_resolve_genre", annotations=_READ_ONLY)
    @log_tool_call("asogenic_resolve_genre")
    async def asogenic_resolve_genre(bundle_id: str) -> dict[str, Any]:
        """Return the app's App Store category ID, resolved from its public listing."""
        return await aso_tools.resolve_genre(bundle_id=bundle_id)

    @server.tool(name="asogenic_assemble_locale", annotations=_READ_ONLY)
    @log_tool_call("asogenic_assemble_locale")
    def asogenic_assemble_locale(
        name_candidates: list[str],
        subtitle_candidates: list[str],
        current_name: str,
        current_subtitle: str,
        pool: dict[str, Any] | None = None,
        pool_ref: str | None = None,
        current_keywords: str = "",
        category_name: str | None = None,
        brand_name: str | None = None,
        excluded_brand_terms: list[str] | None = None,
        required_markets: list[str] | None = None,
    ) -> dict[str, Any]:
        """Select metadata candidates and pack a byte-exact keyword field. Prefer the pool_ref
        returned by research or source optimization. Alternatively pass the entire signed pool
        unchanged. Provide exactly one of pool or pool_ref. Optionally require grounded markets.
        """
        return aso_tools.assemble_locale(
            pool=pool,
            pool_ref=pool_ref,
            name_candidates=name_candidates,
            subtitle_candidates=subtitle_candidates,
            current_name=current_name,
            current_subtitle=current_subtitle,
            current_keywords=current_keywords,
            category_name=category_name,
            brand_name=brand_name,
            excluded_brand_terms=excluded_brand_terms,
            required_markets=required_markets,
        )

    @server.tool(name="asogenic_list_brand_candidates", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_brand_candidates")
    def asogenic_list_brand_candidates(pool: dict[str, Any] | None = None, include_status: bool = False,
                                       pool_ref: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        """Rank competitor apps whose brands appear in the pool. Set include_status for per-term
        coverage and counts. Prefer the returned pool_ref, or pass the complete signed pool.
        Provide exactly one of pool or pool_ref."""
        return aso_tools.list_brand_candidates(pool=pool, pool_ref=pool_ref, include_status=include_status)

    @server.tool(name="asogenic_edit_keyword_field", annotations=_READ_ONLY)
    @log_tool_call("asogenic_edit_keyword_field")
    def asogenic_edit_keyword_field(
        field: str,
        term: str,
        action: str,
        style: str,
        covered_elsewhere: list[str] | None = None,
        is_brand_term: bool = False,
        is_autocomplete_confirmed: bool = False,
    ) -> dict[str, Any]:
        """Insert or remove one term from a keyword field under the assembler's rules."""
        return aso_tools.edit_keyword_field(
            field=field,
            term=term,
            action=action,
            style=style,
            covered_elsewhere=covered_elsewhere,
            is_brand_term=is_brand_term,
            is_autocomplete_confirmed=is_autocomplete_confirmed,
        )

    @server.tool(name="asogenic_optimize_source_search", annotations=_READ_ONLY)
    @log_tool_call("asogenic_optimize_source_search")
    async def asogenic_optimize_source_search(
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
        """Research and propose search-optimized metadata for the source listing."""
        return await aso_tools.optimize_source_search(
            bundle_id=bundle_id,
            source_locale=source_locale,
            current=current,
            seeds=seeds,
            target_genre_id=target_genre_id,
            brand_name=brand_name,
            excluded_brand_terms=excluded_brand_terms,
            force_refresh=force_refresh,
            allow_generic_seeds=allow_generic_seeds,
        )

    @server.tool(name="asogenic_get_conversion_guidance", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_conversion_guidance")
    def asogenic_get_conversion_guidance(
        locale: str, content: dict[str, Any]
    ) -> dict[str, Any]:
        """Return barred-content rules and the current description and promotional text."""
        return aso_tools.get_conversion_guidance(locale=locale, content=content)

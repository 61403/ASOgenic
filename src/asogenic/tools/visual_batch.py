"""Reviewable screenshot placement batch plans with durable Apple baselines."""
from __future__ import annotations

import re
from typing import Any

from asogenic import context
from asogenic.errors import asc_state_error, validation_error
from asogenic.tools.visual_plan import _compatible_specs, _reference_records
from asogenic.tools.visual_verify import _parent_issue

_ID = re.compile(r"[A-Za-z0-9_-]{1,255}\Z")
_READY = {"PREPARE_FOR_SUBMISSION", "READY_FOR_REVIEW", "WAITING_FOR_REVIEW", "IN_REVIEW", "ACCEPTED", "APPROVED"}
_FEATURES = {"appStoreVersionLocalizations": "APP_STORE_VERSIONS",
             "appCustomProductPageLocalizations": "CUSTOM_PRODUCT_PAGES",
             "appStoreVersionExperimentTreatmentLocalizations": "PRODUCT_PAGE_OPTIMIZATIONS"}
_PARENT_FIELDS = {"appStoreVersionLocalizations": set(),
                  "appCustomProductPageLocalizations": {"custom_page_id", "custom_page_version_id"},
                  "appStoreVersionExperimentTreatmentLocalizations": {"experiment_id", "treatment_id"}}


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise validation_error("invalid resource identifier", field_name=field)
    return value


def _group_limit(reference: dict[str, Any], feature: str, group: str) -> int:
    matches: set[int] = set()
    for attrs in _reference_records(reference):
        for candidate in attrs.get("features") or []:
            if not isinstance(candidate, dict) or candidate.get("featureId") != feature:
                continue
            for policy in candidate.get("placementPolicies") or []:
                if not isinstance(policy, dict) or policy.get("placementType") != "APP_SCREENSHOT":
                    continue
                for rule in policy.get("groupLimits") or []:
                    if not isinstance(rule, dict) or not isinstance(rule.get("groupIds"), list) or group not in rule["groupIds"]:
                        continue
                    maximum = rule.get("maxCount")
                    if isinstance(maximum, int) and not isinstance(maximum, bool) and 0 < maximum <= 100:
                        matches.add(maximum)
    if len(matches) != 1:
        raise asc_state_error("Apple reference data does not provide one unambiguous screenshot group limit", code="REFERENCE_UNVERIFIED")
    return next(iter(matches))


def _placements(client: Any, target: dict[str, Any]) -> list[dict[str, str]]:
    kind, loc, group = target["localization_type"], target["localization_id"], target["placement_group"]
    rows = client.list_resource(f"/v1/{kind}/{loc}/placements", params={"filter[placementGroup]": group,
                                "sort": "placementGroupPosition", "include": "image,video"})
    if not isinstance(rows, list) or len(rows) > 200:
        raise asc_state_error("Apple returned malformed or excessive placements", code="MALFORMED_RESPONSE")
    placements: list[dict[str, str]] = []
    for row in rows:
        attrs = row.get("attributes") if isinstance(row, dict) else None
        relationships = row.get("relationships") if isinstance(row, dict) else None
        if (not isinstance(row, dict) or row.get("type") != "appAssetLibraryPlacements" or
            not isinstance(row.get("id"), str) or not _ID.fullmatch(row["id"]) or not isinstance(attrs, dict) or
            attrs.get("placementGroup") != group or not isinstance(attrs.get("placementType"), str) or
            not isinstance(relationships, dict)):
            raise asc_state_error("Apple returned malformed or unfiltered placements", code="MALFORMED_RESPONSE")
        linked = []
        for relation, resource in (("image", "appAssetLibraryImages"), ("video", "appAssetLibraryVideos")):
            value = relationships.get(relation)
            ref = value.get("data") if isinstance(value, dict) else None
            if isinstance(ref, dict) and ref.get("type") == resource and isinstance(ref.get("id"), str) and _ID.fullmatch(ref["id"]):
                linked.append((relation, ref["id"]))
        if len(linked) != 1 or (attrs["placementType"] == "APP_SCREENSHOT" and linked[0][0] != "image"):
            raise asc_state_error("Apple placement has an unverified asset relationship", code="MALFORMED_RESPONSE")
        placements.append({"placement_id": row["id"], "placement_type": attrs["placementType"],
                           "asset_kind": linked[0][0], "asset_id": linked[0][1]})
    if len({item["placement_id"] for item in placements}) != len(placements):
        raise asc_state_error("Apple returned duplicate placement IDs", code="MALFORMED_RESPONSE")
    screenshots = [item["asset_id"] for item in placements if item["placement_type"] == "APP_SCREENSHOT"]
    if len(set(screenshots)) != len(screenshots):
        raise asc_state_error("the target already has duplicate screenshot assets", code="AMBIGUOUS_PLACEMENTS")
    return placements


def _build_visual_plan(*, app_id: str, platform: str, targets: list[dict[str, Any]]) -> dict[str, Any]:
    """Read and validate Apple state without saving or changing it."""
    if not isinstance(targets, list) or not 1 <= len(targets) <= 20:
        raise validation_error("targets must contain 1 to 20 groups", field_name="targets")
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    _id(resolved.app_id, "app_id")
    if not resolved.version_id:
        raise asc_state_error("app has no resolved version", code="NOT_FOUND")
    _id(resolved.version_id, "version_id")
    localization_ids = client.list_app_store_version_localizations(resolved.version_id)
    library = client.get_resource(f"/v1/apps/{resolved.app_id}/assetLibrary").get("data")
    if not isinstance(library, dict) or library.get("type") != "appAssetLibraries":
        raise asc_state_error("Apple did not return the app's asset library", code="MALFORMED_RESPONSE")
    library_id = _id(library.get("id"), "library_id")
    images = client.list_resource(f"/v1/appAssetLibraries/{library_id}/images", params={})
    if not isinstance(images, list) or any(not isinstance(row, dict) or row.get("type") != "appAssetLibraryImages"
                                          or not isinstance(row.get("id"), str) or not _ID.fullmatch(row["id"])
                                          for row in images):
        raise asc_state_error("Apple returned malformed library images", code="MALFORMED_RESPONSE")
    if len({row["id"] for row in images}) != len(images):
        raise asc_state_error("Apple returned duplicate library image IDs", code="MALFORMED_RESPONSE")
    images_by_id = {row["id"]: row for row in images}
    reference = client.get_resource("/v1/appAssetLibraryRefData")
    groups: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    parent_cache: dict[str, list[dict[str, Any]]] = {}
    for target in targets:
        if not isinstance(target, dict):
            raise validation_error("each target must be an object", field_name="targets")
        kind = target.get("localization_type")
        if not isinstance(kind, str) or kind not in _FEATURES:
            raise validation_error("unsupported target localization_type", field_name="targets")
        required = {"localization_type", "localization_id", "locale", "placement_group", "asset_ids"} | _PARENT_FIELDS[kind]
        if set(target) != required:
            raise validation_error("target must contain exactly the required group and parent fields", field_name="targets")
        loc = _id(target["localization_id"], "localization_id")
        group = _id(target["placement_group"], "placement_group")
        for parent_field in _PARENT_FIELDS[kind]:
            _id(target[parent_field], parent_field)
        locale = target["locale"]
        if not isinstance(locale, str) or not locale.strip() or len(locale) > 100:
            raise validation_error("locale must be non-empty", field_name="locale")
        desired = target["asset_ids"]
        if not isinstance(desired, list) or len(desired) > 100:
            raise validation_error("asset_ids must be an ordered list of at most 100 images", field_name="asset_ids")
        for identifier in desired:
            _id(identifier, "asset_ids")
        if len(set(desired)) != len(desired):
            raise validation_error("asset_ids must be unique within each group", field_name="asset_ids")
        key = (kind, loc, group)
        if key in seen:
            raise validation_error("duplicate target group", field_name="targets")
        seen.add(key)
        if kind == "appStoreVersionLocalizations" and not resolved.is_editable:
            raise asc_state_error("app store version is not editable", code="VERSION_NOT_EDITABLE")
        issue = _parent_issue(client, resolved, {"bundle_id": app_id, "platform": platform,
                              "version_id": resolved.version_id}, target, localization_ids, parent_cache)
        if issue is not None:
            raise asc_state_error("could not verify the target surface belongs to this app and locale",
                                  code="SURFACE_UNVERIFIED", detail=issue)
        limit = _group_limit(reference, _FEATURES[kind], group)
        if len(desired) > limit:
            raise validation_error("desired screenshot count exceeds Apple's group limit", field_name="asset_ids", limit=limit)
        matching_specs = _compatible_specs(reference, "APP_SCREENSHOT", group, "APP_SCREENSHOTS_AND_PREVIEWS")
        allowed_specs = {spec.get("specId") for spec in matching_specs if isinstance(spec.get("specId"), str)}
        if desired and not allowed_specs:
            raise asc_state_error("Apple reference data has no matching screenshot specifications", code="REFERENCE_UNVERIFIED")
        for asset_id in desired:
            row = images_by_id.get(asset_id)
            attrs = row.get("attributes") if row is not None else None
            if (not isinstance(attrs, dict) or not isinstance(attrs.get("state"), str) or
                attrs["state"] not in _READY or attrs.get("category") != "APP_SCREENSHOTS_AND_PREVIEWS" or
                not isinstance(attrs.get("specId"), str) or attrs["specId"] not in allowed_specs):
                raise asc_state_error("asset is not a ready, compatible image in the app's library", code="ASSET_UNVERIFIED", detail={"asset_id": asset_id})
        before = _placements(client, target)
        existing = {row["asset_id"]: row["placement_id"] for row in before if row["placement_type"] == "APP_SCREENSHOT"}
        groups.append({"target": target, "limit": limit, "before": before,
                       "create_asset_ids": [asset_id for asset_id in desired if asset_id not in existing],
                       "remove_placements": [row for row in before if row["placement_type"] == "APP_SCREENSHOT" and row["asset_id"] not in desired],
                       "retain_placements": [row for row in before if row["placement_type"] != "APP_SCREENSHOT" or row["asset_id"] in desired]})
    return {"kind": "visual_batch_plan", "schema_version": 1, "revision": 0, "progress": None,
            "app_id": app_id, "platform": platform, "resolved_app_id": resolved.app_id,
            "version_id": resolved.version_id, "library_id": library_id, "groups": groups}


def prepare_visual_batch(*, app_id: str, platform: str, targets: list[dict[str, Any]],
                         confirm: bool, retention_days: int = 90) -> dict[str, Any]:
    """Capture exact existing placements and proposed ordered assets for human review."""
    if not confirm:
        raise validation_error("explicit confirmation is required to save a visual batch plan", field_name="confirm")
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 1 <= retention_days <= 365:
        raise validation_error("retention_days must be between 1 and 365", field_name="retention_days")
    plan = _build_visual_plan(app_id=app_id, platform=platform, targets=targets)
    plan_id = context.get_snapshot_store().create(plan, retention_days=retention_days)
    return {"plan_id": plan_id, "plan": plan, "apple_writes": False, "human_review_required": True,
            "note": "Review all removals and the desired screenshot order. This captures a baseline only; no Apple changes were made."}

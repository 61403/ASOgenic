"""Read-only verification of Asset Library placement identity and order."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from asogenic import context
from asogenic.errors import validation_error
from asogenic.tools.visual_plan import _LOCALIZATION_TYPES

_ID = re.compile(r"[A-Za-z0-9_-]{1,255}\Z")
_READY_STATES = {"PREPARE_FOR_SUBMISSION", "READY_FOR_REVIEW", "WAITING_FOR_REVIEW",
                 "IN_REVIEW", "ACCEPTED", "APPROVED", "COMPLETE"}
_FAILED_STATES = {"FAILED", "REJECTED", "ARCHIVED"}


def _parent_issue(
    client: Any, resolved: Any, app: dict[str, Any], entry: dict[str, Any],
    localization_ids: dict[str, Any], cache: dict[str, list[dict[str, Any]]],
) -> dict[str, str] | None:
    """Prove membership through Apple-owned relationship endpoints; absence fails closed."""
    kind = entry["localization_type"]
    if resolved is None:
        return {"code": "app_unverified", "status": "unverified"}
    if kind in {"appStoreVersionLocalizations", "appStoreVersionExperimentTreatmentLocalizations"}:
        if not resolved.version_id:
            return {"code": "app_version_unverified", "status": "unverified"}
        if app.get("version_id") and app["version_id"] != resolved.version_id:
            return {"code": "version_mismatch", "status": "mismatch"}
    if kind == "appStoreVersionLocalizations":
        localized = localization_ids.get(entry["locale"])
        return None if localized is not None and localized.version_localization_id == entry["localization_id"] else {
            "code": "locale_or_localization_mismatch", "status": "mismatch"}

    def get_list(path: str) -> list[dict[str, Any]]:
        if path not in cache:
            cache[path] = client.list_resource(path, params={})
        return cache[path]

    def has_resource(path: str, resource_type: str, resource_id: str) -> bool:
        return any(isinstance(item, dict) and item.get("type") == resource_type and item.get("id") == resource_id
                   for item in get_list(path))

    def locale_issue(path: str, resource_type: str) -> dict[str, str] | None:
        found = next((item for item in get_list(path) if isinstance(item, dict)
                      and item.get("type") == resource_type and item.get("id") == entry["localization_id"]), None)
        if found is None:
            return {"code": "localization_parent_unverified", "status": "unverified"}
        attrs = found.get("attributes")
        if not isinstance(attrs, dict) or not isinstance(attrs.get("locale"), str):
            return {"code": "locale_unverified", "status": "unverified"}
        return None if attrs["locale"] == entry["locale"] else {"code": "locale_mismatch", "status": "mismatch"}

    def valid_id(key: str) -> bool:
        return isinstance(entry.get(key), str) and bool(_ID.fullmatch(entry[key]))

    if kind == "appCustomProductPageLocalizations":
        if not valid_id("custom_page_id") or not valid_id("custom_page_version_id"):
            return {"code": "custom_page_identity_unverified", "status": "unverified"}
        page, version = entry["custom_page_id"], entry["custom_page_version_id"]
        if not has_resource(f"/v1/apps/{resolved.app_id}/appCustomProductPages", "appCustomProductPages", page):
            return {"code": "custom_page_app_unverified", "status": "unverified"}
        if not has_resource(f"/v1/appCustomProductPages/{page}/appCustomProductPageVersions",
                            "appCustomProductPageVersions", version):
            return {"code": "custom_page_version_unverified", "status": "unverified"}
        return locale_issue(f"/v1/appCustomProductPageVersions/{version}/appCustomProductPageLocalizations",
                            "appCustomProductPageLocalizations")
    if kind == "appStoreVersionExperimentTreatmentLocalizations":
        if not valid_id("experiment_id") or not valid_id("treatment_id"):
            return {"code": "treatment_identity_unverified", "status": "unverified"}
        experiment, treatment = entry["experiment_id"], entry["treatment_id"]
        if not has_resource(f"/v1/appStoreVersions/{resolved.version_id}/appStoreVersionExperimentsV2",
                            "appStoreVersionExperiments", experiment):
            return {"code": "experiment_version_unverified", "status": "unverified"}
        if not has_resource(f"/v2/appStoreVersionExperiments/{experiment}/appStoreVersionExperimentTreatments",
                            "appStoreVersionExperimentTreatments", treatment):
            return {"code": "treatment_experiment_unverified", "status": "unverified"}
        return locale_issue(f"/v1/appStoreVersionExperimentTreatments/{treatment}/appStoreVersionExperimentTreatmentLocalizations",
                            "appStoreVersionExperimentTreatmentLocalizations")
    if kind == "appEventLocalizations":
        if not valid_id("event_id"):
            return {"code": "event_identity_unverified", "status": "unverified"}
        event = entry["event_id"]
        if not has_resource(f"/v1/apps/{resolved.app_id}/appEvents", "appEvents", event):
            return {"code": "event_app_unverified", "status": "unverified"}
        return locale_issue(f"/v1/appEvents/{event}/localizations", "appEventLocalizations")
    return {"code": "parent_unverified", "status": "unverified"}


def verify_visual_assignments(*, manifest: dict[str, Any]) -> dict[str, Any]:
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list) or not 1 <= len(assets) <= 50:
        raise validation_error("manifest must contain 1 to 50 assets", field_name="manifest")
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    ids: set[str] = set()
    for entry in assets:
        if not isinstance(entry, dict):
            raise validation_error("each asset must be an object", field_name="manifest")
        keys = ("id", "asset_id", "localization_type", "localization_id", "placement_type", "placement_group", "locale")
        if any(not isinstance(entry.get(key), str) or not entry[key].strip() or len(entry[key]) > 255 for key in keys):
            raise validation_error("asset and target IDs must be non-empty strings", field_name="manifest")
        if not _ID.fullmatch(entry["asset_id"]) or not _ID.fullmatch(entry["localization_id"]):
            raise validation_error("invalid asset or localization ID", field_name="manifest")
        if entry["localization_type"] not in _LOCALIZATION_TYPES:
            raise validation_error("unsupported localization_type", field_name="manifest")
        position = entry.get("position")
        if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= 10:
            raise validation_error("position must be an integer from 1 to 10", field_name="manifest")
        if entry["id"] in ids:
            raise validation_error("manifest asset IDs must be unique", field_name="manifest")
        ids.add(entry["id"])
        key = (entry["localization_type"], entry["localization_id"], entry["placement_type"], entry["placement_group"])
        groups[key].append(entry)
    for entries in groups.values():
        positions = [item["position"] for item in entries]
        if sorted(positions) != list(range(1, len(positions) + 1)):
            raise validation_error("each group must list every position in order starting at 1", field_name="manifest")
    client = context.get_asc_client()
    app = manifest.get("app")
    resolved = None
    localization_ids: dict[str, Any] = {}
    if isinstance(app, dict) and isinstance(app.get("bundle_id"), str) and app["bundle_id"].strip() and (
        isinstance(app.get("platform"), str) and app["platform"].strip()
    ):
        resolved = client.resolve_app(app["bundle_id"], platform=app["platform"])
        if resolved.version_id is not None:
            localization_ids = client.list_app_store_version_localizations(resolved.version_id)
    results = []
    parent_cache: dict[str, list[dict[str, Any]]] = {}
    for (localization_type, localization_id, placement_type, placement_group), entries in groups.items():
        placements = client.list_resource(
            f"/v1/{localization_type}/{localization_id}/placements",
            params={"sort": "placementGroupPosition", "filter[placementType]": placement_type,
                    "filter[placementGroup]": placement_group, "include": "image"},
        )
        # Defensive checks: do not trust a server that ignores filters or returns malformed rows.
        valid_placements = all(isinstance(p, dict) and isinstance(p.get("attributes"), dict)
                               and p["attributes"].get("placementType") == placement_type
                               and p["attributes"].get("placementGroup") == placement_group for p in placements)
        for entry in sorted(entries, key=lambda item: item["position"]):
            issues = []
            parent_issue = _parent_issue(client, resolved, app if isinstance(app, dict) else {}, entry,
                                         localization_ids, parent_cache)
            if parent_issue is not None:
                issues.append(parent_issue)
            if not valid_placements:
                issues.append({"code": "malformed_placements", "status": "unverified"})
            if len(placements) != len(entries):
                issues.append({"code": "placement_count_mismatch", "status": "mismatch"})
            index = entry["position"] - 1
            placement = placements[index] if index < len(placements) and isinstance(placements[index], dict) else None
            linked = None
            if placement:
                relationships = placement.get("relationships") or {}
                if isinstance(relationships, dict):
                    relationship = relationships.get("image") or {}
                    if isinstance(relationship, dict):
                        ref = relationship.get("data")
                        if isinstance(ref, dict) and ref.get("type") == "appAssetLibraryImages":
                            linked = ref.get("id")
            placement_state = (placement.get("attributes") or {}).get("state") if placement else None
            if placement is not None and (not isinstance(placement_state, str) or not placement_state.startswith("PARENT_")):
                issues.append({"code": "placement_state_unconfirmed", "status": "unverified"})
            if placement is None:
                issues.append({"code": "placement_missing", "status": "mismatch"})
            elif not isinstance(placement.get("id"), str) or not placement["id"]:
                issues.append({"code": "placement_id_missing", "status": "unverified"})
            if placement is not None and linked is None:
                issues.append({"code": "asset_relationship_missing", "status": "unverified"})
            elif placement is not None and linked != entry["asset_id"]:
                issues.append({"code": "asset_id_mismatch", "status": "mismatch"})
            asset_data = client.get_resource(f"/v1/appAssetLibraryImages/{entry['asset_id']}").get("data")
            attrs = asset_data.get("attributes") if isinstance(asset_data, dict) else None
            if not isinstance(asset_data, dict) or asset_data.get("id") != entry["asset_id"] or not isinstance(attrs, dict):
                issues.append({"code": "asset_details_missing", "status": "unverified"})
                attrs = {}
            state = attrs.get("state")
            if state in _FAILED_STATES:
                issues.append({"code": "asset_processing_failed", "status": "mismatch"})
            elif state not in _READY_STATES:
                issues.append({"code": "asset_processing_unconfirmed", "status": "unverified"})
            expected_specs = entry.get("matching_spec_ids")
            spec_id = attrs.get("specId")
            if not isinstance(expected_specs, list) or not expected_specs or not spec_id:
                issues.append({"code": "spec_unverified", "status": "unverified"})
            elif spec_id not in expected_specs:
                issues.append({"code": "spec_mismatch", "status": "mismatch"})
            expected_image = entry.get("image")
            image_asset = attrs.get("imageAsset")
            if not isinstance(expected_image, dict) or not isinstance(image_asset, dict) or any(
                not isinstance(image_asset.get(key), int) or not isinstance(expected_image.get(key), int)
                for key in ("width", "height")
            ):
                issues.append({"code": "dimensions_unverified", "status": "unverified"})
            elif any(image_asset[key] != expected_image[key] for key in ("width", "height")):
                issues.append({"code": "dimensions_mismatch", "status": "mismatch"})
            status = "mismatch" if any(issue["status"] == "mismatch" for issue in issues) else (
                "unverified" if issues else "matched")
            results.append({"id": entry["id"], "asset_id": entry["asset_id"], "position": entry["position"],
                            "placement_id": placement.get("id") if placement else None, "placement_state": placement_state,
                            "asset_state": state,
                            "spec_id": spec_id, "result": status, "issues": issues})
    return {"results": results, "verified": all(item["result"] == "matched" for item in results),
            "note": "Checks Apple asset ID, processing, spec, dimensions and order. Apple does not expose "
                    "the original SHA-256 here; the local file-to-asset binding depends on the upload receipt. "
                    "A match does not mean the parent is approved or live; visual review remains necessary."}

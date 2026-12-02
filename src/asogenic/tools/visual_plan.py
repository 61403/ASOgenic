"""Reviewable, read-only visual asset plans using current Apple reference data."""
from __future__ import annotations

from typing import Any

from asogenic import context
from asogenic.errors import ASOgenicError, validation_error
from asogenic.tools.image_validation import inspect_image

_LOCALIZATION_TYPES = {"appStoreVersionLocalizations", "appCustomProductPageLocalizations",
                       "appEventLocalizations", "appStoreVersionExperimentTreatmentLocalizations"}


def _reference_records(reference: dict[str, Any]) -> list[dict[str, Any]]:
    data = reference.get("data")
    if not isinstance(data, list):
        return []
    return [item["attributes"] for item in data if isinstance(item, dict) and isinstance(item.get("attributes"), dict)]


def _compatible_specs(reference: dict[str, Any], placement_type: str, placement_group: str,
                      category: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for attrs in _reference_records(reference):
        spec_ids: set[str] = set()
        types = attrs.get("placementTypes")
        if not isinstance(types, list):
            continue
        for placement in types:
            if not isinstance(placement, dict) or placement.get("placementTypeId") != placement_type:
                continue
            categories = placement.get("acceptsAssetCategories")
            if not isinstance(categories, list) or category not in categories:
                continue
            for mapping in placement.get("specMappings") or []:
                if isinstance(mapping, dict) and mapping.get("placementGroupId") == placement_group:
                    spec_ids.update(x for x in (mapping.get("specs") or []) if isinstance(x, str))
        specs = attrs.get("imageSpecs")
        if isinstance(specs, list):
            result.extend(spec for spec in specs if isinstance(spec, dict) and spec.get("specId") in spec_ids)
    return result


def _spec_matches(spec: dict[str, Any], image: dict[str, Any], file_name: str) -> bool | None:
    dims = spec.get("dimensions")
    if not isinstance(dims, dict):
        return None
    names = ("minWidth", "maxWidth", "minHeight", "maxHeight")
    if any(not isinstance(dims.get(name), int) or isinstance(dims.get(name), bool) for name in names):
        return None
    extensions = spec.get("fileExtensions")
    max_size = spec.get("maxFileSize")
    if not isinstance(extensions, list) or not extensions or not isinstance(max_size, int) or isinstance(max_size, bool):
        return None
    width, height = image["width"], image["height"]
    suffix = "." + file_name.rsplit(".", 1)[-1].lower()
    if not (dims["minWidth"] <= width <= dims["maxWidth"] and dims["minHeight"] <= height <= dims["maxHeight"]):
        return False
    if suffix not in [value.lower() for value in extensions if isinstance(value, str)] or image["bytes"] > max_size:
        return False
    # Apple can describe a range with a fixed aspect ratio. Their integer dimensions may
    # round the nominal ratio, so allow a small error rather than rejecting valid examples.
    ratio = spec.get("aspectRatio")
    if ratio is not None:
        if not isinstance(ratio, str) or ":" not in ratio:
            return None
        try:
            left, right = (int(part) for part in ratio.split(":"))
            if left <= 0 or right <= 0:
                return None
        except ValueError:
            return None
        if abs((width / height) / (left / right) - 1) > 0.005:
            return False
    return True


def plan_visual_assets(*, manifest: dict[str, Any]) -> dict[str, Any]:
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list) or not 1 <= len(assets) <= 50:
        raise validation_error("manifest must contain 1 to 50 assets", field_name="manifest")
    client = context.get_asc_client()
    reference = client.get_resource("/v1/appAssetLibraryRefData")
    seen_ids: set[str] = set()
    seen_slots: set[tuple[str, str, str, str, int]] = set()
    results = []
    for asset in assets:
        if not isinstance(asset, dict):
            raise validation_error("each asset must be an object", field_name="manifest")
        required = ("id", "file_name", "category", "placement_type", "placement_group", "localization_type", "localization_id", "locale")
        if any(not isinstance(asset.get(key), str) or not asset[key].strip() or len(asset[key]) > 255 for key in required):
            raise validation_error("asset target and file fields must be non-empty strings", field_name="manifest")
        if asset["localization_type"] not in _LOCALIZATION_TYPES:
            raise validation_error("unsupported localization_type", field_name="manifest")
        if asset["id"] in seen_ids:
            raise validation_error("asset IDs must be unique", field_name="manifest")
        seen_ids.add(asset["id"])
        position = asset.get("position")
        if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= 10:
            raise validation_error("asset position must be an integer from 1 to 10", field_name="manifest")
        slot = (asset["localization_type"], asset["localization_id"], asset["placement_type"], asset["placement_group"], position)
        if slot in seen_slots:
            raise validation_error("two assets target the same position", field_name="manifest")
        seen_slots.add(slot)
        output = {key: asset[key] for key in required}
        output["position"] = position
        for key in ("asset_id", "treatment_id", "experiment_id", "custom_page_id", "custom_page_version_id",
                    "event_id", "source_capture", "source_kind", "frame", "orientation", "hypothesis"):
            if key in asset:
                if not isinstance(asset[key], str) or len(asset[key]) > 2000:
                    raise validation_error(f"{key} must be bounded text", field_name="manifest")
                output[key] = asset[key]
        for key in ("image_base64", "image_path", "sha256"):
            if key in asset and asset[key] is not None and not isinstance(asset[key], str):
                raise validation_error(f"{key} must be text", field_name="manifest")
        problems = []
        try:
            image = inspect_image(file_name=asset["file_name"], image_base64=asset.get("image_base64"),
                                  image_path=asset.get("image_path"), expected_sha256=asset.get("sha256"))
        except ASOgenicError as exc:
            image = None
            problems.append({"code": "image_invalid", "message": exc.message})
        if image is not None and image["exif_orientation"] not in (None, 1):
            problems.append({"code": "exif_orientation", "message": "Image has non-default orientation metadata; normalize and recheck dimensions."})
        orientation = asset.get("orientation")
        if image is not None and orientation in {"portrait", "landscape"}:
            actual_orientation = "portrait" if image["height"] > image["width"] else "landscape" if image["width"] > image["height"] else "square"
            if orientation != actual_orientation:
                problems.append({"code": "orientation_mismatch", "message": "Raw image orientation differs from the planned orientation."})
        specs = _compatible_specs(reference, asset["placement_type"], asset["placement_group"], asset["category"])
        if not specs:
            spec_status = "unverified"
            problems.append({"code": "spec_unavailable", "message": "No matching image specifications in Apple reference data."})
            matched: list[str] = []
        elif image is None:
            spec_status, matched = "unverified", []
        else:
            evaluated = [(spec, _spec_matches(spec, image, asset["file_name"])) for spec in specs]
            matched = [spec["specId"] for spec, match in evaluated if match is True]
            if matched:
                spec_status = "matched"
            elif any(match is None for _, match in evaluated):
                spec_status = "unverified"
                problems.append({"code": "spec_incomplete", "message": "Apple reference data could not be fully evaluated."})
            else:
                spec_status = "mismatch"
                problems.append({"code": "spec_mismatch", "message": "Image does not match the returned Apple specifications."})
        output.update({"image": image, "spec_status": spec_status, "matching_spec_ids": matched,
                       "issues": problems, "human_review_required": True})
        results.append(output)
    return {"assets": results, "reference_source": "appAssetLibraryRefData", "reference_verified_live": True,
            "ready_for_visual_review": all(not item["issues"] for item in results),
            "note": "Source capture, frame authenticity, text legibility, parent-surface eligibility, group limits, "
                    "assignment, and human approval are not verified. This preview does not upload or assign assets."}

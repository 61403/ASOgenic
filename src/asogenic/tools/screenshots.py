"""Screenshot management — the one required App Store asset no existing tool touches (every
other tool here is text). Apple's own upload flow is three steps (reserve, PUT the raw bytes to
a signed URL, commit with a checksum); this wraps all three behind one call so the client only
ever has to hand over the image bytes, not orchestrate Apple's asset-upload protocol itself.

Least live-tested part of this addition: the reserve/commit request shapes below follow Apple's
documented asset-upload pattern (the same shape appPreviews and build uploads use), but unlike
the rest of this server's ASC calls, no screenshot was actually uploaded against a real app while
building this — the metadata-only tools were verified live, this wasn't, since a real upload
writes an image to a real app's live listing.
"""

from __future__ import annotations

import time
from typing import Any

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error, validation_error
from asogenic.tools.image_validation import validated_image
from asogenic.tools.media_io import BinarySource, open_staged_media, upload_operations

# How long/many times upload_screenshot polls assetDeliveryState after commit before giving up
# and reporting whatever it last saw. Apple's own processing is genuinely async and can outlast
# this window — that's fine, a caller unsure after this returns can keep polling themselves via
# asogenic_get_screenshot_status. What this window exists to catch is the FAILED case (e.g. an
# alpha channel Apple rejects outright), confirmed live to otherwise stay invisible until a
# submission attempt fails much later with the failure buried in unrelated ASC error detail.
_DELIVERY_POLL_ATTEMPTS = 5
_DELIVERY_POLL_INTERVAL_S = 2.0
MAX_SCREENSHOTS_PER_SET = 10
SUPPORTED_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png"})


def _require_screenshot_id(reservation: dict[str, Any]) -> str:
    screenshot_id = reservation.get("id")
    if not isinstance(screenshot_id, str) or not screenshot_id:
        raise asc_state_error(
            "Apple did not return an id while reserving the screenshot upload",
            code="MALFORMED_RESPONSE",
            detail=reservation,
        )
    return screenshot_id

def _resolve_version_localization_id(
    app_id: str, platform: str, locale: str, *, require_editable: bool = False
) -> str:
    client = context.get_asc_client()
    resolved = client.resolve_app(app_id, platform=platform)
    if resolved.version_id is None:
        raise asc_state_error(f"app '{app_id}' has no app store version", code="NOT_FOUND")
    if require_editable and not resolved.is_editable:
        raise asc_state_error(
            f"version for app '{app_id}' is not editable in its current state "
            f"({resolved.version_state or 'unknown'}); upload media on an editable version",
            code="VERSION_NOT_EDITABLE",
        )
    locale_ids = client.list_app_store_version_localizations(resolved.version_id)
    ids = locale_ids.get(locale)
    if ids is None or ids.version_localization_id is None:
        raise asc_state_error(
            f"locale '{locale}' has no app store version localization yet — create one first "
            "(asogenic_fetch_source/asogenic_publish for this locale) before adding screenshots",
            code="NOT_FOUND",
        )
    return ids.version_localization_id


def list_screenshots(*, app_id: str, platform: str, locale: str) -> dict[str, Any]:
    version_localization_id = _resolve_version_localization_id(app_id, platform, locale)
    client = context.get_asc_client()
    sets = client.list_screenshot_sets(version_localization_id)
    return {
        "screenshot_sets": [
            {"id": s.id, "display_type": s.display_type, "screenshot_ids": s.screenshot_ids} for s in sets
        ]
    }


def get_screenshot_manifest(*, app_id: str, platform: str, locale: str) -> dict[str, Any]:
    """Read the ordered legacy screenshot sets and each asset's Apple-provided metadata."""
    from asogenic.tools.screenshot_download import _image_url

    localization_id = _resolve_version_localization_id(app_id, platform, locale)
    client = context.get_asc_client()
    sets = client.list_screenshot_sets(localization_id)
    output = []
    checksums: dict[str, list[str]] = {}
    for group in sets:
        screenshots = []
        for position, screenshot_id in enumerate(group.screenshot_ids, 1):
            entry: dict[str, Any] = {"screenshot_id": screenshot_id, "position": position,
                                     "locale": locale, "display_type": group.display_type}
            try:
                response = client.get_resource(f"/v1/appScreenshots/{screenshot_id}", params={
                    "fields[appScreenshots]": "fileName,fileSize,sourceFileChecksum,imageAsset,assetDeliveryState"})
                data = response.get("data") or {}
                if data.get("id") != screenshot_id:
                    raise asc_state_error("Apple returned a different screenshot identity", code="MALFORMED_RESPONSE")
                attrs = data.get("attributes") or {}
                asset = attrs.get("imageAsset")
                entry.update({"file_name": attrs.get("fileName"), "file_size": attrs.get("fileSize"),
                              "source_checksum": attrs.get("sourceFileChecksum"),
                              "delivery_state": (attrs.get("assetDeliveryState") or {}).get("state"),
                              "width": None, "height": None, "thumbnail_url": None})
                if isinstance(entry["source_checksum"], str) and entry["source_checksum"]:
                    checksums.setdefault(entry["source_checksum"], []).append(screenshot_id)
                if asset:
                    _url, width, height = _image_url(asset)
                    thumb_width = min(width, 200)
                    thumb_height = max(1, round(height * thumb_width / width))
                    entry.update({"width": width, "height": height,
                                  "thumbnail_url": asset["templateUrl"].replace("{w}", str(thumb_width)).replace("{h}", str(thumb_height)).replace("{f}", "png")})
            except ASOgenicError as exc:
                entry["error"] = str(exc)
            screenshots.append(entry)
        output.append({"screenshot_set_id": group.id, "display_type": group.display_type, "screenshots": screenshots})
    duplicates = [ids for ids in checksums.values() if len(ids) > 1]
    return {"locale": locale, "screenshot_sets": output, "duplicate_checksum_groups": duplicates,
            "note": "Positions follow Apple relationship order. Source checksums are supplied by Apple; processed thumbnails are not the original file or a SHA-256 verification."}


def preview_screenshot_contact_sheet(*, images: list[dict[str, Any]]) -> dict[str, Any]:
    """Create a bounded, in-memory visual preview without mutating Apple or saving a file."""
    import base64
    import io
    from contextlib import ExitStack

    from PIL import Image, ImageDraw, ImageOps

    if not isinstance(images, list) or not 1 <= len(images) <= 10:
        raise validation_error("images must contain one to ten screenshots", field_name="images")
    columns = min(4, len(images))
    rows = (len(images) + columns - 1) // columns
    tile_width, tile_height = 240, 380
    sheet = Image.new("RGB", (columns * tile_width, rows * tile_height), "#eeeeee")
    draw = ImageDraw.Draw(sheet)
    details = []
    total_bytes = 0
    reference = None
    for index, item in enumerate(images):
        if not isinstance(item, dict) or not isinstance(item.get("file_name"), str):
            raise validation_error("every image needs a file_name and exactly one media source", field_name="images")
        file_name = item["file_name"]
        if any(item.get(key) is not None and not isinstance(item[key], str)
               for key in ("image_base64", "image_path", "staged_upload_id", "sha256", "locale", "display_type", "placement_group")):
            raise validation_error("image source, hash, locale and display type must be text", field_name="images")
        if len(item.get("image_base64") or "") > ((16 * 1024 * 1024 + 2) // 3) * 4:
            raise validation_error("contact-sheet image exceeds the preview size limit", field_name="images")
        with ExitStack() as stack:
            staged_id = item.get("staged_upload_id")
            expected: str | None
            if staged_id is not None:
                if item.get("image_base64") is not None or item.get("image_path") is not None:
                    raise validation_error("provide only one media source", field_name="images")
                source, staged_digest = stack.enter_context(open_staged_media(staged_id))
                if item.get("sha256") is not None and item["sha256"].lower() != staged_digest:
                    raise validation_error("staged image does not match the supplied SHA-256", field_name="images")
                expected = staged_digest
            else:
                source = BinarySource.from_inputs(base64_value=item.get("image_base64"), file_path=item.get("image_path"), field_name="image")
                expected = item.get("sha256")
            total_bytes += source.size
            if source.size > 16 * 1024 * 1024 or total_bytes > 80 * 1024 * 1024:
                raise validation_error("contact-sheet images exceed the preview size limit", field_name="images")
            frozen, image_details = stack.enter_context(validated_image(source, file_name=file_name, expected_sha256=expected))
            stream = frozen._stream
            assert stream is not None
            stream.seek(0)
            with Image.open(stream) as image:
                preview = ImageOps.exif_transpose(image).convert("RGB")
                preview.thumbnail((220, 330))
                left = (index % columns) * tile_width + (tile_width - preview.width) // 2
                top = (index // columns) * tile_height + 5
                sheet.paste(preview, (left, top))
            label = f"{index + 1}. " + file_name.encode("ascii", "replace").decode("ascii")[:30]
            draw.text(((index % columns) * tile_width + 8, (index // columns) * tile_height + 345), label, fill="#222222")
            dimension_status = "unverified"
            placement_group = item.get("placement_group")
            if placement_group:
                from asogenic.tools.visual_plan import _compatible_specs, _spec_matches
                if reference is None:
                    reference = context.get_asc_client().get_resource("/v1/appAssetLibraryRefData")
                specs = _compatible_specs(reference, "APP_SCREENSHOT", placement_group, "APP_SCREENSHOTS_AND_PREVIEWS")
                outcomes = [_spec_matches(spec, image_details, file_name) for spec in specs]
                dimension_status = "matched" if True in outcomes else "mismatch" if outcomes and None not in outcomes else "unverified"
            details.append({"position": index + 1, "locale": item.get("locale"),
                            "display_type": item.get("display_type"), "placement_group": placement_group,
                            "dimension_status": dimension_status, **image_details})
    output = io.BytesIO()
    sheet.save(output, format="JPEG", quality=75, optimize=True)
    if output.tell() > 1024 * 1024:
        raise validation_error("contact sheet exceeds the preview response limit", field_name="images")
    return {"content_type": "image/jpeg", "image_base64": base64.b64encode(output.getvalue()).decode("ascii"),
            "images": details, "note": "Visual preview only. Supply an Apple Asset Library placement_group to check current reference dimensions; verify legacy display-type mapping and placement identity separately."}


def upload_screenshot(
    *,
    app_id: str,
    platform: str,
    locale: str,
    display_type: str,
    file_name: str,
    image_base64: str | None = None,
    image_path: str | None = None,
    expected_sha256: str | None = None,
    staged_upload_id: str | None = None,
) -> dict[str, Any]:
    """Reserve → PUT the raw bytes → commit in one call.

    Supply either base64-encoded PNG/JPEG bytes or a local file path in a stdio deployment.
    Reuses an existing screenshot set for `display_type` if the locale already has one; creates
    one otherwise.
    """
    if not display_type.strip() or not display_type.startswith("APP_"):
        raise validation_error(
            "display_type must be a non-empty App Store Connect display type (for example APP_IPHONE_67)",
            field_name="display_type",
        )
    if staged_upload_id is not None:
        if image_base64 is not None or image_path is not None:
            raise validation_error("provide only one media source", field_name="staged_upload_id")

        with open_staged_media(staged_upload_id) as (staged, digest):
            if expected_sha256 is not None and expected_sha256.lower() != digest:
                raise validation_error("staged image does not match the approved SHA-256", field_name="expected_sha256")
            with validated_image(staged, file_name=file_name, expected_sha256=digest) as (frozen, image):
                return _upload_validated_screenshot(
                    app_id=app_id, platform=platform, locale=locale, display_type=display_type,
                    file_name=file_name, source=frozen, image=image,
                )
    source = BinarySource.from_inputs(
        base64_value=image_base64, file_path=image_path, field_name="image"
    )
    with validated_image(source, file_name=file_name, expected_sha256=expected_sha256) as (frozen, image):
        return _upload_validated_screenshot(
            app_id=app_id, platform=platform, locale=locale, display_type=display_type,
            file_name=file_name, source=frozen, image=image,
        )


def _upload_validated_screenshot(
    *, app_id: str, platform: str, locale: str, display_type: str, file_name: str,
    source: BinarySource, image: dict[str, Any],
) -> dict[str, Any]:
    version_localization_id = _resolve_version_localization_id(
        app_id, platform, locale, require_editable=True
    )
    client = context.get_asc_client()

    existing_sets = client.list_screenshot_sets(version_localization_id)
    matching = next((s for s in existing_sets if s.display_type == display_type), None)
    if matching is not None and len(matching.screenshot_ids) >= MAX_SCREENSHOTS_PER_SET:
        raise validation_error(
            "Apple allows at most 10 screenshots per device size; delete one before uploading another",
            field_name="display_type",
        )
    screenshot_set_id = matching.id if matching else client.create_screenshot_set(
        version_localization_id, display_type=display_type
    )

    reservation = client.reserve_screenshot(screenshot_set_id, file_name=file_name, file_size=source.size)
    screenshot_id = _require_screenshot_id(reservation)
    operations = (reservation.get("attributes") or {}).get("uploadOperations") or []
    try:
        upload_operations(source, operations, timeout=120.0)
        client.commit_screenshot(screenshot_id, checksum=source.checksum)
    except ASOgenicError:
        try:
            client.delete_screenshot(screenshot_id)
        except ASOgenicError:
            pass
        raise

    delivery: dict[str, Any] = {"state": None, "errors": [], "warnings": []}
    delivery_error = None
    try:
        for attempt in range(_DELIVERY_POLL_ATTEMPTS):
            delivery = client.get_screenshot_delivery_state(screenshot_id)
            if delivery.get("state") in ("COMPLETE", "FAILED"):
                break
            if attempt < _DELIVERY_POLL_ATTEMPTS - 1:
                time.sleep(_DELIVERY_POLL_INTERVAL_S)
    except Exception:  # noqa: BLE001 - the upload was committed; retain its identity
        delivery = {"state": None, "errors": [], "warnings": []}
        delivery_error = "Apple delivery state could not be verified; inspect this screenshot ID before retrying."

    result = {
        "screenshot_set_id": screenshot_set_id, "screenshot_id": screenshot_id, "display_type": display_type,
        "locale": locale, "file_name": file_name, "asset_delivery_state": delivery.get("state"), "image": image,
        "ordering_verified": False,
    }
    if delivery_error:
        result["delivery_verification_error"] = delivery_error
    if delivery.get("state") == "FAILED":
        raise asc_state_error(
            f"screenshot upload was accepted but Apple's asset pipeline rejected the image: "
            f"{delivery.get('errors')} (screenshot_id={screenshot_id})",
            code="STATE_ERROR",
            detail={"screenshot_id": screenshot_id, **delivery},
        )
    try:
        observed = next((group for group in client.list_screenshot_sets(version_localization_id)
                         if group.id == screenshot_set_id and group.display_type == display_type), None)
        if observed is not None:
            result["ordered_screenshot_ids"] = observed.screenshot_ids
            if observed.screenshot_ids.count(screenshot_id) == 1:
                result["position"] = observed.screenshot_ids.index(screenshot_id) + 1
                result["ordering_verified"] = True
    except Exception:  # noqa: BLE001 - preserve the uploaded ID even for malformed read-back
        result["ordering_verification_error"] = "Screenshot ordering could not be verified; inspect this screenshot ID before retrying."
    if delivery_error:
        result["note"] = "The delivery state is unknown; check asogenic_get_screenshot_status(screenshot_id) before retrying or submitting."
    elif delivery.get("state") not in ("COMPLETE",):
        result["note"] = (
            "Apple has not reported completion; poll asogenic_get_screenshot_status(screenshot_id) "
            "before submitting for review."
        )
    return result


def get_screenshot_status(*, screenshot_id: str) -> dict[str, Any]:
    """Current Apple-side asset processing state for one uploaded screenshot — state
    (COMPLETE/FAILED/IN_PROGRESS/...), plus any errors/warnings Apple attached. Confirmed live
    this is necessary: a screenshot can commit successfully through asogenic_upload_screenshot
    and still be permanently rejected afterward (e.g. an alpha channel), invisible until a much
    later submission attempt surfaces it as unrelated-looking ASC error detail."""
    client = context.get_asc_client()
    return client.get_screenshot_delivery_state(screenshot_id)


def delete_screenshot(*, screenshot_id: str) -> dict[str, Any]:
    client = context.get_asc_client()
    client.delete_screenshot(screenshot_id)
    return {"deleted": True}


def reorder_screenshots(*, screenshot_set_id: str, screenshot_ids: list[str]) -> dict[str, Any]:
    if not screenshot_ids or len(screenshot_ids) > MAX_SCREENSHOTS_PER_SET:
        raise validation_error(
            "screenshot_ids must contain one to ten screenshot ids", field_name="screenshot_ids"
        )
    if len(set(screenshot_ids)) != len(screenshot_ids):
        raise validation_error("screenshot_ids must be unique", field_name="screenshot_ids")
    client = context.get_asc_client()
    path = f"/v1/appScreenshotSets/{screenshot_set_id}/relationships/appScreenshots"
    before = client.list_resource(path, params={})
    before_ids = [item.get("id") for item in before if item.get("type") == "appScreenshots"]
    if len(before_ids) != len(before) or len(before_ids) != len(set(before_ids)) or set(before_ids) != set(screenshot_ids):
        raise validation_error("reorder requires exactly the current screenshot IDs; refresh the manifest first", field_name="screenshot_ids")
    client.replace_relationship(path, data=[{"type": "appScreenshots", "id": value} for value in screenshot_ids])
    try:
        after = client.list_resource(path, params={})
        after_ids = [item.get("id") for item in after if item.get("type") == "appScreenshots"]
        verified = len(after_ids) == len(after) and after_ids == screenshot_ids
        return {"reordered": True, "verified": verified, "screenshot_set_id": screenshot_set_id,
                "screenshot_ids": after_ids, "expected_screenshot_ids": screenshot_ids,
                "note": "Read-back is not atomic with the write; concurrent edits can still occur."}
    except Exception as exc:  # noqa: BLE001 - the write may have landed despite read-back failure
        return {"reordered": True, "verified": False, "screenshot_set_id": screenshot_set_id,
                "expected_screenshot_ids": screenshot_ids, "verification_error": str(exc) if isinstance(exc, ASOgenicError)
                else "could not read the screenshot order from App Store Connect"}

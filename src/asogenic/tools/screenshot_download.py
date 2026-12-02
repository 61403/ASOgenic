"""Download an Apple-processed screenshot after verifying its app and localization."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError

from asogenic import context
from asogenic.errors import ASOgenicError, asc_state_error, validation_error
from asogenic.tools.screenshots import _resolve_version_localization_id
from asogenic.tools.visual_verify import _parent_issue

_ID = re.compile(r"[A-Za-z0-9_-]{1,255}\Z")
_INLINE_LIMIT = 2 * 1024 * 1024
_LOCAL_LIMIT = 32 * 1024 * 1024
_MAX_PIXELS = 50_000_000


def _resource_id(value: str | None, field: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise validation_error("invalid resource identifier", field_name=field)


def _image_url(asset: Any) -> tuple[str, int, int]:
    if not isinstance(asset, dict):
        raise asc_state_error("Apple has not provided a processed image", code="IMAGE_NOT_READY")
    width, height, template = asset.get("width"), asset.get("height"), asset.get("templateUrl")
    if (isinstance(width, bool) or not isinstance(width, int) or isinstance(height, bool) or
        not isinstance(height, int) or not 1 <= width <= 10000 or not 1 <= height <= 10000 or
        width * height > _MAX_PIXELS or not isinstance(template, str) or len(template) > 4096):
        raise asc_state_error("Apple returned invalid image metadata", code="MALFORMED_RESPONSE")
    if any(template.count(placeholder) != 1 for placeholder in ("{w}", "{h}", "{f}")):
        raise asc_state_error("Apple returned an invalid image template", code="MALFORMED_RESPONSE")
    url = template.replace("{w}", str(width)).replace("{h}", str(height)).replace("{f}", "png")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise asc_state_error("Apple returned an invalid image template", code="MALFORMED_RESPONSE") from None
    if (parsed.scheme != "https" or not host or not host.endswith(".mzstatic.com") or port not in (None, 443)
        or parsed.username or parsed.password or parsed.fragment or "{" in url or "}" in url):
        raise asc_state_error("Apple returned an unsafe image URL", code="UNSAFE_DOWNLOAD_URL")
    return url, width, height


def _open_image(url: str) -> Any:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    return opener.open(urllib.request.Request(url, headers={"Accept-Encoding": "identity"}), timeout=60)


def download_screenshot(*, app_id: str, platform: str, locale: str, screenshot_id: str | None = None,
                        asset_id: str | None = None, output_path: str | None = None,
                        surface: dict[str, Any] | None = None) -> dict[str, Any]:
    """Retrieve a rendered image, not the original file that was uploaded to Apple."""
    if (screenshot_id is None) == (asset_id is None):
        raise validation_error("provide exactly one screenshot_id or asset_id", field_name="screenshot_id")
    identifier = screenshot_id if screenshot_id is not None else asset_id
    _resource_id(identifier, "screenshot_id" if screenshot_id is not None else "asset_id")
    if output_path is not None and not context.get_runtime().allows_local_files:
        raise validation_error("output_path is available only in local stdio mode", field_name="output_path")
    if output_path is not None and (not isinstance(output_path, str) or not output_path.strip()):
        raise validation_error("output_path must be a non-empty path", field_name="output_path")
    destination = Path(output_path).expanduser() if output_path is not None else None
    if destination is not None and (not destination.name or not destination.parent.is_dir()):
        raise validation_error("output parent directory does not exist", field_name="output_path")
    client = context.get_asc_client()
    if surface is None:
        localization_type = "appStoreVersionLocalizations"
        localization_id = _resolve_version_localization_id(app_id, platform, locale)
        _resource_id(localization_id, "localization_id")
    else:
        if screenshot_id is not None or not isinstance(surface, dict):
            raise validation_error("non-default surfaces require an Asset Library asset_id", field_name="surface")
        surface_type = surface.get("localization_type")
        fields = {
            "appCustomProductPageLocalizations": {"localization_type", "localization_id", "custom_page_id", "custom_page_version_id"},
            "appStoreVersionExperimentTreatmentLocalizations": {"localization_type", "localization_id", "experiment_id", "treatment_id"},
        }
        if not isinstance(surface_type, str) or surface_type not in fields or set(surface) != fields[surface_type]:
            raise validation_error("surface must contain the exact custom page or experiment parent IDs", field_name="surface")
        localization_type = surface_type
        for key in fields[localization_type] - {"localization_type"}:
            _resource_id(surface[key], key)
        localization_id = surface["localization_id"]
        resolved = client.resolve_app(app_id, platform=platform)
        entry = {**surface, "locale": locale}
        issue = _parent_issue(client, resolved, {"bundle_id": app_id, "platform": platform}, entry, {}, {})
        if issue is not None:
            raise asc_state_error("could not verify the selected surface belongs to this app and locale",
                                  code="SURFACE_UNVERIFIED", detail=issue)
    if screenshot_id is not None:
        sets = client.list_screenshot_sets(localization_id)
        if not any(screenshot_id in group.screenshot_ids for group in sets):
            raise asc_state_error("screenshot is not associated with the selected app and locale", code="NOT_FOUND")
        resource_type = "appScreenshots"
    else:
        placements = client.list_resource(f"/v1/{localization_type}/{localization_id}/placements",
                                          params={"filter[placementType]": "APP_SCREENSHOT", "include": "image"})
        def matches(row: Any) -> bool:
            if not isinstance(row, dict) or row.get("type") != "appAssetLibraryPlacements":
                return False
            attrs, relationships = row.get("attributes"), row.get("relationships")
            if not isinstance(attrs, dict) or attrs.get("placementType") != "APP_SCREENSHOT" or not isinstance(relationships, dict):
                return False
            image = relationships.get("image")
            ref = image.get("data") if isinstance(image, dict) else None
            return isinstance(ref, dict) and ref.get("type") == "appAssetLibraryImages" and ref.get("id") == asset_id
        if not any(matches(row) for row in placements):
            raise asc_state_error("asset is not placed as a screenshot for the selected app and locale", code="NOT_FOUND")
        resource_type = "appAssetLibraryImages"
    record = client.get_resource(f"/v1/{resource_type}/{identifier}").get("data")
    if (not isinstance(record, dict) or record.get("type") != resource_type or record.get("id") != identifier or
        not isinstance(record.get("attributes"), dict)):
        raise asc_state_error("Apple returned malformed screenshot details", code="MALFORMED_RESPONSE")
    url, width, height = _image_url(record["attributes"].get("imageAsset"))
    limit = _LOCAL_LIMIT if destination is not None else _INLINE_LIMIT
    with tempfile.TemporaryFile(mode="w+b") as downloaded:
        digest = hashlib.sha256()
        size = 0
        try:
            with _open_image(url) as response:
                if getattr(response, "status", None) != 200:
                    raise asc_state_error("Apple image download failed", code="IMAGE_DOWNLOAD_FAILED")
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise validation_error("image exceeds the download limit for this output mode", field_name="output_path")
                    digest.update(chunk)
                    downloaded.write(chunk)
        except ASOgenicError:
            raise
        except Exception:  # noqa: BLE001 - do not expose provider URLs through network errors
            raise asc_state_error("Apple image download failed", code="IMAGE_DOWNLOAD_FAILED") from None
        downloaded.seek(0)
        try:
            with Image.open(downloaded) as image:
                if image.format != "PNG" or image.size != (width, height):
                    raise asc_state_error("downloaded image does not match Apple metadata", code="IMAGE_INTEGRITY_ERROR")
                image.load()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            raise asc_state_error("downloaded image is malformed", code="IMAGE_INTEGRITY_ERROR") from None
        downloaded.seek(0)
        result: dict[str, Any] = {"app_id": app_id, "platform": platform, "locale": locale,
            "screenshot_id": screenshot_id, "asset_id": asset_id, "source": "app_store_connect_processed_image",
            "surface": surface,
            "format": "png", "width": width, "height": height, "bytes": size, "sha256": digest.hexdigest(),
            "note": "Apple renders this image from a template; it is not guaranteed to match the original uploaded file."}
        if destination is None:
            result["data_base64"] = base64.b64encode(downloaded.read()).decode("ascii")
        else:
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(mode="w+b", prefix=".asogenic-screenshot-", dir=destination.parent,
                                                 delete=False) as temporary:
                    temp_name = temporary.name
                    while chunk := downloaded.read(1024 * 1024):
                        temporary.write(chunk)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.link(temp_name, destination)
                result["output_path"] = str(destination)
            except FileExistsError:
                raise validation_error("output_path already exists; choose a new file", field_name="output_path") from None
            except OSError:
                raise asc_state_error("could not safely save the image locally", code="IMAGE_SAVE_FAILED") from None
            finally:
                if temp_name is not None:
                    Path(temp_name).unlink(missing_ok=True)
    return result

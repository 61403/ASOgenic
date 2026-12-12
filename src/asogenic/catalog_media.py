"""Public-safe Custom Product Pages, media, screenshots, and optimization tools.

The runtime checks in the shared media I/O layer allow filesystem paths only when
LocalRuntime advertises that capability. This catalog contains no hosted administration.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from asogenic.logging_config import log_tool_call
from asogenic.tools import (
    image_validation,
    media_specs,
    previews,
    product_pages,
    screenshot_download,
    screenshots,
    visual_apply,
    visual_batch,
    visual_plan,
    visual_upload_batch,
    visual_verify,
)

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False}


def register_media_catalog(server: FastMCP) -> None:
    """Register product pages, reusable media, previews, PPO, and screenshot tools."""

    # --- Product pages, Asset Library, and Product Page Optimization -----------------------------

    @server.tool(name="asogenic_list_custom_product_pages", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_custom_product_pages")
    def asogenic_list_custom_product_pages(app_id: str) -> dict[str, Any]:
        """List an app's Custom Product Pages, including their stable URLs and visibility."""
        return product_pages.list_custom_product_pages(app_id=app_id)

    @server.tool(
        name="asogenic_create_custom_product_page",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_custom_product_page")
    def asogenic_create_custom_product_page(
        app_id: str,
        name: str,
        template_version_id: str | None = None,
        locale: str = "en-US",
        promotional_text: str = "",
    ) -> dict[str, Any]:
        """Create a Custom Product Page. Apple permits up to 70 pages per app; submit its version
        for review before the page is visible. Optionally copy an existing app-store version by id."""
        return product_pages.create_custom_product_page(
            app_id=app_id,
            name=name,
            template_version_id=template_version_id,
            locale=locale,
            promotional_text=promotional_text,
        )

    @server.tool(
        name="asogenic_update_custom_product_page",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_update_custom_product_page")
    def asogenic_update_custom_product_page(
        page_id: str, visible: bool | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """Update a custom page's reference name or visibility. Visibility changes do not alter its URL."""
        return product_pages.update_custom_product_page(page_id=page_id, visible=visible, name=name)

    @server.tool(
        name="asogenic_delete_custom_product_page",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_custom_product_page")
    def asogenic_delete_custom_product_page(page_id: str) -> dict[str, Any]:
        """Permanently delete a Custom Product Page. Customers using its URL fall back to the default page."""
        return product_pages.delete_custom_product_page(page_id=page_id)

    @server.tool(
        name="asogenic_create_custom_product_page_version",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_custom_product_page_version")
    def asogenic_create_custom_product_page_version(
        page_id: str, deep_link: str | None = None
    ) -> dict[str, Any]:
        """Create a draft version for a custom page, optionally with an iOS 18+ deep link."""
        return product_pages.create_custom_product_page_version(
            page_id=page_id, deep_link=deep_link
        )

    @server.tool(name="asogenic_list_custom_product_page_localizations", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_custom_product_page_localizations")
    def asogenic_list_custom_product_page_localizations(version_id: str) -> dict[str, Any]:
        return product_pages.list_custom_product_page_localizations(version_id=version_id)

    @server.tool(
        name="asogenic_create_custom_product_page_localization",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_custom_product_page_localization")
    def asogenic_create_custom_product_page_localization(
        version_id: str, locale: str, promotional_text: str = ""
    ) -> dict[str, Any]:
        return product_pages.create_custom_product_page_localization(
            version_id=version_id, locale=locale, promotional_text=promotional_text
        )

    @server.tool(
        name="asogenic_update_custom_product_page_localization",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_update_custom_product_page_localization")
    def asogenic_update_custom_product_page_localization(
        localization_id: str, promotional_text: str
    ) -> dict[str, Any]:
        return product_pages.update_custom_product_page_localization(
            localization_id=localization_id, promotional_text=promotional_text
        )

    @server.tool(
        name="asogenic_delete_custom_product_page_localization",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_custom_product_page_localization")
    def asogenic_delete_custom_product_page_localization(localization_id: str) -> dict[str, Any]:
        return product_pages.delete_custom_product_page_localization(
            localization_id=localization_id
        )

    @server.tool(name="asogenic_list_custom_product_page_keywords", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_custom_product_page_keywords")
    def asogenic_list_custom_product_page_keywords(localization_id: str) -> dict[str, Any]:
        return product_pages.list_custom_page_keywords(localization_id=localization_id)

    @server.tool(
        name="asogenic_set_custom_product_page_keywords",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_set_custom_product_page_keywords")
    def asogenic_set_custom_product_page_keywords(
        localization_id: str, keyword_ids: list[str]
    ) -> dict[str, Any]:
        return product_pages.set_custom_page_keywords(
            localization_id=localization_id, keyword_ids=keyword_ids
        )

    @server.tool(
        name="asogenic_remove_custom_product_page_keywords",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_remove_custom_product_page_keywords")
    def asogenic_remove_custom_product_page_keywords(
        localization_id: str, keyword_ids: list[str]
    ) -> dict[str, Any]:
        return product_pages.remove_custom_page_keywords(
            localization_id=localization_id, keyword_ids=keyword_ids
        )

    @server.tool(name="asogenic_get_asset_library", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_asset_library")
    def asogenic_get_asset_library(app_id: str) -> dict[str, Any]:
        """Return the stable Asset Library resource for an app."""
        return product_pages.list_asset_library(app_id=app_id)

    @server.tool(name="asogenic_list_asset_library_assets", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_asset_library_assets")
    def asogenic_list_asset_library_assets(
        library_id: str,
        kind: str = "image",
        category: str | None = None,
        state: str | None = None,
        spec_id: str | None = None,
    ) -> dict[str, Any]:
        """List reusable Asset Library images or videos. Use Apple's ref-data tool to discover
        exact dimensions and the new IPHONE_DUO-compatible specifications instead of hard-coding sizes."""
        return product_pages.list_asset_library_assets(
            library_id=library_id, kind=kind, category=category, state=state, spec_id=spec_id
        )

    @server.tool(name="asogenic_get_asset_library_reference_data", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_asset_library_reference_data")
    def asogenic_get_asset_library_reference_data() -> dict[str, Any]:
        """Return Apple's current Asset Library specs, placements, and size mappings."""
        return product_pages.get_asset_library_reference_data()

    @server.tool(name="asogenic_get_media_specs", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_media_specs")
    def asogenic_get_media_specs() -> dict[str, Any]:
        """Return Apple's current Asset Library media reference data and ASOgenic's stable media
        capability envelope. Call this before selecting a device size, preview type, or creative slot;
        Apple can add identifiers after this server is released."""
        return media_specs.get_media_specs()

    @server.tool(
        name="asogenic_upload_asset_library_asset",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_upload_asset_library_asset")
    def asogenic_upload_asset_library_asset(
        library_id: str,
        kind: str,
        category: str,
        file_name: str,
        asset_base64: str | None = None,
        asset_path: str | None = None,
        reference_name: str | None = None,
        expected_sha256: str | None = None,
        staged_upload_id: str | None = None,
    ) -> dict[str, Any]:
        """Reserve, stream, commit, and verify an Asset Library image or video.

        Provide exactly one of ``asset_base64``, ``asset_path``, or ``staged_upload_id``. Local paths are useful for large
        videos in stdio/local deployments. Hosted callers cannot access their own filesystem: use
        Base64 only for media within the request limit, or run the local stdio server. The hosted
        HTTP body limit is 20 MiB, including JSON and Base64 overhead; raw files must be smaller
        than about 15 MiB. Use the staged-upload tools for larger hosted PNG/JPEG files, or
        local stdio. Image uploads support expected_sha256 to
        require exactly the previously inspected file.
        """
        return product_pages.upload_asset_library_asset(
            library_id=library_id,
            kind=kind,
            category=category,
            file_name=file_name,
            asset_base64=asset_base64,
            asset_path=asset_path,
            reference_name=reference_name,
            expected_sha256=expected_sha256,
            staged_upload_id=staged_upload_id,
        )

    @server.tool(
        name="asogenic_update_asset_library_asset",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_update_asset_library_asset")
    def asogenic_update_asset_library_asset(
        kind: str,
        asset_id: str,
        reference_name: str | None = None,
        archived: bool | None = None,
        poster_frame_time_code: str | None = None,
    ) -> dict[str, Any]:
        return product_pages.update_asset_library_asset(
            kind=kind,
            asset_id=asset_id,
            reference_name=reference_name,
            archived=archived,
            poster_frame_time_code=poster_frame_time_code,
        )

    @server.tool(name="asogenic_get_asset_library_asset_status", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_asset_library_asset_status")
    def asogenic_get_asset_library_asset_status(kind: str, asset_id: str) -> dict[str, Any]:
        """Read Apple processing, review, specification, and submission state for one library asset."""
        return product_pages.get_asset_library_asset_status(kind=kind, asset_id=asset_id)

    @server.tool(
        name="asogenic_delete_asset_library_asset",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_asset_library_asset")
    def asogenic_delete_asset_library_asset(kind: str, asset_id: str) -> dict[str, Any]:
        """Delete a prepared-for-submission Asset Library asset; archive it instead once submitted."""
        return product_pages.delete_asset_library_asset(kind=kind, asset_id=asset_id)

    @server.tool(name="asogenic_list_asset_library_placements", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_asset_library_placements")
    def asogenic_list_asset_library_placements(
        localization_id: str, localization_type: str = "appStoreVersionLocalizations"
    ) -> dict[str, Any]:
        return product_pages.list_placements(
            localization_id=localization_id, localization_type=localization_type
        )

    @server.tool(
        name="asogenic_create_asset_library_placement",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_asset_library_placement")
    def asogenic_create_asset_library_placement(
        asset_id: str,
        asset_kind: str,
        placement_type: str,
        placement_group: str,
        localization_id: str,
        localization_type: str = "appStoreVersionLocalizations",
    ) -> dict[str, Any]:
        """Create one placement. Parallel creation does not guarantee the desired display order.

        List placements after creation, reorder the complete placement group using
        asogenic_reorder_asset_library_placements, then read it back to verify the order.
        """
        return product_pages.create_placement(
            asset_id=asset_id,
            asset_kind=asset_kind,
            placement_type=placement_type,
            placement_group=placement_group,
            localization_id=localization_id,
            localization_type=localization_type,
        )

    @server.tool(
        name="asogenic_delete_asset_library_placement",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_asset_library_placement")
    def asogenic_delete_asset_library_placement(placement_id: str) -> dict[str, Any]:
        return product_pages.delete_placement(placement_id=placement_id)

    @server.tool(
        name="asogenic_reorder_asset_library_placements",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_reorder_asset_library_placements")
    def asogenic_reorder_asset_library_placements(
        localization_id: str,
        placement_group: str,
        placement_ids: list[str],
        localization_type: str = "appStoreVersionLocalizations",
    ) -> dict[str, Any]:
        """Replace one Asset Library placement group's order, including PPO treatment targets."""
        return product_pages.reorder_placements(
            localization_id=localization_id,
            placement_group=placement_group,
            placement_ids=placement_ids,
            localization_type=localization_type,
        )

    @server.tool(name="asogenic_list_app_previews", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_app_previews")
    def asogenic_list_app_previews(app_id: str, platform: str, locale: str) -> dict[str, Any]:
        """List app preview sets and ordered preview ids for a version localization."""
        return previews.list_previews(app_id=app_id, platform=platform, locale=locale)

    @server.tool(
        name="asogenic_upload_app_preview",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_upload_app_preview")
    def asogenic_upload_app_preview(
        app_id: str,
        platform: str,
        locale: str,
        preview_type: str,
        file_name: str,
        preview_base64: str | None = None,
        preview_path: str | None = None,
        poster_frame_time_code: str | None = None,
    ) -> dict[str, Any]:
        """Upload an App Store preview video from exactly one Base64 value or local file path.
        Local paths allow large videos without embedding them in an MCP JSON request. They work
        only in stdio/local deployments; hosted callers must use Base64 within the request limit.
        A hosted staged-upload session is not available yet."""
        return previews.upload_preview(
            app_id=app_id,
            platform=platform,
            locale=locale,
            preview_type=preview_type,
            file_name=file_name,
            preview_base64=preview_base64,
            preview_path=preview_path,
            poster_frame_time_code=poster_frame_time_code,
        )

    @server.tool(name="asogenic_get_app_preview_status", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_app_preview_status")
    def asogenic_get_app_preview_status(preview_id: str) -> dict[str, Any]:
        return previews.get_preview_status(preview_id=preview_id)

    @server.tool(
        name="asogenic_set_app_preview_poster_frame",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_set_app_preview_poster_frame")
    def asogenic_set_app_preview_poster_frame(
        preview_id: str, poster_frame_time_code: str
    ) -> dict[str, Any]:
        return previews.set_preview_poster_frame(
            preview_id=preview_id, poster_frame_time_code=poster_frame_time_code
        )

    @server.tool(
        name="asogenic_reorder_app_previews",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_reorder_app_previews")
    def asogenic_reorder_app_previews(
        preview_set_id: str, preview_ids: list[str]
    ) -> dict[str, Any]:
        return previews.reorder_previews(preview_set_id=preview_set_id, preview_ids=preview_ids)

    @server.tool(
        name="asogenic_delete_app_preview",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_app_preview")
    def asogenic_delete_app_preview(preview_id: str) -> dict[str, Any]:
        return previews.delete_preview(preview_id=preview_id)

    @server.tool(name="asogenic_list_product_page_optimization_tests", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_product_page_optimization_tests")
    def asogenic_list_product_page_optimization_tests(
        app_id: str, state: str | None = None
    ) -> dict[str, Any]:
        """List v2 Product Page Optimization tests and their treatments."""
        return product_pages.list_optimization_tests(app_id=app_id, state=state)

    @server.tool(
        name="asogenic_create_product_page_optimization_test",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_product_page_optimization_test")
    def asogenic_create_product_page_optimization_test(
        app_id: str, name: str, platform: str, traffic_proportion: int = 25
    ) -> dict[str, Any]:
        """Create a v2 PPO test for an app. Apple shows treatments to a defined random user group;
        custom pages are not eligible."""
        return product_pages.create_optimization_test(
            app_id=app_id, name=name, platform=platform, traffic_proportion=traffic_proportion
        )

    @server.tool(
        name="asogenic_update_product_page_optimization_test",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_update_product_page_optimization_test")
    def asogenic_update_product_page_optimization_test(
        test_id: str, started: bool | None = None, traffic_proportion: int | None = None
    ) -> dict[str, Any]:
        return product_pages.update_optimization_test(
            test_id=test_id, started=started, traffic_proportion=traffic_proportion
        )

    @server.tool(name="asogenic_list_product_page_optimization_treatments", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_product_page_optimization_treatments")
    def asogenic_list_product_page_optimization_treatments(test_id: str) -> dict[str, Any]:
        """List the treatments for one PPO test, including their localized treatment metadata."""
        return product_pages.list_optimization_treatments(test_id=test_id)

    @server.tool(
        name="asogenic_create_product_page_optimization_treatment",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_create_product_page_optimization_treatment")
    def asogenic_create_product_page_optimization_treatment(test_id: str, name: str) -> dict[str, Any]:
        """Create a treatment in a v2 PPO test. List treatments before retrying an uncertain result."""
        return product_pages.create_optimization_treatment(test_id=test_id, name=name)

    @server.tool(name="asogenic_list_ppo_treatment_localizations", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_ppo_treatment_localizations")
    def asogenic_list_ppo_treatment_localizations(
        treatment_id: str, locale: str | None = None
    ) -> dict[str, Any]:
        """List localized targets for one PPO treatment, optionally filtered by locale."""
        return product_pages.list_treatment_localizations(treatment_id=treatment_id, locale=locale)

    @server.tool(
        name="asogenic_create_ppo_treatment_localization",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_create_ppo_treatment_localization")
    def asogenic_create_ppo_treatment_localization(
        treatment_id: str, locale: str
    ) -> dict[str, Any]:
        """Create or return a PPO treatment localization for a locale."""
        return product_pages.create_treatment_localization(treatment_id=treatment_id, locale=locale)

    @server.tool(
        name="asogenic_upload_ppo_treatment_asset",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    )
    @log_tool_call("asogenic_upload_ppo_treatment_asset")
    def asogenic_upload_ppo_treatment_asset(
        treatment_id: str,
        locale: str,
        library_id: str,
        kind: str,
        category: str,
        file_name: str,
        placement_type: str,
        placement_group: str,
        asset_base64: str | None = None,
        asset_path: str | None = None,
        reference_name: str | None = None,
        replace_placement_id: str | None = None,
        expected_sha256: str | None = None,
        staged_upload_id: str | None = None,
    ) -> dict[str, Any]:
        """Upload an Asset Library image/video and place it on exactly one PPO treatment locale.

        ``asset_path`` is available only in stdio/local deployments. Hosted callers must use
        Base64 within the request limit or a finalized staged-upload for PNG/JPEG files.

        Set ``replace_placement_id`` to replace an existing treatment placement. After the new
        asset is uploaded and confirmed ready, the old placement is deleted before the new one
        is created; a later failure can leave the old slot empty. The default product-page
        localization is never targeted.
        """
        return product_pages.upload_ppo_treatment_asset(
            treatment_id=treatment_id,
            locale=locale,
            library_id=library_id,
            kind=kind,
            category=category,
            file_name=file_name,
            placement_type=placement_type,
            placement_group=placement_group,
            asset_base64=asset_base64,
            asset_path=asset_path,
            reference_name=reference_name,
            replace_placement_id=replace_placement_id,
            expected_sha256=expected_sha256,
            staged_upload_id=staged_upload_id,
        )

    @server.tool(name="asogenic_plan_visual_assets", annotations=_READ_ONLY)
    @log_tool_call("asogenic_plan_visual_assets")
    def asogenic_plan_visual_assets(manifest: dict[str, Any]) -> dict[str, Any]:
        """Inspect image bytes and compare each target type/group with live Apple Asset Library
        reference specifications. Includes hashes, dimensions and issues; requires human visual and
        source review. Does not upload, assign, approve or verify placement. Local paths are stdio-only."""
        return visual_plan.plan_visual_assets(manifest=manifest)

    @server.tool(name="asogenic_verify_visual_assignments", annotations=_READ_ONLY)
    @log_tool_call("asogenic_verify_visual_assignments")
    def asogenic_verify_visual_assignments(manifest: dict[str, Any]) -> dict[str, Any]:
        """Read Apple placements and image assets for each complete manifest group and compare
        asset IDs, order, processing state, specifications and dimensions. App, parent and locale
        are checked through Apple relationships when the necessary parent IDs are provided.
        The original SHA-256 and visual quality cannot be independently verified by this call."""
        return visual_verify.verify_visual_assignments(manifest=manifest)

    @server.tool(name="asogenic_inspect_image", annotations=_READ_ONLY)
    @log_tool_call("asogenic_inspect_image")
    def asogenic_inspect_image(
        file_name: str, image_base64: str | None = None, image_path: str | None = None,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Decode a PNG or JPEG and return dimensions, format and SHA-256. Reject corrupt,
        animated, transparent or mismatched files. This does not verify slot specifications,
        source authenticity, visual quality, or Apple processing. Paths are local-only."""
        return image_validation.inspect_image(
            file_name=file_name, image_base64=image_base64, image_path=image_path,
            expected_sha256=expected_sha256,
        )

    @server.tool(name="asogenic_preview_screenshot_contact_sheet", annotations=_READ_ONLY)
    @log_tool_call("asogenic_preview_screenshot_contact_sheet")
    def asogenic_preview_screenshot_contact_sheet(images: list[dict[str, Any]]) -> dict[str, Any]:
        """Create a numbered JPEG contact sheet without uploading or changing App Store Connect.
        Supply one to ten image_base64, local image_path, or hosted staged_upload_id sources;
        each item needs file_name and may provide sha256. The response includes image_base64,
        source dimensions and hashes. Supply placement_group to compare against current Apple Asset
        Library specs; legacy display-type mapping and placement identity need separate verification."""
        return screenshots.preview_screenshot_contact_sheet(images=images)

    @server.tool(name="asogenic_get_screenshot_manifest", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_screenshot_manifest")
    def asogenic_get_screenshot_manifest(app_id: str, platform: str, locale: str) -> dict[str, Any]:
        """Read ordered legacy screenshot sets with locale, display type, position, filename,
        Apple source checksum, processed dimensions, delivery state and thumbnail URL. Duplicate
        checksums are flagged; Apple processed images do not prove the original SHA-256."""
        return screenshots.get_screenshot_manifest(app_id=app_id, platform=platform, locale=locale)

    @server.tool(name="asogenic_list_screenshots", annotations=_READ_ONLY)
    @log_tool_call("asogenic_list_screenshots")
    def asogenic_list_screenshots(app_id: str, platform: str, locale: str) -> dict[str, Any]:
        """Screenshot sets and screenshot ids currently on this locale's app store version — check
        this to see which device sizes already have a screenshot before uploading more.

        Returns `{"screenshot_sets": [{id, display_type, screenshot_ids}, ...]}` — one set per
        device-size (`display_type`, e.g. `"APP_IPHONE_67"`) that has at least one screenshot for
        this locale. This doesn't tell you whether Apple's asset pipeline actually accepted each
        screenshot — use asogenic_get_screenshot_status per id, or re-check
        asogenic_upload_screenshot's own `asset_delivery_state` at upload time."""
        return screenshots.list_screenshots(app_id=app_id, platform=platform, locale=locale)

    @server.tool(name="asogenic_download_screenshot", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_download_screenshot")
    def asogenic_download_screenshot(app_id: str, platform: str, locale: str,
                                     screenshot_id: str | None = None, asset_id: str | None = None,
                                     output_path: str | None = None,
                                     surface: dict[str, Any] | None = None) -> dict[str, Any]:
        """Download Apple's processed PNG for one legacy screenshot ID or placed Asset Library
        image ID, after checking app and locale membership. For a custom page pass surface with
        localization_type, localization_id, custom_page_id and custom_page_version_id; for a
        treatment pass localization_type, localization_id, experiment_id and treatment_id.
        The rendered bytes may differ from the
        original upload. Returns base64 up to 2 MiB or saves a new file up to 32 MiB in local stdio;
        it never overwrites an existing file."""
        return screenshot_download.download_screenshot(app_id=app_id, platform=platform, locale=locale,
            screenshot_id=screenshot_id, asset_id=asset_id, output_path=output_path, surface=surface)

    @server.tool(name="asogenic_prepare_visual_batch", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_prepare_visual_batch")
    def asogenic_prepare_visual_batch(app_id: str, platform: str, targets: list[dict[str, Any]],
                                      confirm: bool, retention_days: int = 90) -> dict[str, Any]:
        """Save a reviewable screenshot placement batch baseline without changing Apple. Each
        target specifies localization_type, localization_id, locale, placement_group and ordered
        asset_ids, plus custom-page or treatment parent IDs where needed. Confirms app and locale
        ownership, library membership, asset readiness, and Apple's current specs and group limit.
        Returns exact removals and additions; preparing does not approve or apply those changes."""
        return visual_batch.prepare_visual_batch(app_id=app_id, platform=platform, targets=targets,
                                                 confirm=confirm, retention_days=retention_days)

    @server.tool(name="asogenic_apply_visual_batch", annotations={"readOnlyHint": False, "destructiveHint": True})
    @log_tool_call("asogenic_apply_visual_batch")
    def asogenic_apply_visual_batch(plan_id: str, confirm: bool) -> dict[str, Any]:
        """Advance one step of a reviewed saved visual batch after explicit confirmation. The
        plan may remove screenshot placements, create placements, and reorder entire groups while
        preserving other media. Repeat until status is complete. A durable pending action prevents
        blind retries when an Apple response is uncertain; read-back may reconcile it later."""
        return visual_apply.advance_visual_batch(plan_id=plan_id, confirm=confirm)

    @server.tool(name="asogenic_resolve_visual_batch_pending", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_resolve_visual_batch_pending")
    def asogenic_resolve_visual_batch_pending(plan_id: str, confirm: bool,
                                              acknowledge_late_write: bool) -> dict[str, Any]:
        """Reconcile a pending action when Apple shows its result, or explicitly authorize a
        later retry after reviewing an unresolved request. If nothing changed, require a waiting
        period and acknowledge_late_write=true: Apple may still apply the earlier
        request after a retry. This call only updates the journal; it does not contact Apple to write."""
        return visual_apply.resolve_visual_batch_pending(plan_id=plan_id, confirm=confirm,
                                                         acknowledge_late_write=acknowledge_late_write)

    @server.tool(name="asogenic_prepare_visual_upload_batch", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_prepare_visual_upload_batch")
    def asogenic_prepare_visual_upload_batch(app_id: str, platform: str, images: list[dict[str, Any]],
                                             confirm: bool, retention_days: int = 90) -> dict[str, Any]:
        """Save a reviewable upload plan for 1–20 screenshot images. Each entry has an id,
        file_name, placement_group, and either image_base64 or a local image_path. Fully decode
        and hash each image, compare it to Apple's current screenshot specs, and save only the
        metadata and hash; the image bytes and path are not retained. This performs no Apple write."""
        return visual_upload_batch.prepare_visual_upload_batch(app_id=app_id, platform=platform, images=images,
                                                               confirm=confirm, retention_days=retention_days)

    @server.tool(name="asogenic_advance_visual_upload_batch", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_advance_visual_upload_batch")
    def asogenic_advance_visual_upload_batch(plan_id: str, confirm: bool,
                                             image_base64: str | None = None,
                                             image_path: str | None = None) -> dict[str, Any]:
        """Advance one reviewed upload plan stage: reserve, upload, commit, or verify processing.
        Supply the matching source again for reservation and upload; its SHA-256 must match the plan.
        Repeat until complete. Unknown outcomes remain pending without automatic duplicate writes;
        Apple does not independently expose the original SHA-256."""
        return visual_upload_batch.advance_visual_upload_batch(plan_id=plan_id, confirm=confirm,
                                                               image_base64=image_base64, image_path=image_path)

    @server.tool(name="asogenic_resolve_visual_upload_pending", annotations={"readOnlyHint": False, "destructiveHint": False})
    @log_tool_call("asogenic_resolve_visual_upload_pending")
    def asogenic_resolve_visual_upload_pending(plan_id: str, action: str, confirm: bool,
                                              acknowledge_late_write: bool, asset_id: str | None = None) -> dict[str, Any]:
        """After investigating an unresolved upload, record an explicit retry or attach an
        identified awaiting-upload reservation. Requires a waiting period and acknowledgement
        that Apple may still finish the earlier request. Matching filename and size cannot prove
        reservation identity. This call only updates the journal; it makes no Apple write."""
        return visual_upload_batch.resolve_visual_upload_pending(plan_id=plan_id, action=action, confirm=confirm,
            acknowledge_late_write=acknowledge_late_write, asset_id=asset_id)

    @server.tool(name="asogenic_get_screenshot_status", annotations=_READ_ONLY)
    @log_tool_call("asogenic_get_screenshot_status")
    def asogenic_get_screenshot_status(screenshot_id: str) -> dict[str, Any]:
        """Apple-side asset processing state for one uploaded screenshot. A screenshot can commit
        successfully through asogenic_upload_screenshot and still be permanently rejected afterward
        (e.g. an alpha channel Apple doesn't allow) — this is the only way to see that before a
        submission attempt discovers it. Poll this yourself if asogenic_upload_screenshot's own
        return already moved on with a non-terminal state.

        Returns `{"state": str | None, "errors": list, "warnings": list}`. `state` is one of Apple's
        own values (`"COMPLETE"`, `"FAILED"`, `"IN_PROGRESS"`, etc.) or `None` if not yet known.
        `errors` is non-empty only when `state == "FAILED"` — inspect it for the specific rejection
        reason (e.g. `IMAGE_ALPHA_NOT_ALLOWED`)."""
        return screenshots.get_screenshot_status(screenshot_id=screenshot_id)

    @server.tool(
        name="asogenic_upload_screenshot",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    )
    @log_tool_call("asogenic_upload_screenshot")
    def asogenic_upload_screenshot(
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
        """Upload one screenshot from exactly one of ``image_base64``, ``image_path``, or ``staged_upload_id``.
        ``image_path`` avoids putting large media into JSON in stdio/local deployments. Hosted
        callers must use Base64 within the request limit or the staged-upload tools for PNG/JPEG images.
        Provide expected_sha256 to require the exact inspected image. `display_type` is passed through as Apple's current device-size id;
        the server intentionally does not freeze the API's evolving enum in code.

        Returns screenshot identity, locale, filename, inspected source dimensions/hash and
        `ordering_verified` with position and observed order when Apple returns them.
        `asset_delivery_state` reflects a short bounded poll after upload (a few seconds) — check it:
        `"COMPLETE"` means Apple accepted the image; anything else and a `note` explains to poll
        asogenic_get_screenshot_status yourself, since Apple's processing can outlast this call's
        wait window. Raises immediately (not silently) if the state comes back `"FAILED"` within that
        window, with Apple's own rejection reason (e.g. `IMAGE_ALPHA_NOT_ALLOWED`) in the error."""
        return screenshots.upload_screenshot(
            app_id=app_id,
            platform=platform,
            locale=locale,
            display_type=display_type,
            file_name=file_name,
            image_base64=image_base64,
            image_path=image_path,
            expected_sha256=expected_sha256,
            staged_upload_id=staged_upload_id,
        )

    @server.tool(
        name="asogenic_delete_screenshot",
        annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    )
    @log_tool_call("asogenic_delete_screenshot")
    def asogenic_delete_screenshot(screenshot_id: str) -> dict[str, Any]:
        """Remove one uploaded screenshot by its id (from asogenic_list_screenshots) — use this to
        clear out a screenshot that failed Apple's asset pipeline (asogenic_get_screenshot_status
        shows `"FAILED"`) before re-uploading a corrected one.

        Returns `{"deleted": True}`."""
        return screenshots.delete_screenshot(screenshot_id=screenshot_id)

    @server.tool(
        name="asogenic_reorder_screenshots",
        annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    )
    @log_tool_call("asogenic_reorder_screenshots")
    def asogenic_reorder_screenshots(
        screenshot_set_id: str, screenshot_ids: list[str]
    ) -> dict[str, Any]:
        """Reorder exactly the existing screenshot IDs for one device-size set. Reads the
        current relationship before writing and reads it back afterward; inspect `verified`.
        Concurrent changes can still occur between the check and the write."""
        return screenshots.reorder_screenshots(
            screenshot_set_id=screenshot_set_id, screenshot_ids=screenshot_ids
        )

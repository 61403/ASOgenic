import base64
import io
from unittest.mock import Mock

import pytest
from PIL import Image

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools.visual_plan import plan_visual_assets


def png():
    output = io.BytesIO()
    Image.new("RGB", (10, 20)).save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode()


def reference():
    return {"data": [{"attributes": {
        "placementTypes": [{"placementTypeId": "APP_SCREENSHOT", "acceptsAssetCategories": ["APP_SCREENSHOTS_AND_PREVIEWS"], "specMappings": [
            {"placementGroupId": "PHONE", "specs": ["spec-one"]}]}],
        "imageSpecs": [{"specId": "spec-one", "dimensions": {"minWidth": 10, "maxWidth": 10,
                                                                 "minHeight": 20, "maxHeight": 20},
                        "fileExtensions": [".png"], "maxFileSize": 10000, "aspectRatio": "1:2"}],
    }}]}


def asset(**changes):
    return {"id": "first", "file_name": "first.png", "placement_type": "APP_SCREENSHOT",
            "placement_group": "PHONE", "category": "APP_SCREENSHOTS_AND_PREVIEWS", "localization_type": "appStoreVersionLocalizations",
            "localization_id": "loc", "locale": "en-US", "position": 1, "image_base64": png(),
            "source_capture": "captures/home.png", "source_kind": "simulator", **changes}


@pytest.fixture(autouse=True)
def _reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def test_plan_uses_apple_mapping_and_never_returns_image_bytes():
    client = Mock()
    client.get_resource.return_value = reference()
    context.set_asc_client(client)
    result = plan_visual_assets(manifest={"assets": [asset()]})
    image = result["assets"][0]
    assert result["ready_for_visual_review"]
    assert image["spec_status"] == "matched"
    assert image["matching_spec_ids"] == ["spec-one"]
    assert image["image"]["width"] == 10
    assert image["human_review_required"]
    assert "image_base64" not in str(result)
    assert "not verified" in result["note"]
    client.get_resource.assert_called_once_with("/v1/appAssetLibraryRefData")
    client.create_resource.assert_not_called()


def test_plan_marks_unsupported_or_bad_images_and_incomplete_specs():
    client = Mock()
    client.get_resource.return_value = reference()
    context.set_asc_client(client)
    manifest = {"assets": [asset(placement_group="UNKNOWN"),
                           asset(id="bad", position=2, image_base64=base64.b64encode(b"bad").decode())]}
    result = plan_visual_assets(manifest=manifest)
    assert not result["ready_for_visual_review"]
    assert result["assets"][0]["spec_status"] == "unverified"
    assert result["assets"][1]["issues"][0]["code"] == "image_invalid"
    client.get_resource.return_value = reference()
    client.get_resource.return_value["data"][0]["attributes"]["imageSpecs"][0]["dimensions"] = {}
    result = plan_visual_assets(manifest={"assets": [asset()]})
    assert result["assets"][0]["spec_status"] == "unverified"


def test_plan_detects_dimensions_mismatch_duplicate_slot_and_wrong_type():
    client = Mock()
    client.get_resource.return_value = reference()
    client.get_resource.return_value["data"][0]["attributes"]["imageSpecs"][0]["dimensions"]["minWidth"] = 11
    context.set_asc_client(client)
    assert plan_visual_assets(manifest={"assets": [asset()]})["assets"][0]["spec_status"] == "mismatch"
    with pytest.raises(ASOgenicError, match="same position"):
        plan_visual_assets(manifest={"assets": [asset(), asset(id="other")]})
    with pytest.raises(ASOgenicError, match="image_path"):
        plan_visual_assets(manifest={"assets": [asset(image_path=123)]})

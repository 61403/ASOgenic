from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools.visual_batch import prepare_visual_batch


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def placement(identifier, kind, asset):
    rel, resource = ("image", "appAssetLibraryImages") if kind == "APP_SCREENSHOT" else ("video", "appAssetLibraryVideos")
    return {"type": "appAssetLibraryPlacements", "id": identifier,
            "attributes": {"placementType": kind, "placementGroup": "PHONE"},
            "relationships": {rel: {"data": {"type": resource, "id": asset}}}}


def setup(monkeypatch):
    client = Mock()
    client.resolve_app.return_value = SimpleNamespace(app_id="app-1", version_id="version-1", is_editable=True)
    client.list_app_store_version_localizations.return_value = {"en-US": SimpleNamespace(version_localization_id="loc-1")}
    reference = {"data": [{"attributes": {"features": [{"featureId": "APP_STORE_VERSIONS", "placementPolicies": [
        {"placementType": "APP_SCREENSHOT", "groupLimits": [{"groupIds": ["PHONE"], "maxCount": 10}]}]}],
        "placementTypes": [{"placementTypeId": "APP_SCREENSHOT", "acceptsAssetCategories": ["APP_SCREENSHOTS_AND_PREVIEWS"],
                            "specMappings": [{"placementGroupId": "PHONE", "specs": ["spec-1"]}]}],
        "imageSpecs": [{"specId": "spec-1"}]}}]}
    library = {"data": {"type": "appAssetLibraries", "id": "library-1"}}
    client.get_resource.side_effect = lambda path: library if path.endswith("/assetLibrary") else reference
    images = [{"type": "appAssetLibraryImages", "id": asset,
               "attributes": {"state": "PREPARE_FOR_SUBMISSION", "category": "APP_SCREENSHOTS_AND_PREVIEWS", "specId": "spec-1"}}
              for asset in ("old", "keep", "new")]
    before = [placement("preview", "APP_PREVIEW", "video-1"), placement("old-placement", "APP_SCREENSHOT", "old"),
              placement("keep-placement", "APP_SCREENSHOT", "keep")]
    def listing(path, params):
        return images if path.endswith("/images") else before
    client.list_resource.side_effect = listing
    context.set_asc_client(client)
    store = Mock()
    store.create.return_value = "plan-id"
    monkeypatch.setattr(context, "get_snapshot_store", lambda: store)
    return client, store, reference, images, before


def target(**changes):
    return {"localization_type": "appStoreVersionLocalizations", "localization_id": "loc-1", "locale": "en-US",
            "placement_group": "PHONE", "asset_ids": ["keep", "new"], **changes}


def prepare(**changes):
    args = {"app_id": "com.example.app", "platform": "IOS", "targets": [target()], "confirm": True}
    return prepare_visual_batch(**{**args, **changes})


def test_plan_captures_precise_removals_preserves_previews_and_never_writes_apple(monkeypatch):
    client, store, _, _, _ = setup(monkeypatch)
    result = prepare()
    group = result["plan"]["groups"][0]
    assert result["plan_id"] == "plan-id" and result["apple_writes"] is False
    assert group["create_asset_ids"] == ["new"]
    assert [row["placement_id"] for row in group["remove_placements"]] == ["old-placement"]
    assert [row["placement_id"] for row in group["retain_placements"]] == ["preview", "keep-placement"]
    assert group["limit"] == 10
    assert store.create.call_args.kwargs["retention_days"] == 90
    client.create_resource.assert_not_called()
    client.delete_resource.assert_not_called()


def test_plan_checks_ownership_state_spec_limits_and_input(monkeypatch):
    client, store, reference, images, _ = setup(monkeypatch)
    with pytest.raises(ASOgenicError, match="confirmation"):
        prepare(confirm=False)
    client.resolve_app.assert_not_called()
    with pytest.raises(ASOgenicError, match="belongs to this app"):
        prepare(targets=[target(locale="ja")])
    with pytest.raises(ASOgenicError, match="ready, compatible"):
        prepare(targets=[target(asset_ids=["foreign"])])
    images[-1]["attributes"]["state"] = "UPLOAD_COMPLETE"
    with pytest.raises(ASOgenicError, match="ready, compatible"):
        prepare()
    images[-1]["attributes"]["state"] = "PREPARE_FOR_SUBMISSION"
    reference["data"][0]["attributes"]["features"][0]["placementPolicies"][0]["groupLimits"][0]["maxCount"] = 1
    with pytest.raises(ASOgenicError, match="group limit"):
        prepare()
    with pytest.raises(ASOgenicError, match="duplicate target"):
        prepare(targets=[target(asset_ids=["keep"]), target(asset_ids=["keep"])])
    store.create.assert_not_called()


def test_malformed_and_unfiltered_placements_never_generate_plan(monkeypatch):
    _, store, _, _, before = setup(monkeypatch)
    before[0]["attributes"]["placementGroup"] = "OTHER"
    with pytest.raises(ASOgenicError, match="unfiltered"):
        prepare()
    store.create.assert_not_called()


def test_unavailable_reference_and_duplicate_screenshots_are_blocked(monkeypatch):
    _, store, reference, _, before = setup(monkeypatch)
    reference["data"][0]["attributes"]["features"] = []
    with pytest.raises(ASOgenicError, match="unambiguous"):
        prepare()
    reference["data"][0]["attributes"]["features"] = [{"featureId": "APP_STORE_VERSIONS", "placementPolicies": [
        {"placementType": "APP_SCREENSHOT", "groupLimits": [{"groupIds": ["PHONE"], "maxCount": 10}]}]}]
    before.append(placement("duplicate", "APP_SCREENSHOT", "keep"))
    with pytest.raises(ASOgenicError, match="duplicate screenshot"):
        prepare()
    store.create.assert_not_called()


def test_plan_supports_explicit_empty_target_and_records_all_removals(monkeypatch):
    setup(monkeypatch)
    group = prepare(targets=[target(asset_ids=[])])["plan"]["groups"][0]
    assert group["create_asset_ids"] == []
    assert [row["placement_id"] for row in group["remove_placements"]] == ["old-placement", "keep-placement"]
    assert [row["placement_id"] for row in group["retain_placements"]] == ["preview"]


def test_custom_page_target_checks_relationship_chain(monkeypatch):
    client, _, reference, images, before = setup(monkeypatch)
    reference["data"][0]["attributes"]["features"][0]["featureId"] = "CUSTOM_PRODUCT_PAGES"
    routes = {"/v1/apps/app-1/appCustomProductPages": [{"type": "appCustomProductPages", "id": "page"}],
        "/v1/appCustomProductPages/page/appCustomProductPageVersions": [{"type": "appCustomProductPageVersions", "id": "cpv"}],
        "/v1/appCustomProductPageVersions/cpv/appCustomProductPageLocalizations": [
            {"type": "appCustomProductPageLocalizations", "id": "cp-loc", "attributes": {"locale": "en-US"}}]}
    client.list_resource.side_effect = lambda path, params: images if path.endswith("/images") else before if path.endswith("/placements") else routes.get(path, [])
    custom = target(localization_type="appCustomProductPageLocalizations", localization_id="cp-loc",
                    custom_page_id="page", custom_page_version_id="cpv")
    assert prepare(targets=[custom])["plan"]["groups"][0]["target"] == custom
    routes["/v1/apps/app-1/appCustomProductPages"] = []
    with pytest.raises(ASOgenicError) as exc:
        prepare(targets=[custom])
    assert exc.value.detail["code"] == "custom_page_app_unverified"

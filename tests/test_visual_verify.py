from unittest.mock import Mock

import pytest

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools.visual_verify import verify_visual_assignments


def item(**changes):
    return {"id": "first", "asset_id": "img1", "localization_type": "appStoreVersionLocalizations",
            "localization_id": "loc1", "placement_type": "APP_SCREENSHOT", "placement_group": "PHONE",
            "position": 1, "locale": "en-US", "matching_spec_ids": ["spec1"], "image": {"width": 10, "height": 20}, **changes}


def placement(asset_id="img1", **changes):
    return {"id": "placement1", "attributes": {"placementType": "APP_SCREENSHOT", "placementGroup": "PHONE", "state": "PARENT_PREPARE_FOR_SUBMISSION"},
            "relationships": {"image": {"data": {"type": "appAssetLibraryImages", "id": asset_id}}}, **changes}


def setup_client(client):
    client.resolve_app.return_value = Mock(app_id="app1", app_info_id="info", version_id="v1")
    client.list_app_store_version_localizations.return_value = {"en-US": Mock(version_localization_id="loc1")}
    context.set_asc_client(client)


def manifest(*assets):
    return {"app": {"bundle_id": "com.example.app", "platform": "IOS", "version_id": "v1"}, "assets": list(assets)}


def apple_asset(**changes):
    return {"data": {"id": "img1", "attributes": {"state": "PREPARE_FOR_SUBMISSION", "specId": "spec1",
                                                    "imageAsset": {"width": 10, "height": 20}, **changes}}}


@pytest.fixture(autouse=True)
def _reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def test_verify_reads_filtered_ordered_placements_and_asset():
    client = Mock()
    client.list_resource.return_value = [placement()]
    client.get_resource.return_value = apple_asset()
    setup_client(client)
    result = verify_visual_assignments(manifest=manifest(item()))
    assert result["verified"]
    assert result["results"][0]["placement_id"] == "placement1"
    assert "does not expose the original SHA-256" in result["note"]
    client.list_resource.assert_called_once_with("/v1/appStoreVersionLocalizations/loc1/placements", params={
        "sort": "placementGroupPosition", "filter[placementType]": "APP_SCREENSHOT",
        "filter[placementGroup]": "PHONE", "include": "image"})
    client.create_resource.assert_not_called()


def test_verify_detects_wrong_id_wrong_size_and_extra_placement():
    client = Mock()
    client.list_resource.return_value = [placement("old"), placement("other", id="extra")]
    client.get_resource.return_value = apple_asset(imageAsset={"width": 9, "height": 20})
    setup_client(client)
    result = verify_visual_assignments(manifest=manifest(item()))
    assert not result["verified"]
    assert {i["code"] for i in result["results"][0]["issues"]} == {
        "placement_count_mismatch", "asset_id_mismatch", "dimensions_mismatch"}


def test_verify_does_not_claim_success_on_missing_relationship_or_processing():
    client = Mock()
    client.list_resource.return_value = [placement(relationships={})]
    client.get_resource.return_value = apple_asset(state="UPLOAD_COMPLETE")
    setup_client(client)
    result = verify_visual_assignments(manifest=manifest(item()))
    assert result["results"][0]["result"] == "unverified"
    assert {i["code"] for i in result["results"][0]["issues"]} == {
        "asset_relationship_missing", "asset_processing_unconfirmed"}


def test_verify_rejects_incomplete_groups_and_path_injection():
    client = Mock()
    setup_client(client)
    with pytest.raises(ASOgenicError, match="every position"):
        verify_visual_assignments(manifest={"assets": [item(position=2)]})
    with pytest.raises(ASOgenicError, match="invalid asset or localization"):
        verify_visual_assignments(manifest={"assets": [item(localization_id="../../apps")]})
    client.list_resource.assert_not_called()


def test_verify_fails_closed_for_wrong_locale_or_nondefault_parent():
    client = Mock()
    client.list_resource.return_value = [placement()]
    client.get_resource.return_value = apple_asset()
    setup_client(client)
    wrong_locale = verify_visual_assignments(manifest=manifest(item(locale="ja")))
    assert wrong_locale["results"][0]["result"] == "mismatch"
    assert any(issue["code"] == "locale_or_localization_mismatch" for issue in wrong_locale["results"][0]["issues"])
    treatment = verify_visual_assignments(manifest=manifest(item(
        localization_type="appStoreVersionExperimentTreatmentLocalizations")))
    assert treatment["results"][0]["result"] == "unverified"
    assert any(issue["code"] == "treatment_identity_unverified" for issue in treatment["results"][0]["issues"])


@pytest.mark.parametrize("entry,routes", [
    ({"localization_type": "appCustomProductPageLocalizations", "custom_page_id": "page1",
      "custom_page_version_id": "cpv1"}, {
        "/v1/apps/app1/appCustomProductPages": [{"type": "appCustomProductPages", "id": "page1"}],
        "/v1/appCustomProductPages/page1/appCustomProductPageVersions": [
            {"type": "appCustomProductPageVersions", "id": "cpv1"}],
        "/v1/appCustomProductPageVersions/cpv1/appCustomProductPageLocalizations": [
            {"type": "appCustomProductPageLocalizations", "id": "loc1", "attributes": {"locale": "en-US"}}],
    }),
    ({"localization_type": "appStoreVersionExperimentTreatmentLocalizations", "experiment_id": "exp1",
      "treatment_id": "treat1"}, {
        "/v1/appStoreVersions/v1/appStoreVersionExperimentsV2": [
            {"type": "appStoreVersionExperiments", "id": "exp1"}],
        "/v2/appStoreVersionExperiments/exp1/appStoreVersionExperimentTreatments": [
            {"type": "appStoreVersionExperimentTreatments", "id": "treat1"}],
        "/v1/appStoreVersionExperimentTreatments/treat1/appStoreVersionExperimentTreatmentLocalizations": [
            {"type": "appStoreVersionExperimentTreatmentLocalizations", "id": "loc1", "attributes": {"locale": "en-US"}}],
    }),
    ({"localization_type": "appEventLocalizations", "event_id": "event1"}, {
        "/v1/apps/app1/appEvents": [{"type": "appEvents", "id": "event1"}],
        "/v1/appEvents/event1/localizations": [
            {"type": "appEventLocalizations", "id": "loc1", "attributes": {"locale": "en-US"}}],
    }),
])
def test_verify_proves_nondefault_parent_chain_and_locale(entry, routes):
    client = Mock()
    client.get_resource.return_value = apple_asset()

    def list_resource(path, *, params):
        return [placement()] if path.endswith("/placements") else routes.get(path, [])

    client.list_resource.side_effect = list_resource
    setup_client(client)
    result = verify_visual_assignments(manifest=manifest(item(**entry)))
    assert result["verified"]
    # A sibling localization with otherwise identical assets must not pass the parent chain.
    wrong = verify_visual_assignments(manifest=manifest(item(**{**entry, "localization_id": "other"})))
    assert not wrong["verified"]
    assert any(issue["code"] == "localization_parent_unverified" for issue in wrong["results"][0]["issues"])


def test_verify_rejects_unrelated_treatment_and_mismatched_locale():
    client = Mock()
    client.get_resource.return_value = apple_asset()
    routes = {
        "/v1/appStoreVersions/v1/appStoreVersionExperimentsV2": [{"type": "appStoreVersionExperiments", "id": "exp1"}],
        "/v2/appStoreVersionExperiments/exp1/appStoreVersionExperimentTreatments": [
            {"type": "appStoreVersionExperimentTreatments", "id": "different"}],
    }
    client.list_resource.side_effect = lambda path, *, params: [placement()] if path.endswith("/placements") else routes.get(path, [])
    setup_client(client)
    result = verify_visual_assignments(manifest=manifest(item(
        localization_type="appStoreVersionExperimentTreatmentLocalizations", experiment_id="exp1", treatment_id="treat1")))
    assert not result["verified"]
    assert any(issue["code"] == "treatment_experiment_unverified" for issue in result["results"][0]["issues"])

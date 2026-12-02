import base64
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from asogenic import context
from asogenic.errors import ASOgenicError
from asogenic.tools import screenshot_download as download


@pytest.fixture(autouse=True)
def reset():
    context.configure_runtime(context.LocalRuntime())
    context.reset_asc_client()
    yield
    context.reset_asc_client()


def setup(monkeypatch):
    image = io.BytesIO()
    Image.new("RGB", (4, 6), "red").save(image, format="PNG")
    content = image.getvalue()
    client = Mock()
    client.list_screenshot_sets.return_value = [SimpleNamespace(screenshot_ids=["screenshot-1"])]
    client.list_resource.return_value = [{"type": "appAssetLibraryPlacements", "attributes": {"placementType": "APP_SCREENSHOT"},
        "relationships": {"image": {"data": {"type": "appAssetLibraryImages", "id": "asset-1"}}}}]
    attrs = {"imageAsset": {"templateUrl": "https://is1.mzstatic.com/image/{w}x{h}bb.{f}", "width": 4, "height": 6}}
    client.get_resource.side_effect = lambda path: {"data": {"type": path.split("/")[2], "id": path.split("/")[3], "attributes": attrs}}
    context.set_asc_client(client)
    monkeypatch.setattr(download, "_resolve_version_localization_id", lambda app, platform, locale: "loc-1")
    class Response(io.BytesIO):
        status = 200
    def open_image(url):
        assert url == "https://is1.mzstatic.com/image/4x6bb.png"
        return Response(content)
    monkeypatch.setattr(download, "_open_image", open_image)
    return client, attrs, content


def run(**kwargs):
    return download.download_screenshot(app_id="com.example.app", platform="IOS", locale="en-US", **kwargs)


def test_download_legacy_and_placed_asset(monkeypatch):
    client, _, content = setup(monkeypatch)
    legacy = run(screenshot_id="screenshot-1")
    assert base64.b64decode(legacy["data_base64"]) == content
    assert legacy["width"] == 4 and legacy["height"] == 6 and len(legacy["sha256"]) == 64
    assert "not guaranteed" in legacy["note"]
    placed = run(asset_id="asset-1")
    assert base64.b64decode(placed["data_base64"]) == content
    client.list_resource.assert_called_once_with("/v1/appStoreVersionLocalizations/loc-1/placements",
        params={"filter[placementType]": "APP_SCREENSHOT", "include": "image"})


def test_cross_app_ids_and_non_screenshot_placements_fail_closed(monkeypatch):
    client, _, _ = setup(monkeypatch)
    with pytest.raises(ASOgenicError, match="not associated"):
        run(screenshot_id="foreign")
    client.list_resource.return_value[0]["attributes"]["placementType"] = "EVENT_CARD_ASSET"
    with pytest.raises(ASOgenicError, match="not placed"):
        run(asset_id="asset-1")
    client.get_resource.assert_not_called()


def test_download_rejects_unsafe_url_and_redacts_transport_errors(monkeypatch):
    import traceback
    _, attrs, _ = setup(monkeypatch)
    for template in ("http://is1.mzstatic.com/{w}x{h}.{f}", "https://attacker.example/{w}x{h}.{f}",
                     "https://is1.mzstatic.com@attacker.example/{w}x{h}.{f}"):
        attrs["imageAsset"]["templateUrl"] = template
        with pytest.raises(ASOgenicError, match="unsafe"):
            run(screenshot_id="screenshot-1")
    attrs["imageAsset"]["templateUrl"] = "https://is1.mzstatic.com/{w}x{h}.{f}?secret=abc"
    def fail(url):
        raise OSError(url)
    monkeypatch.setattr(download, "_open_image", fail)
    with pytest.raises(ASOgenicError) as exc:
        run(screenshot_id="screenshot-1")
    assert "secret=abc" not in "".join(traceback.format_exception(exc.value))


def test_local_output_never_overwrites_and_checks_image(monkeypatch, tmp_path):
    _, attrs, content = setup(monkeypatch)
    path = tmp_path / "image.png"
    assert run(screenshot_id="screenshot-1", output_path=str(path))["output_path"] == str(path)
    assert path.read_bytes() == content
    with pytest.raises(ASOgenicError, match="already exists"):
        run(screenshot_id="screenshot-1", output_path=str(path))
    assert path.read_bytes() == content
    attrs["imageAsset"]["height"] = 7
    monkeypatch.setattr(download, "_open_image", lambda url: type("Response", (io.BytesIO,), {"status": 200})(content))
    with pytest.raises(ASOgenicError, match="does not match"):
        run(screenshot_id="screenshot-1", output_path=str(tmp_path / "bad.png"))
    assert not (tmp_path / "bad.png").exists()
    assert not list(tmp_path.glob(".asogenic-screenshot-*"))


def test_hosted_output_path_and_size_limit_are_enforced_before_saving(monkeypatch, tmp_path):
    client, _, _ = setup(monkeypatch)
    class Hosted(context.LocalRuntime):
        @property
        def allows_local_files(self):
            return False
    context.configure_runtime(Hosted())
    with pytest.raises(ASOgenicError, match="only in local"):
        run(screenshot_id="screenshot-1", output_path=str(tmp_path / "x.png"))
    client.get_resource.assert_not_called()
    context.configure_runtime(context.LocalRuntime())
    monkeypatch.setattr(download, "_INLINE_LIMIT", 2)
    with pytest.raises(ASOgenicError, match="exceeds"):
        run(screenshot_id="screenshot-1")


def test_image_fetch_uses_no_credentials_proxy_or_redirects(monkeypatch):
    import urllib.request

    seen = {}
    class Opener:
        def open(self, request, timeout):
            seen["request"] = request
            return io.BytesIO(b"")
    def build(*handlers):
        seen["handlers"] = handlers
        return Opener()
    monkeypatch.setattr(urllib.request, "build_opener", build)
    download._open_image("https://is1.mzstatic.com/image.png")
    assert seen["request"].get_header("Authorization") is None
    assert seen["handlers"][0].proxies == {}
    assert seen["handlers"][1].redirect_request(None, None, 302, "", None, "https://attacker.example") is None


@pytest.mark.parametrize("surface,routes", [
    ({"localization_type": "appCustomProductPageLocalizations", "localization_id": "loc-custom",
      "custom_page_id": "page-1", "custom_page_version_id": "cpv-1"}, {
        "/v1/apps/app-1/appCustomProductPages": [{"type": "appCustomProductPages", "id": "page-1"}],
        "/v1/appCustomProductPages/page-1/appCustomProductPageVersions": [{"type": "appCustomProductPageVersions", "id": "cpv-1"}],
        "/v1/appCustomProductPageVersions/cpv-1/appCustomProductPageLocalizations": [
            {"type": "appCustomProductPageLocalizations", "id": "loc-custom", "attributes": {"locale": "en-US"}}],
    }),
    ({"localization_type": "appStoreVersionExperimentTreatmentLocalizations", "localization_id": "loc-ppo",
      "experiment_id": "exp-1", "treatment_id": "treatment-1"}, {
        "/v1/appStoreVersions/version-1/appStoreVersionExperimentsV2": [{"type": "appStoreVersionExperiments", "id": "exp-1"}],
        "/v2/appStoreVersionExperiments/exp-1/appStoreVersionExperimentTreatments": [
            {"type": "appStoreVersionExperimentTreatments", "id": "treatment-1"}],
        "/v1/appStoreVersionExperimentTreatments/treatment-1/appStoreVersionExperimentTreatmentLocalizations": [
            {"type": "appStoreVersionExperimentTreatmentLocalizations", "id": "loc-ppo", "attributes": {"locale": "en-US"}}],
    }),
])
def test_nondefault_surface_parent_chain_and_locale_verified(monkeypatch, surface, routes):
    client, _, content = setup(monkeypatch)
    client.resolve_app.return_value = SimpleNamespace(app_id="app-1", version_id="version-1")
    placement = client.list_resource.return_value
    client.list_resource.side_effect = lambda path, params: placement if path.endswith("/placements") else routes.get(path, [])
    result = run(asset_id="asset-1", surface=surface)
    assert base64.b64decode(result["data_base64"]) == content
    assert result["surface"] == surface
    last = next(key for key in routes if key.endswith("Localizations"))
    routes[last][0]["attributes"]["locale"] = "ja"
    client.get_resource.reset_mock()
    with pytest.raises(ASOgenicError, match="could not verify") as exc:
        run(asset_id="asset-1", surface=surface)
    assert exc.value.detail["code"] == "locale_mismatch"
    client.get_resource.assert_not_called()


def test_nondefault_surface_rejects_wrong_parent_and_malformed_ids(monkeypatch):
    client, _, _ = setup(monkeypatch)
    client.resolve_app.return_value = SimpleNamespace(app_id="app-1", version_id="version-1")
    client.list_resource.return_value = []
    surface = {"localization_type": "appCustomProductPageLocalizations", "localization_id": "loc-custom",
               "custom_page_id": "page-1", "custom_page_version_id": "cpv-1"}
    with pytest.raises(ASOgenicError) as exc:
        run(asset_id="asset-1", surface=surface)
    assert exc.value.detail["code"] == "custom_page_app_unverified"
    assert not any(call.args[0].endswith("/placements") for call in client.list_resource.call_args_list)
    client.reset_mock()
    with pytest.raises(ASOgenicError, match="invalid resource"):
        run(asset_id="asset-1", surface={**surface, "localization_id": "../escape"})
    client.resolve_app.assert_not_called()
    with pytest.raises(ASOgenicError, match="require an Asset Library"):
        run(screenshot_id="screenshot-1", surface=surface)

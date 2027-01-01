"""Keep the complete public local tool inventory in the release contract."""
import asyncio
import json
from pathlib import Path

from asogenic.local_server import create_local_mcp


def test_local_tool_inventory_matches_contract():
    async def inventory():
        server = await create_local_mcp()
        return sorted(tool.name for tool in await server.list_tools())

    expected = json.loads((Path(__file__).parent / 'fixtures' / 'local_tool_names.json').read_text())
    assert asyncio.run(inventory()) == expected


def test_local_runtime_rejects_hosted_staged_upload():
    import pytest
    from asogenic import context
    from asogenic.errors import ASOgenicError
    from asogenic.tools.media_io import open_staged_media

    context.configure_runtime(context.LocalRuntime())
    with pytest.raises(ASOgenicError, match="staged uploads are unavailable"):
        open_staged_media("unused")


def test_staged_upload_delegates_to_runtime_adapter(monkeypatch):
    from asogenic import context
    from asogenic.tools.media_io import open_staged_media

    class Runtime:
        def open_staged_media(self, upload_id):
            return ("opened", upload_id)

    monkeypatch.setattr(context, "get_runtime", lambda: Runtime())
    assert open_staged_media("example") == ("opened", "example")


def test_availability_update_refuses_unverified_preorder_before_writes(monkeypatch):
    from types import SimpleNamespace
    from asogenic.tools import release_setup

    class Client:
        def find_app_by_bundle_id(self, _):
            return SimpleNamespace(id="app")
        def get_app_availability(self, _):
            return [{"id": "record", "attributes": {"available": False},
                     "relationships": {"territory": {"data": {"id": "USA"}}}}]
        def set_territory_availability(self, *args, **kwargs):
            raise AssertionError("unverified pre-orders must not be changed")

    monkeypatch.setattr(release_setup.context, "get_asc_client", lambda: Client())
    result = release_setup.set_app_availability(app_id="com.example.app", available=True, territory_ids=["USA"])
    assert not result["verified"]
    assert result["preorder_not_verified"] == ["USA"]
    assert result["results"] == []


def test_screenshot_readback_failures_preserve_uploaded_id(monkeypatch):
    from types import SimpleNamespace
    from asogenic.tools import screenshots

    class Client:
        count = 0
        def list_screenshot_sets(self, _):
            self.count += 1
            if self.count > 1:
                raise KeyError("malformed Apple response")
            return []
        def create_screenshot_set(self, *args, **kwargs):
            return "set"
        def reserve_screenshot(self, *args, **kwargs):
            return {"id": "shot", "attributes": {"uploadOperations": []}}
        def commit_screenshot(self, *args, **kwargs):
            pass
        def get_screenshot_delivery_state(self, _):
            return {"state": "COMPLETE"}

    client = Client()
    monkeypatch.setattr(screenshots.context, "get_asc_client", lambda: client)
    monkeypatch.setattr(screenshots, "_resolve_version_localization_id", lambda *args, **kwargs: "locale")
    monkeypatch.setattr(screenshots, "upload_operations", lambda *args, **kwargs: None)
    result = screenshots._upload_validated_screenshot(app_id="com.example.app", platform="IOS", locale="en-US",
        display_type="APP_IPHONE_67", file_name="image.png", source=SimpleNamespace(size=1, checksum="hash"), image={})
    assert result["screenshot_id"] == "shot" and not result["ordering_verified"]
    assert result["ordering_verification_error"]


def test_screenshot_delivery_failure_reports_unknown_with_uploaded_id(monkeypatch):
    from types import SimpleNamespace
    from asogenic.tools import screenshots

    class Client:
        def list_screenshot_sets(self, _):
            return []
        def create_screenshot_set(self, *args, **kwargs):
            return "set"
        def reserve_screenshot(self, *args, **kwargs):
            return {"id": "shot", "attributes": {"uploadOperations": []}}
        def commit_screenshot(self, *args, **kwargs):
            pass
        def get_screenshot_delivery_state(self, _):
            raise ValueError("malformed response")

    monkeypatch.setattr(screenshots.context, "get_asc_client", lambda: Client())
    monkeypatch.setattr(screenshots, "_resolve_version_localization_id", lambda *args, **kwargs: "locale")
    monkeypatch.setattr(screenshots, "upload_operations", lambda *args, **kwargs: None)
    result = screenshots._upload_validated_screenshot(app_id="com.example.app", platform="IOS", locale="en-US",
        display_type="APP_IPHONE_67", file_name="image.png", source=SimpleNamespace(size=1, checksum="hash"), image={})
    assert result["screenshot_id"] == "shot" and result["asset_delivery_state"] is None
    assert "unknown" in result["note"] and result["delivery_verification_error"]


def test_availability_updates_confirmed_preorder_and_reads_back(monkeypatch):
    from types import SimpleNamespace
    from asogenic.tools import release_setup

    class Client:
        def __init__(self):
            self.row = {"id": "record", "attributes": {"available": False, "preOrderEnabled": True},
                        "relationships": {"territory": {"data": {"id": "USA"}}}}
        def find_app_by_bundle_id(self, _):
            return SimpleNamespace(id="app")
        def get_app_availability(self, _):
            return [self.row]
        def set_territory_availability(self, record_id, *, available):
            assert record_id == "record"
            self.row["attributes"]["available"] = available

    client = Client()
    monkeypatch.setattr(release_setup.context, "get_asc_client", lambda: client)
    result = release_setup.set_app_availability(app_id="com.example.app", available=True, territory_ids=["USA"])
    assert result["verified"] and client.row["attributes"]["available"]


def test_research_locale_error_explains_market_vs_locale():
    import pytest

    from asogenic.errors import ASOgenicError
    from asogenic.tools.aso import _validate_research_locale

    with pytest.raises(ASOgenicError) as exc:
        _validate_research_locale("en-IE", "locale")
    assert "market-style tag" in exc.value.message
    assert "Ireland" in exc.value.message
    assert exc.value.detail["market_guidance"].startswith("'en-IE'")
    with pytest.raises(ASOgenicError) as exc:
        _validate_research_locale("en-NZ", "locale")
    assert "New Zealand" in exc.value.message

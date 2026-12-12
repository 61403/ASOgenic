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

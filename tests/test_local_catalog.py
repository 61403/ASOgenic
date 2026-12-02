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

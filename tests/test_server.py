import json

import httpx
import pytest

from deutsche_gesetze_mcp.config import Settings
from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.server import create_app, create_server
from deutsche_gesetze_mcp.xml_parser import ParsedLaw, ParsedSection


@pytest.mark.asyncio
async def test_mcp_tools_end_to_end(populated_db: LawDatabase):
    server = create_server(db=populated_db)

    # All tools are annotated as read-only
    tools = await server.list_tools()
    assert len(tools) == 5
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True

    # Resource laws://status
    resources = await server.list_resources()
    assert any(str(r.uri) == "laws://status" for r in resources)
    status_resource = await server.read_resource("laws://status")
    assert json.loads(status_resource[0].content)["law_count"] == 3

    # Call tools via MCPServer's call_tool interface
    lib_res = await server.call_tool("get_lawlibrary", {"law": "Grundgesetz"})
    lib_data = _extract_data(lib_res)
    assert lib_data["total_laws"] == 3
    assert lib_data["returned"] == 1
    assert lib_data["laws"][0]["slug"] == "gg"

    res = await server.call_tool("get_paragraph", {"law": "BGB", "paragraph": "823", "absatz": "1"})
    para_data = _extract_data(res)
    assert para_data["law"] == "BGB"
    assert para_data["paragraph"] == "§ 823"
    assert para_data["absatz"] == "1"
    assert para_data["url"] == "https://www.gesetze-im-internet.de/bgb/__823.html"

    toc_res = await server.call_tool("get_law_toc", {"law": "GG"})
    toc_data = _extract_data(toc_res)
    assert toc_data["law"] == "GG"
    assert any(s["enbez"] == "Art 1" for s in toc_data["sections"])

    search_res = await server.call_tool("search_laws", {"query": "Würde", "laws": ["GG"]})
    search_data = _extract_data(search_res)
    assert search_data["returned"] == 1
    assert search_data["results"][0]["slug"] == "gg"

    err_res = await server.call_tool("get_paragraph", {"law": "BGB", "paragraph": "99999"})
    err_data = _extract_data(err_res)
    assert "error" in err_data

    status_res = await server.call_tool("get_database_status", {})
    status_data = _extract_data(status_res)
    assert status_data["law_count"] == 3

    # Verify server metadata & search instructions are configured for LLMs
    assert server.instructions and "German" in server.instructions
    assert server.description and "gesetze-im-internet.de" in server.description

    # Verify umlaut/ß folding through MCP tool
    ascii_res = await server.call_tool("search_laws", {"query": "Bewusstsein", "laws": ["GG"]})
    ascii_data = _extract_data(ascii_res)
    assert ascii_data["returned"] == 1
    assert ascii_data["results"][0]["paragraph"] == "Präambel"
    assert "**Bewußtsein**" in ascii_data["results"][0]["match"]


@pytest.mark.asyncio
async def test_get_lawlibrary_allows_search_when_over_50_laws(tmp_path):
    db = LawDatabase(tmp_path / "many.db")
    try:
        for i in range(60):
            db.upsert_law(
                ParsedLaw(
                    slug=f"gesetz_{i}",
                    jurabk=f"G{i}",
                    amtabk=None,
                    kurzue=None,
                    langue=f"Bundesgesetz Nummer {i}",
                    toc_title=f"Bundesgesetz Nummer {i}",
                    doknr=None,
                    builddate=None,
                    ausfertigung_datum=None,
                    fundstelle=None,
                    stand=None,
                    xml_url=f"https://www.gesetze-im-internet.de/gesetz_{i}/xml.zip",
                    aliases=[f"gesetz_{i}", f"g{i}"],
                    sections=[
                        ParsedSection(
                            position=1,
                            enbez="§ 1",
                            norm_key="1",
                            norm_type="paragraph",
                            title="Zweck",
                            gliederung=None,
                            doknr=None,
                            url=f"https://www.gesetze-im-internet.de/gesetz_{i}/__1.html",
                            content="Test",
                        )
                    ],
                ),
                commit=False,
            )
        db.commit()

        server = create_server(db=db)

        # Without query: returns summary message instead of dumping 60 laws
        no_query = _extract_data(await server.call_tool("get_lawlibrary", {}))
        assert no_query["total_laws"] == 60
        assert "message" in no_query
        assert len(no_query["laws"]) == 20

        # With query: MUST actually search (was broken in original server.py!)
        with_query = _extract_data(await server.call_tool("get_lawlibrary", {"law": "G42"}))
        assert with_query["total_laws"] == 60
        assert with_query["laws"][0]["slug"] == "gesetz_42"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_http_health_and_mcp_endpoint(populated_db: LawDatabase):
    cfg = Settings(sync_on_startup=False, auto_update_interval_hours=0.0)
    http_app = create_app(db=populated_db, cfg=cfg)
    transport = httpx.ASGITransport(app=http_app)

    async with http_app.router.lifespan_context(http_app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "ok"
            assert data["server"] == "deutsche-gesetze-mcp"
            assert data["ready"] is True
            assert data["database"]["law_count"] == 3

            init_resp = await client.post(
                "/mcp",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200
            assert "deutsche-gesetze-mcp" in init_resp.text


def _extract_data(tool_result) -> dict:
    if getattr(tool_result, "structured_content", None) is not None:
        return tool_result.structured_content
    content_blocks = getattr(tool_result, "content", tool_result)
    if isinstance(content_blocks, list) and content_blocks:
        first = content_blocks[0]
        return json.loads(getattr(first, "text", str(first)))
    raise AssertionError(f"Could not extract JSON dict from {tool_result}")

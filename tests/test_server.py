import json

import pytest

from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.server import create_server
from deutsche_gesetze_mcp.xml_parser import ParsedLaw, ParsedSection


@pytest.mark.asyncio
async def test_mcp_tools_end_to_end(populated_db: LawDatabase):
    server = create_server(db=populated_db)

    # Call tools via FastMCP's call_tool interface
    lib_res = await server.call_tool("get_lawlibrary", {"law": "Grundgesetz"})
    lib_data = json.loads(_extract_text(lib_res))
    assert isinstance(lib_data, list)  # Not double-JSON-encoded!
    assert lib_data[0]["slug"] == "gg"

    res = await server.call_tool("get_paragraph", {"law": "BGB", "paragraph": "823", "absatz": "1"})
    para_data = json.loads(_extract_text(res))
    assert para_data["law"] == "BGB"
    assert para_data["paragraph"] == "§ 823"
    assert para_data["absatz"] == "1"
    assert para_data["url"] == "https://www.gesetze-im-internet.de/bgb/__823.html"

    toc_res = await server.call_tool("get_law_toc", {"law": "GG"})
    toc_data = json.loads(_extract_text(toc_res))
    assert toc_data["law"] == "GG"
    assert any(s["enbez"] == "Art 1" for s in toc_data["sections"])

    search_res = await server.call_tool("search_laws", {"query": "Würde", "laws": ["GG"]})
    search_data = json.loads(_extract_text(search_res))
    assert len(search_data) == 1
    assert search_data[0]["slug"] == "gg"

    err_res = await server.call_tool("get_paragraph", {"law": "BGB", "paragraph": "99999"})
    err_data = json.loads(_extract_text(err_res))
    assert "error" in err_data

    status_res = await server.call_tool("get_database_status", {})
    status_data = json.loads(_extract_text(status_res))
    assert status_data["law_count"] == 3

    # Verify server metadata & search instructions are configured for LLMs
    assert server.instructions and "German" in server.instructions
    assert server.description and "gesetze-im-internet.de" in server.description

    # Verify umlaut/ß folding through MCP tool
    ascii_res = await server.call_tool("search_laws", {"query": "Bewusstsein", "laws": ["GG"]})
    ascii_data = json.loads(_extract_text(ascii_res))
    assert len(ascii_data) == 1
    assert ascii_data[0]["paragraph"] == "Präambel"
    assert "**Bewußtsein**" in ascii_data[0]["match"]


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
        no_query = json.loads(_extract_text(await server.call_tool("get_lawlibrary", {})))
        assert no_query["total_laws"] == 60

        # With query: MUST actually search (was broken in original server.py!)
        with_query = json.loads(
            _extract_text(await server.call_tool("get_lawlibrary", {"law": "G42"}))
        )
        assert isinstance(with_query, list)
        assert with_query[0]["slug"] == "gesetz_42"
    finally:
        db.close()


def _extract_text(tool_result) -> str:
    content_blocks = getattr(tool_result, "content", tool_result)
    if isinstance(content_blocks, list) and content_blocks:
        first = content_blocks[0]
        return getattr(first, "text", str(first))
    return str(content_blocks)

import httpx
import pytest

from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.updater import LawUpdater
from tests.conftest import (
    SAMPLE_BGB_XML,
    SAMPLE_GG_XML,
    SAMPLE_SGB5_XML,
    SAMPLE_TOC_XML,
    make_zip,
)


@pytest.mark.asyncio
async def test_incremental_sync_with_etags_and_pruning(tmp_path):
    bgb_zip = make_zip("BJNR001950896.xml", SAMPLE_BGB_XML)
    gg_zip = make_zip("BJNR000010949.xml", SAMPLE_GG_XML)
    sgb5_zip = make_zip("BJNR024820988.xml", SAMPLE_SGB5_XML)

    state = {
        "toc_xml": SAMPLE_TOC_XML,
        "toc_etag": '"toc-v1"',
        "laws": {
            "bgb": (bgb_zip, '"bgb-v1"'),
            "gg": (gg_zip, '"gg-v1"'),
            "sgb_5": (sgb5_zip, '"sgb5-v1"'),
        },
        "requests": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append((str(request.url), dict(request.headers)))
        inm = request.headers.get("if-none-match")

        if request.url.path.endswith("/gii-toc.xml"):
            if inm == state["toc_etag"]:
                return httpx.Response(304)
            return httpx.Response(
                200,
                content=state["toc_xml"],
                headers={"etag": state["toc_etag"], "last-modified": "Tue, 22 Dec 2026 02:00:00 GMT"},
            )

        slug = request.url.path.strip("/").split("/")[0]
        if slug not in state["laws"]:
            return httpx.Response(404)

        payload, etag = state["laws"][slug]
        if inm == etag:
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=payload,
            headers={"etag": etag, "last-modified": "Tue, 22 Dec 2026 02:00:00 GMT"},
        )

    db = LawDatabase(tmp_path / "sync.db")
    updater = LawUpdater(db, max_concurrency=4)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        # 1. Initial full sync
        s1 = await updater.sync(client=client)
        assert s1.updated == 3
        assert s1.unchanged == 0
        assert s1.failed == 0
        assert db.count_laws() == 3

        # 2. Second sync when TOC ETag unchanged -> short-circuits with 304 on TOC alone!
        req_before = len(state["requests"])
        s2 = await updater.sync(client=client)
        assert s2.skipped_toc_unchanged is True
        assert len(state["requests"]) == req_before + 1

        # 3. TOC changes, BGB changes, GG unchanged, SGB 5 removed from TOC!
        state["toc_etag"] = '"toc-v2"'
        state["toc_xml"] = b"""<?xml version="1.0" encoding="UTF-8"?>
        <items>
          <item><title>BGB</title><link>http://www.gesetze-im-internet.de/bgb/xml.zip</link></item>
          <item><title>GG</title><link>http://www.gesetze-im-internet.de/gg/xml.zip</link></item>
        </items>
        """
        updated_bgb = SAMPLE_BGB_XML.replace(b"Schadensersatzpflicht", b"Schadensersatzpflicht NEU")
        state["laws"]["bgb"] = (make_zip("BJNR001950896.xml", updated_bgb), '"bgb-v2"')

        s3 = await updater.sync(client=client)
        assert s3.skipped_toc_unchanged is False
        assert s3.updated == 1      # only BGB re-downloaded
        assert s3.unchanged == 1    # GG returned 304 Not Modified
        assert s3.removed == 1      # sgb_5 pruned automatically
        assert db.count_laws() == 2
        assert db.get_section("BGB", "823")["name"] == "Schadensersatzpflicht NEU"
        assert db.resolve_law("sgb_5") is None

    db.close()

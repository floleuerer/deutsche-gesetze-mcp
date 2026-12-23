"""Official MCP v2 server exposing German federal laws from the local SQLite + FTS5 database."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Annotated, Any, AsyncIterator

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from deutsche_gesetze_mcp.config import Settings, settings as default_settings
from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.updater import LawUpdater

logger = logging.getLogger(__name__)

READ_ONLY_ANNOTATIONS = ToolAnnotations(read_only_hint=True)


SERVER_DESCRIPTION = (
    "Official German federal laws and ordinances (Bundesgesetze und Rechtsverordnungen) "
    "from gesetze-im-internet.de, with German-stemmed BM25 full-text search and exact "
    "paragraph/article/annex retrieval."
)

SERVER_INSTRUCTIONS = """\
This server provides official German federal laws (Bundesrecht) in German only.

Search & research best practices:
1. Always search in German: translate non-German user questions into German legal terms before calling `search_laws` or `get_lawlibrary`.
2. `search_laws` uses German-stemmed keyword/BM25 search (not semantic embeddings):
   - Use 1-4 concise German legal keywords rather than full sentences.
   - German inflections (`kündigen` <-> `Kündigung`), umlauts (`ä/ö/ü` <-> `ae/oe/ue`), `ß` <-> `ss`, and left-headed compound prefixes (`Schadensersatz` -> `Schadensersatzpflicht`) are handled automatically.
   - Combine legal synonyms with `OR` (e.g. `Mangel OR Sachmangel`), use `"..."` for exact phrases, `NOT` to exclude terms, and `prefix*` for explicit prefix matching.
   - Pass `laws=[...]` whenever the relevant statute(s) are known (e.g. `laws=["BGB"]`) for much sharper results.
   - If a compound word puts your term at the end (e.g. `Einkommensteuer` vs `Steuer`), try the specific compound or `get_law_toc`.
3. Recommended workflow:
   - Known law + section -> call `get_paragraph` directly.
   - Unknown law code -> call `get_lawlibrary(law=...)` first.
   - Unknown section in a known law -> call `search_laws(query=..., laws=[...])` or `get_law_toc(law=...)`.
   - Always call `get_paragraph` on relevant search hits to read the complete authoritative text before answering; snippets from `search_laws` are excerpts only.
   - For huge annexes/tables (e.g. GOZ, GOÄ, RVG, BKatV), pass `query` to `get_paragraph` to filter matching rows/entries or `offset`/`max_chars` to paginate.
"""


def create_server(
    db: LawDatabase | None = None,
    cfg: Settings | None = None,
) -> MCPServer:
    """Create and configure the Deutsche Gesetze MCPServer."""
    cfg = cfg or default_settings
    owns_db = db is None
    db_holder: list[LawDatabase | None] = [db]

    def get_db() -> LawDatabase:
        if db_holder[0] is None:
            db_holder[0] = LawDatabase(cfg.db_path)
        return db_holder[0]

    @asynccontextmanager
    async def lifespan(_app: MCPServer) -> AsyncIterator[None]:
        database = get_db()
        updater = LawUpdater(
            database,
            toc_url=cfg.toc_url,
            max_concurrency=cfg.max_concurrency,
            timeout=cfg.request_timeout_seconds,
            user_agent=cfg.user_agent,
        )

        if cfg.sync_on_startup and database.count_laws() == 0:
            logger.info("Database is empty and SYNC_ON_STARTUP is enabled; running initial sync...")
            try:
                stats = await updater.sync(laws_filter=cfg.sync_laws)
                logger.info("Initial sync complete: %s", stats.to_dict())
            except Exception:
                logger.exception("Initial startup sync failed")

        bg_task: asyncio.Task[None] | None = None
        if cfg.auto_update_interval_hours > 0:
            interval_secs = cfg.auto_update_interval_hours * 3600.0

            async def _auto_update_loop() -> None:
                while True:
                    await asyncio.sleep(interval_secs)
                    try:
                        logger.info("Starting scheduled incremental law update...")
                        stats = await updater.sync(laws_filter=cfg.sync_laws)
                        logger.info("Scheduled update complete: %s", stats.to_dict())
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception("Scheduled law update failed")

            bg_task = asyncio.create_task(_auto_update_loop())

        try:
            yield
        finally:
            if bg_task is not None:
                bg_task.cancel()
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass
            if owns_db and db_holder[0] is not None:
                db_holder[0].close()
                db_holder[0] = None

    mcp = MCPServer(
        "deutsche-gesetze-mcp",
        title="Deutsche Gesetze MCP",
        description=SERVER_DESCRIPTION,
        instructions=SERVER_INSTRUCTIONS,
        debug=cfg.debug,
        lifespan=lifespan,
    )

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> JSONResponse:
        """Health check endpoint returning database readiness and statistics."""
        try:
            db_status = get_db().get_status()
            return JSONResponse(
                {
                    "status": "ok",
                    "server": "deutsche-gesetze-mcp",
                    "ready": True,
                    "database": {
                        "law_count": db_status.get("law_count", 0),
                        "section_count": db_status.get("section_count", 0),
                        "last_sync_at": db_status.get("last_sync_at"),
                    },
                },
                status_code=200,
            )
        except Exception as exc:
            return JSONResponse(
                {
                    "status": "degraded",
                    "server": "deutsche-gesetze-mcp",
                    "ready": False,
                    "error": str(exc),
                },
                status_code=503,
            )

    @mcp.resource("laws://status")
    def resource_database_status() -> str:
        """Database statistics including number of laws, sections, and last sync timestamp."""
        return json.dumps(get_db().get_status(), ensure_ascii=False, indent=2)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_lawlibrary(
        law: Annotated[
            str | None,
            Field(
                description=(
                    "Optional German search term — abbreviation (e.g. 'BGB', 'GG', 'SGB V', 'StGB') "
                    "or part of the German title (e.g. 'Grundgesetz', 'Mietrecht', 'Handelsgesetzbuch')."
                )
            ),
        ] = None,
        limit: Annotated[
            int,
            Field(ge=1, le=100, description="Maximum number of results to return (default 25, max 100)."),
        ] = 25,
    ) -> dict[str, Any]:
        """List or search available German federal laws by German abbreviation or title.

        Use this first when you need to verify a statute's exact abbreviation/slug
        before calling `get_law_toc`, `get_paragraph`, or `search_laws(laws=[...])`.
        """
        database = get_db()
        clamped_limit = max(1, min(limit, 100))
        total = database.count_laws()

        if total == 0:
            return {
                "error": "No laws loaded in database yet.",
                "hint": "Run `uv run deutsche-gesetze-sync` (or `--laws bgb stgb gg`) to populate the database.",
            }

        if not law or not law.strip():
            if total > 50:
                sample = database.find_laws(None, limit=min(clamped_limit, 20))
                return {
                    "total_laws": total,
                    "returned": len(sample),
                    "message": (
                        f"Es sind {total} Gesetze in der Datenbank. Bitte übergib ein "
                        "Gesetzeskürzel (z.B. 'BGB', 'GG', 'StGB', 'SGB V') oder einen "
                        "Titelbegriff als `law` Parameter."
                    ),
                    "laws": sample,
                }
            laws = database.find_laws(None, limit=clamped_limit)
            return {
                "total_laws": total,
                "returned": len(laws),
                "laws": laws,
            }

        matches = database.find_laws(law, limit=clamped_limit)
        return {
            "total_laws": total,
            "returned": len(matches),
            "laws": matches,
        }

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_paragraph(
        law: Annotated[
            str,
            Field(description="Law abbreviation or slug (e.g. 'BGB', 'GG', 'HGB', 'SGB V', 'GOZ', 'GOÄ', 'EGBGB')."),
        ],
        paragraph: Annotated[
            str,
            Field(description="Section identifier (e.g. '823', '§ 823', '14a', 'Art 1', 'Art 229 § 1', 'Anlage 1')."),
        ],
        absatz: Annotated[
            str | None,
            Field(description="Optional Absatz number to return only that subsection (e.g. '1', '2')."),
        ] = None,
        query: Annotated[
            str | None,
            Field(
                description=(
                    "Optional filter term to narrow inside large sections/tables while keeping headings "
                    "and table headers (e.g. GOZ Anlage 1 with query='1040' or RVG Anlage 1 with query='2300')."
                )
            ),
        ] = None,
        offset: Annotated[
            int,
            Field(ge=0, description="Optional character offset for paginating very large sections (default 0)."),
        ] = 0,
        max_chars: Annotated[
            int,
            Field(ge=0, description="Maximum characters returned per call (default 20000)."),
        ] = 20000,
    ) -> dict[str, Any]:
        """Get the official text of a paragraph, article, or annex of a German law."""
        try:
            return get_db().get_section(
                law,
                paragraph,
                absatz=absatz,
                query=query,
                offset=offset,
                max_chars=max_chars,
            )
        except KeyError as exc:
            return {"error": str(exc)}

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_law_toc(
        law: Annotated[
            str,
            Field(description="Law abbreviation or slug (e.g. 'BGB', 'GG', 'StGB')."),
        ],
    ) -> dict[str, Any]:
        """Get metadata (Stand, Ausfertigungsdatum, Fundstelle) and table of contents of a German law."""
        try:
            return get_db().get_law_toc(law)
        except KeyError as exc:
            return {"error": str(exc)}

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def search_laws(
        query: Annotated[
            str,
            Field(
                description=(
                    "Concise German keyword query (1-4 core terms work best), e.g. "
                    "'Schadensersatz', '\"wichtiger Grund\" Kündigung', 'Mangel OR Sachmangel', "
                    "'Verjährung* NOT Straftat'."
                )
            ),
        ],
        laws: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Optional list of law codes/slugs to filter in SQL before ranking "
                    "(e.g. ['BGB', 'HGB']). Always pass this when the relevant statute is known."
                )
            ),
        ] = None,
        limit: Annotated[
            int,
            Field(ge=1, le=100, description="Maximum number of results to return (default 20, max 100)."),
        ] = 20,
    ) -> dict[str, Any]:
        """German-stemmed BM25 full-text search across German federal laws.

        All laws are in German; always pass concise German legal keywords (not full sentences).
        Returns highlighted excerpts (`match`) with law/section metadata and official URLs —
        follow up with `get_paragraph` to retrieve the complete authoritative text.

        Search features:
        - Automatic German stemming (`kündigen` matches `Kündigung`, `Verträge` matches `Vertrag`),
          umlaut folding (`ä/ö/ü` <-> `ae/oe/ue`), and `ß` <-> `ss` normalization.
        - Automatic compound-prefix expansion (`Schadensersatz` also finds `Schadensersatzpflicht`)
          and automatic BM25 `OR` fallback if a multi-word `AND` query has zero exact hits.
        - Explicit syntax supported: `"exact phrases"`, `AND` / `OR` / `NOT`, and `prefix*`.
        - Ranks matches in section titles (`titel`) and citations (`enbez`) higher than body text.
        """
        try:
            results = get_db().search(query, laws=laws, limit=limit)
            return {
                "query": query,
                "returned": len(results),
                "results": results,
            }
        except KeyError as exc:
            return {"error": str(exc)}

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_database_status() -> dict[str, Any]:
        """Return database statistics including number of laws, sections, and last sync timestamp."""
        return get_db().get_status()

    return mcp


def create_app(
    db: LawDatabase | None = None,
    cfg: Settings | None = None,
) -> Starlette:
    """Create the Streamable HTTP Starlette ASGI application."""
    cfg = cfg or default_settings
    server = create_server(db=db, cfg=cfg)
    return server.streamable_http_app(
        streamable_http_path=cfg.mcp_path,
        stateless_http=cfg.mcp_stateless,
        host=cfg.host,
    )


# Export ASGI app for direct deployment with uvicorn (`uvicorn deutsche_gesetze_mcp.server:app`)
app = create_app()


def run_server(cfg: Settings | None = None) -> None:
    cfg = cfg or default_settings
    server = create_server(cfg=cfg)
    if cfg.transport == "streamable-http":
        server.run(
            transport="streamable-http",
            host=cfg.host,
            port=cfg.port,
            streamable_http_path=cfg.mcp_path,
            stateless_http=cfg.mcp_stateless,
        )
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_server()

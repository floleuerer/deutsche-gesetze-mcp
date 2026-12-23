"""FastMCP server exposing German federal laws from the local SQLite + FTS5 database."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from mcp.server.mcpserver import MCPServer

from deutsche_gesetze_mcp.config import Settings, settings as default_settings
from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.updater import LawUpdater

logger = logging.getLogger(__name__)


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


def _to_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def create_server(
    db: LawDatabase | None = None,
    cfg: Settings | None = None,
) -> MCPServer:
    """Create and configure the Deutsche Gesetze MCPServer."""
    cfg = cfg or default_settings
    owns_db = db is None
    database = db or LawDatabase(cfg.db_path)

    @asynccontextmanager
    async def lifespan(_app: MCPServer) -> AsyncIterator[None]:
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
            if owns_db:
                database.close()

    mcp = MCPServer(
        "deutsche-gesetze-mcp",
        title="Deutsche Gesetze MCP",
        description=SERVER_DESCRIPTION,
        instructions=SERVER_INSTRUCTIONS,
        debug=cfg.debug,
        lifespan=lifespan,
    )

    @mcp.tool()
    def get_lawlibrary(law: str | None = None, limit: int = 25) -> str:
        """List or search available German federal laws by German abbreviation or title.

        Use this first when you need to verify a statute's exact abbreviation/slug
        before calling `get_law_toc`, `get_paragraph`, or `search_laws(laws=[...])`.

        Args:
            law: Optional German search term — abbreviation (e.g. 'BGB', 'GG', 'SGB V', 'StGB')
                 or part of the German title (e.g. 'Grundgesetz', 'Mietrecht', 'Handelsgesetzbuch').
            limit: Maximum number of results to return (default 25, max 100).
        """
        clamped_limit = max(1, min(limit, 100))
        total = database.count_laws()

        if total == 0:
            return _to_json(
                {
                    "error": "No laws loaded in database yet.",
                    "hint": "Run `uv run deutsche-gesetze-sync` (or `--laws bgb stgb gg`) to populate the database.",
                }
            )

        if not law or not law.strip():
            if total > 50:
                return _to_json(
                    {
                        "total_laws": total,
                        "message": (
                            f"Es sind {total} Gesetze in der Datenbank. Bitte übergib ein "
                            "Gesetzeskürzel (z.B. 'BGB', 'GG', 'StGB', 'SGB V') oder einen "
                            "Titelbegriff als `law` Parameter."
                        ),
                        "sample": database.find_laws(None, limit=min(clamped_limit, 20)),
                    }
                )
            return _to_json(database.find_laws(None, limit=clamped_limit))

        matches = database.find_laws(law, limit=clamped_limit)
        return _to_json(matches)

    @mcp.tool()
    def get_paragraph(
        law: str,
        paragraph: str,
        absatz: str | None = None,
        query: str | None = None,
        offset: int = 0,
        max_chars: int = 20000,
    ) -> str:
        """Get the official text of a paragraph, article, or annex of a German law.

        Args:
            law: Law abbreviation or slug (e.g. 'BGB', 'GG', 'HGB', 'SGB V', 'GOZ', 'GOÄ', 'EGBGB').
            paragraph: Section identifier (e.g. '823', '§ 823', '14a', 'Art 1', 'Art 229 § 1', 'Anlage 1').
            absatz: Optional Absatz number to return only that subsection (e.g. '1', '2').
            query: Optional filter term to narrow inside large sections/tables while keeping headings
                   and table headers (e.g. GOZ Anlage 1 with query='1040' or RVG Anlage 1 with query='2300').
            offset: Optional character offset for paginating very large sections (default 0).
            max_chars: Maximum characters returned per call (default 20000).
        """
        try:
            result = database.get_section(
                law,
                paragraph,
                absatz=absatz,
                query=query,
                offset=offset,
                max_chars=max_chars,
            )
            return _to_json(result)
        except KeyError as exc:
            return _to_json({"error": str(exc)})

    @mcp.tool()
    def get_law_toc(law: str) -> str:
        """Get metadata (Stand, Ausfertigungsdatum, Fundstelle) and table of contents of a German law.

        Args:
            law: Law abbreviation or slug (e.g. 'BGB', 'GG', 'StGB').
        """
        try:
            result = database.get_law_toc(law)
            return _to_json(result)
        except KeyError as exc:
            return _to_json({"error": str(exc)})

    @mcp.tool()
    def search_laws(
        query: str,
        laws: list[str] | None = None,
        limit: int = 20,
    ) -> str:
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

        Args:
            query: Concise German keyword query (1-4 core terms work best), e.g.
                   'Schadensersatz', '"wichtiger Grund" Kündigung', 'Mangel OR Sachmangel',
                   'Verjährung* NOT Straftat'.
            laws: Optional list of law codes/slugs to filter in SQL before ranking
                  (e.g. ['BGB', 'HGB']). Always pass this when the relevant statute is known.
            limit: Maximum number of results to return (default 20, max 100).
        """
        try:
            results = database.search(query, laws=laws, limit=limit)
            return _to_json(results)
        except KeyError as exc:
            return _to_json({"error": str(exc)})

    @mcp.tool()
    def get_database_status() -> str:
        """Return database statistics including number of laws, sections, and last sync timestamp."""
        return _to_json(database.get_status())

    return mcp


def run_server(cfg: Settings | None = None) -> None:
    cfg = cfg or default_settings
    server = create_server(cfg=cfg)
    if cfg.transport == "streamable-http":
        server.run(
            transport="streamable-http",
            host=cfg.host,
            port=cfg.port,
            stateless_http=True,
        )
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_server()

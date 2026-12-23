"""CLI entrypoints for serving and syncing German federal laws."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from deutsche_gesetze_mcp.config import Settings, settings
from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.updater import LawUpdater, SyncStats, import_local_xml_dir


def sync_main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="deutsche-gesetze-sync",
        description="Download and incrementally update German laws directly from gesetze-im-internet.de",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=settings.db_path,
        help=f"Path to SQLite database (default: {settings.db_path})",
    )
    parser.add_argument(
        "--laws",
        nargs="+",
        default=None,
        help="Optional list of law slugs to sync (e.g. bgb stgb hgb gg). Syncs all laws if omitted.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore cached ETags/Last-Modified headers and re-download all selected laws.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=settings.max_concurrency,
        help=f"Maximum concurrent HTTP/2 requests (default: {settings.max_concurrency})",
    )
    parser.add_argument(
        "--import-xml-dir",
        type=Path,
        default=None,
        help="Import already-downloaded local XML files from a directory instead of fetching online.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print current database status and exit.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable debug logging.",
    )

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

    db = LawDatabase(args.db)
    try:
        if args.status:
            print(json.dumps(db.get_status(), ensure_ascii=False, indent=2))
            return

        if args.import_xml_dir is not None:
            stats = import_local_xml_dir(db, args.import_xml_dir)
            print(json.dumps({"sync": stats.to_dict(), "database": db.get_status()}, indent=2))
            return

        updater = LawUpdater(
            db,
            toc_url=settings.toc_url,
            max_concurrency=args.concurrency,
            timeout=settings.request_timeout_seconds,
            user_agent=settings.user_agent,
        )

        def on_progress(done: int, total: int, st: SyncStats) -> None:
            pct = (done / total * 100.0) if total else 100.0
            print(
                f"[{done}/{total} | {pct:5.1f}%] "
                f"updated={st.updated} unchanged={st.unchanged} failed={st.failed} "
                f"({st.elapsed_seconds:.1f}s)",
                file=sys.stderr,
                flush=True,
            )

        stats = asyncio.run(
            updater.sync(
                laws_filter=args.laws or settings.sync_laws,
                force=args.force,
                progress_cb=on_progress,
            )
        )
        print(
            json.dumps(
                {"sync": stats.to_dict(), "database": db.get_status()},
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        db.close()


def serve_main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="deutsche-gesetze-mcp",
        description="Run the Deutsche Gesetze MCP server.",
    )
    parser.add_argument("--db", type=Path, default=None, help="Path to SQLite database")
    parser.add_argument(
        "--transport",
        choices=["streamable-http", "stdio"],
        default=None,
        help="MCP transport mode (default: streamable-http)",
    )
    parser.add_argument("--host", default=None, help="Bind host for HTTP transport")
    parser.add_argument("--port", type=int, default=None, help="Bind port for HTTP transport")
    parser.add_argument("--path", default=None, help="HTTP endpoint path (default: /mcp)")
    parser.add_argument(
        "--stateless",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run Streamable HTTP in stateless mode (default: True; pass --no-stateless or --stateful for sessions)",
    )
    parser.add_argument(
        "--stateful",
        action="store_true",
        help="Alias for --no-stateless (enable in-memory MCP session tracking)",
    )
    parser.add_argument(
        "--sync-on-startup",
        action="store_true",
        default=None,
        help="Run initial sync if the database is empty on startup",
    )
    parser.add_argument(
        "--auto-update-hours",
        type=float,
        default=None,
        help="Interval in hours for background incremental updates (0 disables)",
    )

    args = parser.parse_args(argv)
    overrides = {}
    if args.db is not None:
        overrides["db_path"] = args.db
    if args.transport is not None:
        overrides["transport"] = args.transport
    if args.host is not None:
        overrides["host"] = args.host
    if args.port is not None:
        overrides["port"] = args.port
    if args.path is not None:
        overrides["mcp_path"] = args.path
    if args.stateful:
        overrides["mcp_stateless"] = False
    elif args.stateless is not None:
        overrides["mcp_stateless"] = args.stateless
    if args.sync_on_startup is not None:
        overrides["sync_on_startup"] = args.sync_on_startup
    if args.auto_update_hours is not None:
        overrides["auto_update_interval_hours"] = args.auto_update_hours

    cfg = Settings(**overrides)

    # For stdio transport, never log to stdout (MCP protocol uses stdout)
    logging.basicConfig(
        level=logging.DEBUG if cfg.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    from deutsche_gesetze_mcp.server import run_server

    run_server(cfg)

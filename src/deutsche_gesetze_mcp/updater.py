"""Fast, incremental async HTTP/2 updater for gesetze-im-internet.de."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx

from deutsche_gesetze_mcp.config import settings
from deutsche_gesetze_mcp.database import LawDatabase
from deutsche_gesetze_mcp.xml_parser import (
    ParsedLaw,
    TocEntry,
    parse_law_xml,
    parse_law_zip,
    parse_toc_xml,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SyncStats:
    total_in_toc: int = 0
    selected: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    skipped_toc_unchanged: bool = False
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict[str, int | float | bool]:
        return {
            "total_in_toc": self.total_in_toc,
            "selected": self.selected,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "removed": self.removed,
            "failed": self.failed,
            "skipped_toc_unchanged": self.skipped_toc_unchanged,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
        }


def _normalize_filter_slug(raw: str) -> str:
    return raw.strip().lower().replace(" ", "_")


def _select_toc_entries(
    entries: list[TocEntry],
    laws_filter: list[str] | None,
) -> list[TocEntry]:
    if not laws_filter:
        return entries

    wanted = {_normalize_filter_slug(item) for item in laws_filter if item.strip()}
    wanted_raw = {item.strip().lower() for item in laws_filter if item.strip()}
    selected = [
        entry
        for entry in entries
        if entry.slug.lower() in wanted or entry.slug.lower() in wanted_raw
    ]
    return selected


async def _fetch_with_retries(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str] | None = None,
    max_retries: int = 3,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < max_retries - 1:
                await asyncio.sleep(0.5 * (2**attempt))
            else:
                raise
    assert last_exc is not None
    raise last_exc


class LawUpdater:
    """Downloads and incrementally synchronizes laws directly from gesetze-im-internet.de."""

    def __init__(
        self,
        db: LawDatabase,
        toc_url: str | None = None,
        max_concurrency: int | None = None,
        timeout: float | None = None,
        user_agent: str | None = None,
    ):
        self.db = db
        self.toc_url = toc_url or settings.toc_url
        self.max_concurrency = max(1, max_concurrency or settings.max_concurrency)
        self.timeout = timeout or settings.request_timeout_seconds
        self.user_agent = user_agent or settings.user_agent

    async def sync(
        self,
        laws_filter: list[str] | None = None,
        force: bool = False,
        progress_cb: Callable[[int, int, SyncStats], None] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> SyncStats:
        """Synchronize the local SQLite database with gesetze-im-internet.de.

        Uses HTTP conditional requests (If-None-Match / If-Modified-Since) on both
        gii-toc.xml and every individual xml.zip so incremental updates only download
        laws that actually changed.
        """
        t0 = time.monotonic()
        stats = SyncStats()
        is_full_sync = not laws_filter

        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                http2=True,
                timeout=httpx.Timeout(self.timeout),
                headers={"User-Agent": self.user_agent},
                follow_redirects=True,
                limits=httpx.Limits(
                    max_connections=self.max_concurrency + 4,
                    max_keepalive_connections=self.max_concurrency,
                ),
            )

        try:
            # 1. Fetch gii-toc.xml (conditionally on full sync when DB already populated)
            toc_headers: dict[str, str] = {}
            if is_full_sync and not force and self.db.count_laws() > 0:
                prev_etag = self.db.get_meta("toc_etag")
                prev_lm = self.db.get_meta("toc_last_modified")
                if prev_etag:
                    toc_headers["If-None-Match"] = prev_etag
                if prev_lm:
                    toc_headers["If-Modified-Since"] = prev_lm

            toc_resp = await _fetch_with_retries(client, self.toc_url, headers=toc_headers)
            if toc_resp.status_code == 304:
                stats.skipped_toc_unchanged = True
                stats.elapsed_seconds = time.monotonic() - t0
                self.db.set_meta("last_sync_at", datetime.now(timezone.utc).isoformat())
                self.db.commit()
                return stats

            toc_resp.raise_for_status()
            toc_etag = toc_resp.headers.get("etag")
            toc_last_modified = toc_resp.headers.get("last-modified")

            all_entries = parse_toc_xml(toc_resp.content)
            stats.total_in_toc = len(all_entries)

            entries = _select_toc_entries(all_entries, laws_filter)
            stats.selected = len(entries)

            # Prune removed laws on full sync
            if is_full_sync and all_entries:
                valid_slugs = {e.slug for e in all_entries}
                stats.removed = self.db.delete_laws_not_in(valid_slugs)

            existing_headers = self.db.get_existing_law_headers()
            sem = asyncio.Semaphore(self.max_concurrency)

            async def fetch_one(
                entry: TocEntry,
            ) -> tuple[TocEntry, str, ParsedLaw | None, str | None, str | None, str | None]:
                req_headers: dict[str, str] = {}
                if not force and entry.slug in existing_headers:
                    etag, last_mod = existing_headers[entry.slug]
                    if etag:
                        req_headers["If-None-Match"] = etag
                    if last_mod:
                        req_headers["If-Modified-Since"] = last_mod

                async with sem:
                    try:
                        resp = await _fetch_with_retries(client, entry.xml_url, headers=req_headers)
                    except Exception as exc:
                        return entry, "failed", None, None, None, str(exc)

                if resp.status_code == 304:
                    return entry, "unchanged", None, None, None, None
                if resp.status_code == 404:
                    return entry, "failed", None, None, None, "HTTP 404"
                if resp.status_code != 200:
                    return entry, "failed", None, None, None, f"HTTP {resp.status_code}"

                try:
                    parsed = await asyncio.to_thread(
                        parse_law_zip,
                        resp.content,
                        slug=entry.slug,
                        toc_title=entry.title,
                        xml_url=entry.xml_url,
                    )
                except Exception as exc:
                    return entry, "failed", None, None, None, str(exc)

                return (
                    entry,
                    "updated",
                    parsed,
                    resp.headers.get("etag"),
                    resp.headers.get("last-modified"),
                    None,
                )

            tasks = [asyncio.create_task(fetch_one(entry)) for entry in entries]
            completed = 0
            pending_writes = 0

            for coro in asyncio.as_completed(tasks):
                entry, status, parsed, etag, last_mod, error = await coro
                completed += 1

                if status == "updated" and parsed is not None:
                    self.db.upsert_law(parsed, etag=etag, last_modified=last_mod, commit=False)
                    stats.updated += 1
                    pending_writes += 1
                    if pending_writes >= 50:
                        self.db.commit()
                        pending_writes = 0
                elif status == "unchanged":
                    stats.unchanged += 1
                else:
                    stats.failed += 1
                    logger.warning("Failed to sync %s: %s", entry.slug, error)

                if progress_cb and (completed % 25 == 0 or completed == len(entries)):
                    stats.elapsed_seconds = time.monotonic() - t0
                    progress_cb(completed, len(entries), stats)

            if pending_writes > 0:
                self.db.commit()

            now = datetime.now(timezone.utc).isoformat()
            self.db.set_meta("last_sync_at", now)
            # Only cache TOC ETag on a clean full sync so partial/errored runs re-check TOC
            if is_full_sync and stats.failed == 0:
                if toc_etag:
                    self.db.set_meta("toc_etag", toc_etag)
                if toc_last_modified:
                    self.db.set_meta("toc_last_modified", toc_last_modified)
            self.db.commit()

            stats.elapsed_seconds = time.monotonic() - t0
            return stats
        finally:
            if owns_client:
                await client.aclose()


def import_local_xml_dir(db: LawDatabase, folder: Path) -> SyncStats:
    """Import already-downloaded gesetze-im-internet XML files from a local directory."""
    t0 = time.monotonic()
    stats = SyncStats()
    xml_files = sorted(Path(folder).rglob("*.xml"))
    stats.total_in_toc = len(xml_files)
    stats.selected = len(xml_files)

    pending = 0
    for xml_path in xml_files:
        slug = xml_path.parent.name if xml_path.stem == xml_path.parent.name else xml_path.stem
        try:
            parsed = parse_law_xml(xml_path.read_bytes(), slug=slug)
            db.upsert_law(parsed, commit=False)
            stats.updated += 1
            pending += 1
            if pending >= 50:
                db.commit()
                pending = 0
        except Exception as exc:
            stats.failed += 1
            logger.warning("Failed to import %s: %s", xml_path, exc)

    if pending > 0:
        db.commit()
    db.set_meta("last_sync_at", datetime.now(timezone.utc).isoformat())
    db.commit()

    stats.elapsed_seconds = time.monotonic() - t0
    return stats

"""Persistent SQLite + FTS5 storage and query engine for German federal laws."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from deutsche_gesetze_mcp.german_search import (
    build_fts_queries,
    build_snippet,
    normalize_for_fts,
)
from deutsche_gesetze_mcp.xml_parser import (
    GII_BASE_URL,
    ParsedLaw,
    extract_absatz,
    filter_section_content,
    normalize_section_query,
)

SCHEMA_VERSION = 3
DEFAULT_MAX_CHARS = 20_000


class LawDatabase:
    """SQLite + FTS5 database storing parsed German laws and HTTP sync metadata."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sync_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS laws (
                slug TEXT PRIMARY KEY,
                jurabk TEXT NOT NULL,
                amtabk TEXT,
                kurzue TEXT,
                langue TEXT NOT NULL,
                toc_title TEXT NOT NULL,
                doknr TEXT,
                builddate TEXT,
                ausfertigung_datum TEXT,
                fundstelle TEXT,
                stand TEXT,
                xml_url TEXT NOT NULL,
                etag TEXT,
                last_modified TEXT,
                updated_at TEXT NOT NULL,
                section_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS law_aliases (
                alias_lower TEXT NOT NULL,
                slug TEXT NOT NULL,
                PRIMARY KEY (alias_lower, slug),
                FOREIGN KEY (slug) REFERENCES laws(slug) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_law_aliases_alias ON law_aliases(alias_lower);

            CREATE TABLE IF NOT EXISTS sections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                law_slug TEXT NOT NULL,
                position INTEGER NOT NULL,
                enbez TEXT NOT NULL,
                norm_key TEXT NOT NULL,
                norm_type TEXT NOT NULL,
                title TEXT,
                gliederung TEXT,
                doknr TEXT,
                url TEXT NOT NULL,
                content TEXT NOT NULL,
                footnotes TEXT,
                FOREIGN KEY (law_slug) REFERENCES laws(slug) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_sections_law_key ON sections(law_slug, norm_key);
            CREATE INDEX IF NOT EXISTS idx_sections_law_pos ON sections(law_slug, position);
            """
        )

        self.conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
                section_id UNINDEXED,
                law_slug UNINDEXED,
                jurabk UNINDEXED,
                enbez,
                title,
                gliederung,
                content,
                tokenize='unicode61'
            )
            """
        )

        self.set_meta("schema_version", str(SCHEMA_VERSION))
        self.conn.commit()

    # --- Sync metadata helpers ---

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str | None) -> None:
        if value is None:
            self.conn.execute("DELETE FROM sync_meta WHERE key = ?", (key,))
        else:
            self.conn.execute(
                "INSERT INTO sync_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_existing_law_headers(self) -> dict[str, tuple[str | None, str | None]]:
        """Return {slug: (etag, last_modified)} for all currently stored laws."""
        rows = self.conn.execute("SELECT slug, etag, last_modified FROM laws").fetchall()
        return {row["slug"]: (row["etag"], row["last_modified"]) for row in rows}

    # --- Write operations ---

    def upsert_law(
        self,
        law: ParsedLaw,
        etag: str | None = None,
        last_modified: str | None = None,
        commit: bool = True,
    ) -> None:
        """Atomically insert or replace a law, its aliases, sections, and FTS5 index."""
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.cursor()

        cur.execute("DELETE FROM sections_fts WHERE law_slug = ?", (law.slug,))
        cur.execute("DELETE FROM sections WHERE law_slug = ?", (law.slug,))
        cur.execute("DELETE FROM law_aliases WHERE slug = ?", (law.slug,))

        cur.execute(
            """
            INSERT INTO laws (
                slug, jurabk, amtabk, kurzue, langue, toc_title,
                doknr, builddate, ausfertigung_datum, fundstelle, stand,
                xml_url, etag, last_modified, updated_at, section_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                jurabk = excluded.jurabk,
                amtabk = excluded.amtabk,
                kurzue = excluded.kurzue,
                langue = excluded.langue,
                toc_title = excluded.toc_title,
                doknr = excluded.doknr,
                builddate = excluded.builddate,
                ausfertigung_datum = excluded.ausfertigung_datum,
                fundstelle = excluded.fundstelle,
                stand = excluded.stand,
                xml_url = excluded.xml_url,
                etag = excluded.etag,
                last_modified = excluded.last_modified,
                updated_at = excluded.updated_at,
                section_count = excluded.section_count
            """,
            (
                law.slug,
                law.jurabk,
                law.amtabk,
                law.kurzue,
                law.langue,
                law.toc_title,
                law.doknr,
                law.builddate,
                law.ausfertigung_datum,
                law.fundstelle,
                law.stand,
                law.xml_url,
                etag,
                last_modified,
                now,
                len(law.sections),
            ),
        )

        if law.aliases:
            cur.executemany(
                "INSERT OR IGNORE INTO law_aliases (alias_lower, slug) VALUES (?, ?)",
                [(alias.lower(), law.slug) for alias in law.aliases],
            )

        if law.sections:
            fts_rows: list[tuple[int, str, str, str, str, str, str]] = []
            for s in law.sections:
                cur.execute(
                    """
                    INSERT INTO sections (
                        law_slug, position, enbez, norm_key, norm_type,
                        title, gliederung, doknr, url, content, footnotes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        law.slug,
                        s.position,
                        s.enbez,
                        s.norm_key,
                        s.norm_type,
                        s.title,
                        s.gliederung,
                        s.doknr,
                        s.url,
                        s.content,
                        s.footnotes,
                    ),
                )
                sec_id = int(cur.lastrowid)
                fts_rows.append(
                    (
                        sec_id,
                        law.slug,
                        law.jurabk,
                        normalize_for_fts(s.enbez),
                        normalize_for_fts(s.title),
                        normalize_for_fts(s.gliederung),
                        normalize_for_fts(s.content),
                    )
                )

            cur.executemany(
                """
                INSERT INTO sections_fts (
                    section_id, law_slug, jurabk, enbez, title, gliederung, content
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                fts_rows,
            )

        if commit:
            self.conn.commit()

    def delete_laws_not_in(self, valid_slugs: set[str]) -> int:
        """Delete laws that are no longer present in gii-toc.xml."""
        existing = {
            row["slug"] for row in self.conn.execute("SELECT slug FROM laws").fetchall()
        }
        to_delete = existing - valid_slugs
        if not to_delete:
            return 0

        cur = self.conn.cursor()
        for slug in to_delete:
            cur.execute("DELETE FROM sections_fts WHERE law_slug = ?", (slug,))
            cur.execute("DELETE FROM laws WHERE slug = ?", (slug,))
        self.conn.commit()
        return len(to_delete)

    def commit(self) -> None:
        self.conn.commit()

    # --- Query operations ---

    def count_laws(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM laws").fetchone()
        return int(row["cnt"]) if row else 0

    def get_status(self) -> dict[str, Any]:
        law_count = self.count_laws()
        sec_row = self.conn.execute("SELECT COUNT(*) AS cnt FROM sections").fetchone()
        section_count = int(sec_row["cnt"]) if sec_row else 0
        db_size_bytes = (
            self.db_path.stat().st_size
            if str(self.db_path) != ":memory:" and self.db_path.exists()
            else 0
        )
        return {
            "db_path": str(self.db_path),
            "law_count": law_count,
            "section_count": section_count,
            "db_size_mb": round(db_size_bytes / (1024 * 1024), 2),
            "last_sync_at": self.get_meta("last_sync_at"),
            "toc_last_modified": self.get_meta("toc_last_modified"),
            "toc_etag": self.get_meta("toc_etag"),
        }

    def resolve_law(self, law_query: str) -> dict[str, Any] | None:
        """Resolve a law code/slug/abbreviation (e.g. 'BGB', 'SGB V', 'GOZ', 'GOÄ', 'StVO') to its DB row."""
        key = " ".join(law_query.strip().split()).lower()
        if not key:
            return None

        # 1. Direct slug match
        row = self.conn.execute("SELECT * FROM laws WHERE lower(slug) = ?", (key,)).fetchone()
        if row:
            return dict(row)

        # 2. Alias match (prefer laws with more sections & newer enactment date if multiple share an alias)
        row = self.conn.execute(
            """
            SELECT l.* FROM law_aliases a
            JOIN laws l ON l.slug = a.slug
            WHERE a.alias_lower = ?
            ORDER BY l.section_count DESC, COALESCE(l.ausfertigung_datum, '') DESC, length(l.slug) ASC
            LIMIT 1
            """,
            (key,),
        ).fetchone()
        if row:
            return dict(row)

        # 3. Exact short/full title match (e.g. 'Grundgesetz', 'Bürgerliches Gesetzbuch')
        row = self.conn.execute(
            """
            SELECT * FROM laws
            WHERE lower(kurzue) = ? OR lower(langue) = ?
            ORDER BY section_count DESC, COALESCE(ausfertigung_datum, '') DESC
            LIMIT 1
            """,
            (key, key),
        ).fetchone()
        if row:
            return dict(row)

        return None

    def find_laws(self, query: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        """List laws or search across abbreviations (slug/jurabk/amtabk/aliases) AND titles (kurzue/langue)."""
        if not query or not query.strip():
            rows = self.conn.execute(
                """
                SELECT slug, jurabk, amtabk, kurzue, langue, stand, section_count
                FROM laws
                ORDER BY jurabk ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [self._format_law_summary(dict(r)) for r in rows]

        q = " ".join(query.strip().split()).lower()
        alias_hits = {
            r["slug"]
            for r in self.conn.execute(
                "SELECT slug FROM law_aliases WHERE alias_lower = ?",
                (q,),
            ).fetchall()
        }

        rows = self.conn.execute(
            """
            SELECT slug, jurabk, amtabk, kurzue, langue, stand, section_count
            FROM laws
            """
        ).fetchall()

        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            d = dict(row)
            codes = [
                c.lower()
                for c in (d["slug"], d["jurabk"], d["amtabk"])
                if c
            ]
            titles = [
                t.lower()
                for t in (d["kurzue"], d["langue"])
                if t
            ]

            score = 0.0
            if d["slug"] in alias_hits or q in codes:
                score = 100.0
            elif any(c.startswith(q) for c in codes):
                score = 92.0
            elif any(q in t for t in titles):
                score = 88.0
            else:
                code_score = max((fuzz.QRatio(q, c) for c in codes), default=0.0)
                title_score = max((fuzz.WRatio(q, t) for t in titles), default=0.0)
                if len(q) <= 4:
                    score = max(code_score, title_score * 0.85)
                else:
                    score = max(code_score, title_score)

            if score >= 60.0:
                scored.append((score, d))

        scored.sort(key=lambda item: (item[0], item[1]["section_count"]), reverse=True)
        results = []
        for score, d in scored[:limit]:
            summary = self._format_law_summary(d)
            summary["score"] = round(score, 1)
            results.append(summary)
        return results

    def _format_law_summary(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "code": row["jurabk"],
            "amtabk": row["amtabk"],
            "slug": row["slug"],
            "short_title": row["kurzue"],
            "title": row["langue"],
            "stand": row["stand"],
            "section_count": row["section_count"],
            "url": f"{GII_BASE_URL}/{row['slug']}/index.html",
        }

    def get_law_toc(self, law_query: str) -> dict[str, Any]:
        """Return metadata and ordered table of contents for a law."""
        law = self.resolve_law(law_query)
        if not law:
            suggestions = self.find_laws(law_query, limit=5)
            raise KeyError(
                f"Law '{law_query}' not found. Did you mean: "
                + ", ".join(f"{s['code']} ({s['slug']})" for s in suggestions)
                if suggestions
                else f"Law '{law_query}' not found."
            )

        rows = self.conn.execute(
            """
            SELECT enbez, title, gliederung, norm_type, url, length(content) AS chars
            FROM sections
            WHERE law_slug = ?
            ORDER BY position ASC
            """,
            (law["slug"],),
        ).fetchall()

        return {
            "law": law["jurabk"],
            "amtabk": law["amtabk"],
            "slug": law["slug"],
            "title": law["langue"],
            "short_title": law["kurzue"],
            "ausfertigung_datum": law["ausfertigung_datum"],
            "fundstelle": law["fundstelle"],
            "stand": law["stand"],
            "url": f"{GII_BASE_URL}/{law['slug']}/index.html",
            "section_count": len(rows),
            "sections": [
                {
                    "enbez": r["enbez"],
                    "title": r["title"],
                    "gliederung": r["gliederung"],
                    "type": r["norm_type"],
                    "chars": r["chars"],
                    "url": r["url"],
                }
                for r in rows
            ],
        }

    def get_section(
        self,
        law_query: str,
        section_query: str,
        absatz: str | None = None,
        *,
        query: str | None = None,
        offset: int = 0,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> dict[str, Any]:
        """Retrieve a specific paragraph, article, or annex.

        Supports:
        - Standard paragraphs ('823', '§ 823', '14a'), articles ('Art 1', '1'),
          composite citations ('Art 229 § 1'), and annexes ('Anlage 1', 'Anhang').
        - Optional `absatz` extraction (e.g. '1', '2a').
        - Optional in-section `query` filtering for huge tabular/catalog sections
          (e.g. GOZ Anlage 1 Ziffer '1040', RVG '2300', BKatV 'Tabelle 2', EStG § 3).
        - Safe pagination (`offset`, `max_chars`) to avoid context-window overflow on huge annexes.
        """
        law = self.resolve_law(law_query)
        if not law:
            suggestions = self.find_laws(law_query, limit=5)
            hint = (
                " Similar laws: " + ", ".join(f"{s['code']} ({s['slug']})" for s in suggestions)
                if suggestions
                else ""
            )
            raise KeyError(f"Law '{law_query}' not found.{hint}")

        norm_key, preferred_type = normalize_section_query(section_query)
        if not norm_key:
            raise KeyError("Empty section/paragraph identifier.")

        # 1. Exact norm_key match
        candidates = self.conn.execute(
            """
            SELECT * FROM sections
            WHERE law_slug = ? AND norm_key = ?
            ORDER BY CASE WHEN norm_type = ? THEN 0 ELSE 1 END, position ASC
            """,
            (law["slug"], norm_key, preferred_type or ""),
        ).fetchall()

        # 2. Fallback: exact case-insensitive enbez match
        if not candidates:
            clean_enbez = " ".join(section_query.strip().split()).lower()
            candidates = self.conn.execute(
                """
                SELECT * FROM sections
                WHERE law_slug = ? AND lower(enbez) = ?
                ORDER BY position ASC
                """,
                (law["slug"], clean_enbez),
            ).fetchall()

        # 3. Fallback: title match (e.g. 'Tabelle 2' in BKatV or 'Gebührenverzeichnis' in GOZ)
        if not candidates:
            clean_q = " ".join(section_query.strip().split()).lower()
            candidates = self.conn.execute(
                """
                SELECT * FROM sections
                WHERE law_slug = ? AND lower(COALESCE(title, '')) LIKE ?
                ORDER BY position ASC
                LIMIT 10
                """,
                (law["slug"], f"%{clean_q}%"),
            ).fetchall()

        if not candidates:
            nearby = self.conn.execute(
                """
                SELECT enbez, title FROM sections
                WHERE law_slug = ? AND (norm_key LIKE ? OR lower(enbez) LIKE ?)
                ORDER BY position ASC
                LIMIT 10
                """,
                (law["slug"], f"%{norm_key}%", f"%{norm_key}%"),
            ).fetchall()
            hint = (
                " Similar sections: " + ", ".join(r["enbez"] for r in nearby)
                if nearby
                else ""
            )
            raise KeyError(
                f"Section '{section_query}' not found in {law['jurabk']} ({law['slug']}).{hint}"
            )

        # If multiple sections share an enbez (e.g. BKatV's 4 'Anhang's) and `query` matches one title, pick it!
        chosen_idx = 0
        if len(candidates) > 1 and query and query.strip():
            q_low = query.strip().lower()
            for idx, cand in enumerate(candidates):
                if q_low in (cand["title"] or "").lower():
                    chosen_idx = idx
                    break

        sec = dict(candidates[chosen_idx])
        text = sec["content"]

        result: dict[str, Any] = {
            "law": law["jurabk"],
            "slug": law["slug"],
            "law_title": law["langue"],
            "stand": law["stand"],
            "paragraph": sec["enbez"],
            "norm_key": sec["norm_key"],
            "name": sec["title"],
            "gliederung": sec["gliederung"],
            "url": sec["url"],
        }

        if absatz is not None and absatz.strip():
            extracted, available = extract_absatz(text, absatz)
            if extracted is None:
                avail_str = ", ".join(available) if available else "none"
                raise KeyError(
                    f"Absatz '{absatz}' not found in {law['jurabk']} {sec['enbez']}. "
                    f"Available: {avail_str}"
                )
            result["absatz"] = absatz.strip().lstrip("(").rstrip(")")
            text = extracted

        if query is not None and query.strip():
            filtered, match_count = filter_section_content(text, query)
            result["filter_query"] = query.strip()
            result["filter_matches"] = match_count
            text = filtered if match_count > 0 else ""

        # Apply clean character-based pagination if the text exceeds max_chars or offset > 0
        total_chars = len(text)
        safe_offset = max(0, offset)
        safe_max = max(500, max_chars) if max_chars > 0 else total_chars

        if safe_offset > 0 or (max_chars > 0 and total_chars > safe_max):
            end = min(total_chars, safe_offset + safe_max)
            # Try to break cleanly at a newline near the end
            if end < total_chars:
                nl = text.rfind("\n", safe_offset + int(safe_max * 0.7), end)
                if nl > safe_offset:
                    end = nl
            sliced = text[safe_offset:end]
            result["text"] = sliced
            result["truncated"] = end < total_chars
            result["total_chars"] = total_chars
            result["offset"] = safe_offset
            if end < total_chars:
                result["next_offset"] = end
                result["hint"] = (
                    f"Section is {total_chars} chars long and was truncated. "
                    f"Pass `query` to filter specific rows/items inside this section "
                    f"(e.g. a fee code or keyword), or pass `offset={end}` to read the next chunk."
                )
        else:
            result["text"] = text

        if len(candidates) > 1:
            result["additional_matches"] = [
                {
                    "enbez": c["enbez"],
                    "title": c["title"],
                    "gliederung": c["gliederung"],
                    "url": c["url"],
                }
                for idx, c in enumerate(candidates)
                if idx != chosen_idx
            ]

        return result

    def _run_fts_query(
        self,
        fts_expr: str,
        resolved_slugs: list[str],
        limit: int,
    ) -> list[sqlite3.Row]:
        params: list[Any] = [fts_expr]
        where_clauses = ["sections_fts MATCH ?"]

        if resolved_slugs:
            placeholders = ", ".join("?" for _ in resolved_slugs)
            where_clauses.append(f"sections_fts.law_slug IN ({placeholders})")
            params.extend(resolved_slugs)

        params.append(limit)

        sql = f"""
            SELECT
                s.id AS section_id,
                s.law_slug,
                l.jurabk,
                s.enbez,
                s.title,
                s.gliederung,
                s.content,
                s.url,
                l.langue AS law_title
            FROM sections_fts
            JOIN laws AS l ON l.slug = sections_fts.law_slug
            JOIN sections AS s ON s.id = sections_fts.section_id
            WHERE {' AND '.join(where_clauses)}
            ORDER BY bm25(sections_fts, 0.0, 0.0, 0.0, 2.0, 5.0, 1.0, 1.0)
            LIMIT ?
        """
        return self.conn.execute(sql, params).fetchall()

    def search(
        self,
        query: str,
        laws: list[str] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """German-stemmed full-text BM25 search with compound-prefix & OR fallbacks."""
        parsed = build_fts_queries(query)
        if not parsed.exact_fts:
            return []

        resolved_slugs: list[str] = []
        if laws:
            for code in laws:
                resolved = self.resolve_law(code)
                if not resolved:
                    suggestions = self.find_laws(code, limit=5)
                    hint = (
                        " Similar laws: " + ", ".join(f"{s['code']} ({s['slug']})" for s in suggestions)
                        if suggestions
                        else ""
                    )
                    raise KeyError(f"Law '{code}' not found.{hint}")
                resolved_slugs.append(resolved["slug"])

        safe_limit = max(1, min(limit, 100))
        collected: list[sqlite3.Row] = []
        seen_ids: set[int] = set()

        def _append_rows(rows: list[sqlite3.Row]) -> None:
            for row in rows:
                sid = int(row["section_id"])
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    collected.append(row)
                    if len(collected) >= safe_limit:
                        break

        # Tier 1: Exact German-stemmed query (respects quotes, AND/OR/NOT, *)
        try:
            _append_rows(self._run_fts_query(parsed.exact_fts, resolved_slugs, safe_limit))
        except sqlite3.OperationalError:
            normalized_phrase = normalize_for_fts(query)
            if normalized_phrase:
                try:
                    _append_rows(
                        self._run_fts_query(f'"{normalized_phrase}"', resolved_slugs, safe_limit)
                    )
                except sqlite3.OperationalError:
                    return []

        # Tier 2: Prefix expansion for German compound words (e.g. Schadensersatz -> Schadensersatzpflicht)
        if len(collected) < safe_limit and parsed.prefix_fts:
            try:
                _append_rows(self._run_fts_query(parsed.prefix_fts, resolved_slugs, safe_limit))
            except sqlite3.OperationalError:
                pass

        # Tier 3: Relax multi-term implicit-AND queries to OR (ranked by BM25) if still empty
        if not collected and parsed.relaxed_or_fts:
            try:
                _append_rows(self._run_fts_query(parsed.relaxed_or_fts, resolved_slugs, safe_limit))
            except sqlite3.OperationalError:
                pass

        results: list[dict[str, Any]] = []
        for r in collected:
            results.append(
                {
                    "law": r["jurabk"],
                    "slug": r["law_slug"],
                    "law_title": r["law_title"],
                    "paragraph": r["enbez"],
                    "title": r["title"] or None,
                    "gliederung": r["gliederung"] or None,
                    "match": build_snippet(
                        r["content"],
                        parsed.highlight_exact_stems,
                        parsed.highlight_prefix_stems,
                    ),
                    "url": r["url"] or f"{GII_BASE_URL}/{r['law_slug']}/index.html",
                }
            )
        return results

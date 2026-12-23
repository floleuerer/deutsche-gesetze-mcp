"""Direct XML parser for official gesetze-im-internet.de XML packages (gii-toc.xml & xml.zip)."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from urllib.parse import urlparse


GII_BASE_URL = "https://www.gesetze-im-internet.de"

_PARAGRAPH_ENBEZ_RE = re.compile(r"^§\s*(?P<num>\d+[a-zA-Z]*)$")
_ARTICLE_ENBEZ_RE = re.compile(r"^Art\.?\s*(?P<num>\d+[a-zA-Z]*)$", re.IGNORECASE)
_ART_PARA_RE = re.compile(
    r"^Art\.?\s*(?P<art>\d+[a-zA-Z]*)\s*§\s*(?P<para>\d+[a-zA-Z]*)$",
    re.IGNORECASE,
)
_ABSATZ_RE = re.compile(r"^\((?P<num>\d+[a-zA-Z]?)\)(?:\s+|$)")
_URL_UNSAFE_RE = re.compile(r"[^a-zA-Z0-9-]")
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
_TRAILING_ARABIC_RE = re.compile(r"^(.+?[\s_])(\d+)$")
_TRAILING_YEAR_RE = re.compile(r"^(.+?)[\s_]+((?:18|19|20)\d{2})$")

_ARABIC_TO_ROMAN = {
    1: "i", 2: "ii", 3: "iii", 4: "iv", 5: "v",
    6: "vi", 7: "vii", 8: "viii", 9: "ix", 10: "x",
    11: "xi", 12: "xii", 13: "xiii", 14: "xiv", 15: "xv",
    16: "xvi", 17: "xvii", 18: "xviii", 19: "xix", 20: "xx",
}

_UMLAUT_ASCII = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


@dataclass(slots=True)
class TocEntry:
    slug: str
    title: str
    xml_url: str


@dataclass(slots=True)
class ParsedSection:
    position: int
    enbez: str
    norm_key: str
    norm_type: str  # "paragraph" | "article" | "anlage" | "other"
    title: str | None
    gliederung: str | None
    doknr: str | None
    url: str
    content: str
    footnotes: str | None = None


@dataclass(slots=True)
class ParsedLaw:
    slug: str
    jurabk: str
    amtabk: str | None
    kurzue: str | None
    langue: str
    toc_title: str
    doknr: str | None
    builddate: str | None
    ausfertigung_datum: str | None
    fundstelle: str | None
    stand: str | None
    xml_url: str
    aliases: list[str] = field(default_factory=list)
    sections: list[ParsedSection] = field(default_factory=list)


def parse_toc_xml(xml_bytes: bytes) -> list[TocEntry]:
    """Parse gii-toc.xml into a deduplicated list of TocEntry items."""
    root = ET.fromstring(xml_bytes)
    entries: list[TocEntry] = []
    seen: set[str] = set()

    for item in root.findall("item"):
        title_el = item.find("title")
        link_el = item.find("link")
        if link_el is None or not link_el.text:
            continue

        raw_link = link_el.text.strip()
        xml_url = re.sub(r"^http://", "https://", raw_link)
        parsed = urlparse(xml_url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2:
            continue
        slug = parts[0].strip()
        slug_lower = slug.lower()
        if not slug_lower or slug_lower in seen:
            continue
        seen.add(slug_lower)

        title = (title_el.text or "").strip() if title_el is not None else slug
        entries.append(TocEntry(slug=slug, title=title, xml_url=xml_url))

    return entries


def build_section_page_slug(
    enbez: str,
    own_article_prefix: str | None = None,
) -> str | None:
    """Compute the base HTML page filename stem on gesetze-im-internet.de (without .html)."""
    clean_enbez = enbez.strip()
    if not clean_enbez or clean_enbez.startswith("(") or " bis " in clean_enbez:
        return None

    if own_article_prefix:
        # e.g. own_article_prefix='Art 229', enbez='§ 1' -> 'art_229__1'
        prefix_slug = _URL_UNSAFE_RE.sub("_", own_article_prefix.strip()).lower()
        enbez_slug = _URL_UNSAFE_RE.sub("_", clean_enbez).lower()
        return f"{prefix_slug}{enbez_slug}"

    return _URL_UNSAFE_RE.sub("_", clean_enbez).lower()


def build_section_url(
    slug: str,
    enbez: str,
    law_doknr: str | None = None,
    norm_doknr: str | None = None,
    *,
    own_article_prefix: str | None = None,
    duplicate_index: int = 0,
) -> str:
    """Build the canonical gesetze-im-internet.de HTML URL for a norm."""
    page_slug = build_section_page_slug(enbez, own_article_prefix=own_article_prefix)
    if not page_slug:
        if law_doknr and norm_doknr:
            return f"{GII_BASE_URL}/{slug}/{law_doknr}.html#{norm_doknr}"
        return f"{GII_BASE_URL}/{slug}/index.html"

    if duplicate_index > 0:
        page_slug = f"{page_slug}_{duplicate_index}"
    return f"{GII_BASE_URL}/{slug}/{page_slug}.html"


def classify_enbez(enbez: str) -> tuple[str, str]:
    """Return (norm_type, norm_key) for an <enbez> string."""
    clean = _WHITESPACE_RE.sub(" ", enbez.strip())

    m = _ART_PARA_RE.match(clean)
    if m:
        return "paragraph", f"art {m.group('art').lower()} § {m.group('para').lower()}"

    m = _PARAGRAPH_ENBEZ_RE.match(clean)
    if m:
        return "paragraph", m.group("num").lower()

    m = _ARTICLE_ENBEZ_RE.match(clean)
    if m:
        return "article", m.group("num").lower()

    lower = clean.lower()
    if lower.startswith("anlage") or lower.startswith("anhang"):
        return "anlage", lower

    if "§" in clean:
        return "paragraph", lower

    if lower.startswith("art"):
        return "article", lower

    return "other", lower


def normalize_section_query(query: str) -> tuple[str, str | None]:
    """Normalize a user-provided section identifier (e.g. '§ 823', '823', 'Art. 229 § 1', 'Anlage 1').

    Returns (normalized_key, optional_preferred_type).
    """
    q = _WHITESPACE_RE.sub(" ", query.strip())
    if not q:
        return "", None

    m = _ART_PARA_RE.match(q)
    if m:
        return f"art {m.group('art').lower()} § {m.group('para').lower()}", "paragraph"

    m = _PARAGRAPH_ENBEZ_RE.match(q)
    if m:
        return m.group("num").lower(), "paragraph"

    m = _ARTICLE_ENBEZ_RE.match(q)
    if m:
        return m.group("num").lower(), "article"

    if q.lower().startswith("anlage") or q.lower().startswith("anhang"):
        return q.lower(), "anlage"

    # Bare number/alphanumeric like "823" or "14a" — works for both § and Art
    if re.match(r"^\d+[a-zA-Z]*$", q):
        return q.lower(), None

    return q.lower(), None


def extract_absatz(content: str, absatz: str) -> tuple[str | None, list[str]]:
    """Extract a specific Absatz (e.g. '1', '2a') from rendered section text.

    Returns (extracted_text_or_None, list_of_available_absatz_numbers).
    """
    target = absatz.strip().lstrip("(").rstrip(")").lower()
    blocks = content.split("\n\n")

    available: list[str] = []
    matched_blocks: list[str] = []
    capturing = False

    for block in blocks:
        stripped = block.strip()
        m = _ABSATZ_RE.match(stripped)
        if m:
            num = m.group("num")
            available.append(num)
            if capturing:
                break
            if num.lower() == target:
                capturing = True
                matched_blocks.append(stripped)
        elif capturing:
            matched_blocks.append(stripped)

    if matched_blocks:
        return "\n\n".join(matched_blocks), available

    # Fallback: line-by-line scan for single-newline separated Absätze
    lines = content.splitlines()
    available_lines: list[str] = []
    matched_lines: list[str] = []
    capturing = False

    for line in lines:
        stripped = line.strip()
        m = _ABSATZ_RE.match(stripped)
        if m:
            num = m.group("num")
            available_lines.append(num)
            if capturing:
                break
            if num.lower() == target:
                capturing = True
                matched_lines.append(line)
        elif capturing:
            matched_lines.append(line)

    if matched_lines:
        return "\n".join(matched_lines).strip(), available_lines

    return None, available or available_lines


def filter_section_content(content: str, query: str) -> tuple[str, int]:
    """Filter a large section (e.g. GOZ/GOÄ/RVG/BKatV Anlage or EStG § 3) to matching blocks/rows.

    Preserves enclosing Markdown headings (`### ...`) and table headers (`| ... |` + `| --- |`)
    so matching rows remain completely self-explanatory.

    Returns (filtered_text, match_count).
    """
    needle = query.strip().lower()
    if not needle:
        return content, 0

    terms = [t for t in needle.split() if t]

    def matches(text: str) -> bool:
        low = text.lower()
        return all(t in low for t in terms)

    blocks = content.split("\n\n")
    out_blocks: list[str] = []
    pending_headings: list[str] = []
    match_count = 0

    for block in blocks:
        stripped = block.strip()
        if not stripped:
            continue

        # Track section headings so we can emit them right above matching content
        if stripped.startswith("#"):
            # Heading itself might match (e.g. searching for "Prophylaktische Leistungen")
            if matches(stripped):
                for h in pending_headings:
                    out_blocks.append(h)
                pending_headings = []
                out_blocks.append(stripped)
                match_count += 1
            else:
                # Keep recent heading stack (up to 3 consecutive headings, like A. / Title / Allgemeine Bestimmungen)
                pending_headings = (pending_headings + [stripped])[-3:]
            continue

        # Markdown table block: filter row-by-row while preserving header + separator
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[0].startswith("|") and lines[1].startswith("| ---"):
            header = lines[:2]
            matched_rows = [row for row in lines[2:] if matches(row)]
            if matched_rows:
                if pending_headings:
                    out_blocks.extend(pending_headings)
                    pending_headings = []
                out_blocks.append("\n".join(header + matched_rows))
                match_count += len(matched_rows)
            continue

        # Regular text / list block
        if matches(stripped):
            if pending_headings:
                out_blocks.extend(pending_headings)
                pending_headings = []
            # If it's a long multi-item list (e.g. EStG § 3 with 70 items), narrow to matching list items
            if len(stripped) > 2500 and len(lines) > 10:
                matched_lines = [ln for ln in lines if matches(ln)]
                if matched_lines:
                    out_blocks.append("\n".join(matched_lines))
                    match_count += len(matched_lines)
                    continue
            out_blocks.append(stripped)
            match_count += 1

    return "\n\n".join(out_blocks), match_count


def _clean_inline_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text)


def _element_plain_text(el: ET.Element | None, skip_tags: set[str] | None = None) -> str:
    """Extract plain text from an element, converting <BR/> to spaces and skipping specified tags."""
    if el is None:
        return ""
    skip = skip_tags or set()
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        tag = node.tag.lower()
        if tag in skip:
            return
        if tag == "br":
            parts.append(" ")
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(el)
    return _WHITESPACE_RE.sub(" ", "".join(parts)).strip()


def _strip_outer_emphasis(text: str) -> str:
    t = text.strip()
    while (t.startswith("**") and t.endswith("**") and len(t) > 4) or (
        t.startswith("*") and t.endswith("*") and len(t) > 2
    ):
        if t.startswith("**") and t.endswith("**"):
            t = t[2:-2].strip()
        elif t.startswith("*") and t.endswith("*"):
            t = t[1:-1].strip()
    return t


def _render_inline(node: ET.Element, slug: str = "") -> str:
    """Render inline XML children of a block element cleanly."""
    parts: list[str] = []
    if node.text:
        parts.append(_clean_inline_text(node.text))

    for child in node:
        tag = child.tag.lower()
        if tag == "br":
            parts.append("\n")
        elif tag == "b":
            inner = _strip_outer_emphasis(_render_inline(child, slug=slug))
            if inner:
                parts.append(f"**{inner}**")
        elif tag in ("i", "u"):
            inner = _strip_outer_emphasis(_render_inline(child, slug=slug))
            if inner:
                parts.append(f"*{inner}*")
        elif tag == "sup":
            inner = _render_inline(child, slug=slug).strip()
            if inner:
                parts.append(f"^{inner}")
        elif tag == "sub":
            inner = _render_inline(child, slug=slug).strip()
            if inner:
                parts.append(f"_{inner}")
        elif tag in ("sp", "nb", "noindex", "small", "f", "abwformat", "ident", "split", "revision"):
            inner = _render_inline(child, slug=slug)
            if inner:
                parts.append(inner)
        elif tag == "quoter":
            parts.append("„")
        elif tag == "accolade":
            pass
        elif tag == "file":
            src = child.attrib.get("SRC") or child.attrib.get("src") or ""
            ftype = (child.attrib.get("Type") or child.attrib.get("type") or "file").upper()
            if src:
                file_url = f"{GII_BASE_URL}/{slug}/{src}" if slug else src
                parts.append(f"[{ftype}-Anlage: {file_url}]")
        elif tag == "fnr":
            fn_id = child.attrib.get("ID") or child.attrib.get("id")
            if fn_id:
                parts.append(f"[^{fn_id}]")
        elif tag == "img":
            alt = child.attrib.get("ALT") or child.attrib.get("SRC") or "Bild"
            parts.append(f"[Abbildung: {alt}]")
        elif tag == "dl":
            rendered_dl = _render_dl(child, indent=0, slug=slug)
            if rendered_dl:
                parts.append(f"\n{rendered_dl}\n")
        elif tag == "table":
            rendered_tbl = _render_table(child, slug=slug)
            if rendered_tbl:
                parts.append(f"\n\n{rendered_tbl}\n\n")
        elif tag == "toc":
            rendered_toc = _render_content_element(child, slug=slug)
            if rendered_toc:
                parts.append(f"\n\n{rendered_toc}\n\n")
        elif tag == "pre":
            raw = "".join(child.itertext()).strip("\n")
            if raw.strip():
                parts.append(f"\n{raw}\n")
        elif tag == "title":
            inner = _strip_outer_emphasis(_element_plain_text(child, skip_tags={"fnr"}))
            if inner:
                parts.append(f"\n\n### {inner}\n\n")
        elif tag == "subtitle":
            inner = _strip_outer_emphasis(_element_plain_text(child, skip_tags={"fnr"}))
            if inner:
                parts.append(f"\n\n#### {inner}\n\n")
        elif tag == "kommentar":
            inner = _element_plain_text(child)
            if inner:
                if not (inner.startswith("(") and inner.endswith(")")):
                    inner = f"({inner})"
                parts.append(f"\n{inner}\n")
        elif tag in ("footnotes", "fnarea"):
            pass  # Handled separately at norm level
        else:
            parts.append(_render_inline(child, slug=slug))

        if child.tail:
            parts.append(_clean_inline_text(child.tail))

    text = "".join(parts)
    lines = [line.rstrip() for line in text.splitlines()]
    cleaned: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                cleaned.append("")
        else:
            blank_run = 0
            cleaned.append(line)
    return "\n".join(cleaned).strip()


def _render_dl(dl_el: ET.Element, indent: int = 0, slug: str = "") -> str:
    """Render a legal definition list (<DL><DT>1.</DT><DD><LA>...</LA></DD></DL>)."""
    prefix = "  " * indent
    lines: list[str] = []
    current_dt = ""

    for child in dl_el:
        tag = child.tag.lower()
        if tag == "dt":
            current_dt = _element_plain_text(child)
        elif tag == "dd":
            la_blocks: list[str] = []
            for dd_child in child:
                dd_tag = dd_child.tag.lower()
                if dd_tag == "la":
                    la_blocks.append(_render_la(dd_child, indent=indent + 1, slug=slug))
                elif dd_tag == "dl":
                    la_blocks.append(_render_dl(dd_child, indent=indent + 1, slug=slug))
                elif dd_tag == "table":
                    la_blocks.append(_render_table(dd_child, slug=slug))
                else:
                    txt = _render_inline(dd_child, slug=slug)
                    if txt:
                        la_blocks.append(txt)

            if not la_blocks:
                txt = _render_inline(child, slug=slug)
                if txt:
                    la_blocks.append(txt)

            body = "\n".join(b for b in la_blocks if b)
            marker = f"{current_dt} " if current_dt else "- "
            if body:
                body_lines = body.splitlines()
                lines.append(f"{prefix}{marker}{body_lines[0].lstrip()}")
                for extra in body_lines[1:]:
                    lines.append(extra if extra.startswith("  ") else f"{prefix}  {extra}")
            elif current_dt:
                lines.append(f"{prefix}{current_dt}")
            current_dt = ""

    return "\n".join(lines)


def _render_la(la_el: ET.Element, indent: int = 1, slug: str = "") -> str:
    """Render an <LA> element inside <DD>, supporting nested <DL> lists."""
    parts: list[str] = []
    if la_el.text:
        t = _clean_inline_text(la_el.text).strip()
        if t:
            parts.append(t)

    for child in la_el:
        tag = child.tag.lower()
        if tag == "dl":
            nested = _render_dl(child, indent=indent, slug=slug)
            if nested:
                parts.append(f"\n{nested}")
        elif tag == "table":
            tbl = _render_table(child, slug=slug)
            if tbl:
                parts.append(f"\n{tbl}")
        elif tag == "br":
            parts.append("\n")
        else:
            inner = _render_inline(child, slug=slug).strip()
            if inner:
                parts.append(f" {inner}" if parts and not parts[-1].endswith("\n") else inner)

        if child.tail:
            tail = _clean_inline_text(child.tail).strip()
            if tail:
                parts.append(
                    f"\n{'  ' * (indent - 1)}{tail}"
                    if parts and "\n" in parts[-1]
                    else f" {tail}"
                )

    return "".join(parts).strip()


def _render_table_cell(entry_el: ET.Element, slug: str = "") -> str:
    """Render a CALS <entry> cell into single-line Markdown-table-safe text."""
    # Preserve multi-paragraph / list cells with compact separators instead of breaking table lines
    raw = _render_inline(entry_el, slug=slug)
    if not raw:
        raw = _element_plain_text(entry_el)
    # Collapse newlines inside table cells to '; ' or ' ' cleanly
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    cell = " / ".join(lines) if len(lines) > 1 else (lines[0] if lines else "")
    return cell.replace("|", "\\|")


def _render_tgroup_rows(
    row_elements: list[ET.Element],
    col_count: int,
    col_map: dict[str, int],
    slug: str = "",
) -> list[list[str]]:
    """Expand CALS <row> elements into an aligned 2D grid respecting colname, namest/nameend, and morerows."""
    grid: list[list[str]] = []
    # active_rowspans[col_idx] = remaining_rows_to_occupy
    active_rowspans: dict[int, int] = {}

    for row_el in row_elements:
        entries = row_el.findall("entry")
        if not entries:
            continue

        row_cells: list[str | None] = [None] * col_count
        # Reserve columns occupied by active morerows from prior rows
        for c_idx in list(active_rowspans.keys()):
            if c_idx < col_count:
                row_cells[c_idx] = ""
            active_rowspans[c_idx] -= 1
            if active_rowspans[c_idx] <= 0:
                del active_rowspans[c_idx]

        cursor = 0
        for entry in entries:
            # Advance cursor past already occupied cells
            while cursor < len(row_cells) and row_cells[cursor] is not None:
                cursor += 1

            colname = entry.attrib.get("colname")
            namest = entry.attrib.get("namest")
            nameend = entry.attrib.get("nameend")

            if namest and namest in col_map:
                start_col = col_map[namest]
                end_col = col_map.get(nameend or namest, start_col)
                if end_col < start_col:
                    end_col = start_col
            elif colname and colname in col_map:
                start_col = col_map[colname]
                end_col = start_col
            else:
                start_col = cursor
                end_col = start_col

            # Grow row if XML exceeds declared cols
            if end_col >= len(row_cells):
                row_cells.extend([None] * (end_col - len(row_cells) + 1))

            text = _render_table_cell(entry, slug=slug)
            row_cells[start_col] = text
            for span_c in range(start_col + 1, end_col + 1):
                if row_cells[span_c] is None:
                    row_cells[span_c] = ""

            morerows_raw = entry.attrib.get("morerows")
            if morerows_raw:
                try:
                    more = int(morerows_raw)
                except ValueError:
                    more = 0
                if more > 0:
                    for span_c in range(start_col, end_col + 1):
                        active_rowspans[span_c] = max(active_rowspans.get(span_c, 0), more)

            cursor = end_col + 1

        grid.append([c if c is not None else "" for c in row_cells])

    return grid


def _render_table(table_el: ET.Element, slug: str = "") -> str:
    """Render a CALS XML <table> to a properly aligned Markdown table."""
    blocks: list[str] = []

    tgroups = table_el.findall(".//tgroup")
    if not tgroups:
        tgroups = [table_el]

    for tgroup in tgroups:
        colspecs = tgroup.findall("colspec")
        col_map: dict[str, int] = {}
        for idx, cs in enumerate(colspecs):
            name = cs.attrib.get("colname")
            colnum_raw = cs.attrib.get("colnum")
            if colnum_raw and colnum_raw.isdigit():
                c_idx = max(0, int(colnum_raw) - 1)
            else:
                c_idx = idx
            if name:
                col_map[name] = c_idx

        try:
            declared_cols = int(tgroup.attrib.get("cols", "0"))
        except ValueError:
            declared_cols = 0
        col_count = max(declared_cols, len(colspecs), (max(col_map.values()) + 1) if col_map else 1)

        thead = tgroup.find("thead")
        tbody = tgroup.find("tbody")

        header_rows = (
            _render_tgroup_rows(thead.findall("row"), col_count, col_map, slug=slug)
            if thead is not None
            else []
        )
        body_parent = tbody if tbody is not None else tgroup
        body_rows = _render_tgroup_rows(body_parent.findall("row"), col_count, col_map, slug=slug)

        all_rows = header_rows + body_rows
        if not all_rows:
            continue

        final_cols = max(len(r) for r in all_rows)

        def fmt_row(r: list[str]) -> str:
            padded = r + [""] * (final_cols - len(r))
            return "| " + " | ".join(padded) + " |"

        rows_md: list[str] = []
        if header_rows:
            # If thead has multiple rows (stacked headers), merge non-empty cells or emit first as header
            if len(header_rows) == 1:
                rows_md.append(fmt_row(header_rows[0]))
                rows_md.append("| " + " | ".join(["---"] * final_cols) + " |")
            else:
                merged = [
                    " / ".join(
                        part for part in (r[c] if c < len(r) else "" for r in header_rows) if part
                    )
                    for c in range(final_cols)
                ]
                rows_md.append(fmt_row(merged))
                rows_md.append("| " + " | ".join(["---"] * final_cols) + " |")
        else:
            rows_md.append(fmt_row(body_rows[0]))
            rows_md.append("| " + " | ".join(["---"] * final_cols) + " |")
            body_rows = body_rows[1:]

        for r in body_rows:
            rows_md.append(fmt_row(r))

        blocks.append("\n".join(rows_md))

    return "\n\n".join(blocks)


def _render_content_element(content_el: ET.Element | None, slug: str = "") -> str:
    """Render a <Content> element containing <P>, <table>, <DL>, <Title>, <TOC>, <FILE>, etc."""
    if content_el is None:
        return ""

    blocks: list[str] = []
    for child in content_el:
        tag = child.tag.lower()
        if tag == "p":
            rendered = _render_inline(child, slug=slug)
            if rendered:
                blocks.append(rendered)
        elif tag == "dl":
            rendered = _render_dl(child, indent=0, slug=slug)
            if rendered:
                blocks.append(rendered)
        elif tag == "table":
            rendered = _render_table(child, slug=slug)
            if rendered:
                blocks.append(rendered)
        elif tag == "toc":
            rendered = _render_content_element(child, slug=slug)
            if rendered:
                blocks.append(rendered)
        elif tag == "file":
            src = child.attrib.get("SRC") or child.attrib.get("src") or ""
            ftype = (child.attrib.get("Type") or child.attrib.get("type") or "file").upper()
            if src:
                file_url = f"{GII_BASE_URL}/{slug}/{src}" if slug else src
                blocks.append(f"[{ftype}-Anlage: {file_url}]")
        elif tag == "title":
            rendered = _strip_outer_emphasis(_element_plain_text(child, skip_tags={"fnr"}))
            if rendered:
                blocks.append(f"### {rendered}")
        elif tag == "subtitle":
            rendered = _strip_outer_emphasis(_element_plain_text(child, skip_tags={"fnr"}))
            if rendered:
                blocks.append(f"#### {rendered}")
        elif tag == "kommentar":
            rendered = _element_plain_text(child)
            if rendered:
                if not (rendered.startswith("(") and rendered.endswith(")")):
                    rendered = f"({rendered})"
                blocks.append(rendered)
        elif tag == "pre":
            raw = "".join(child.itertext()).strip("\n")
            if raw.strip():
                blocks.append(raw)
        elif tag in ("br", "footnotes", "fnarea", "accolade"):
            continue
        else:
            rendered = _render_inline(child, slug=slug)
            if rendered:
                blocks.append(rendered)

    return "\n\n".join(blocks).strip()


def _render_footnotes(text_el: ET.Element | None) -> str:
    """Extract inline <Footnotes><Footnote ID="..."> elements from <text>."""
    if text_el is None:
        return ""
    notes: list[str] = []
    for fn in text_el.findall(".//Footnote"):
        fn_id = fn.attrib.get("ID") or fn.attrib.get("id") or ""
        fn_text = _element_plain_text(fn)
        if fn_text:
            prefix = f"[^{fn_id}]: " if fn_id else ""
            notes.append(f"{prefix}{fn_text}")
    return "\n".join(notes)


def _generate_aliases(slug: str, jurabks: list[str], amtabks: list[str]) -> list[str]:
    """Build rich, deduplicated aliases including year-stripped, Roman-numeral, and ASCII-umlaut forms."""
    alias_set: set[str] = set()

    def add_forms(raw: str) -> None:
        v = _WHITESPACE_RE.sub(" ", raw.strip()).lower()
        if not v:
            return
        candidates = {v}
        ascii_v = v.translate(_UMLAUT_ASCII)
        if ascii_v != v:
            candidates.add(ascii_v)

        for c in list(candidates):
            if "_" in c:
                candidates.add(c.replace("_", " "))
                candidates.add(c.replace("_", ""))
            if " " in c:
                candidates.add(c.replace(" ", "_"))
                candidates.add(c.replace(" ", ""))
        alias_set.update(candidates)

    for raw_alias in [slug, *jurabks, *amtabks]:
        clean = _WHITESPACE_RE.sub(" ", raw_alias.strip())
        if not clean:
            continue
        add_forms(clean)

        # Year-stripped alias: e.g. 'GOZ 1987' -> 'goz', 'GOÄ 1982' -> 'goä'/'goae', 'AO 1977' -> 'ao'
        m_year = _TRAILING_YEAR_RE.match(clean)
        if m_year and len(m_year.group(1).strip()) >= 2:
            add_forms(m_year.group(1))

        # Arabic -> Roman numeral alias: e.g. 'SGB 5' -> 'sgb v', 'SGB 12' -> 'sgb xii'
        m_num = _TRAILING_ARABIC_RE.match(clean.lower())
        if m_num:
            num_val = int(m_num.group(2))
            if num_val in _ARABIC_TO_ROMAN:
                add_forms(f"{m_num.group(1)}{_ARABIC_TO_ROMAN[num_val]}")

        # Einführungsgesetz inversion: GII uses 'BGBEG', 'StPOEG', 'ZPOEG' while lawyers say 'EGBGB', 'EGStPO', 'EGZPO'
        low_clean = clean.lower()
        if low_clean.endswith("eg") and len(low_clean) >= 5 and " " not in low_clean and "_" not in low_clean:
            add_forms(f"eg{low_clean[:-2]}")

    return sorted(alias_set)


def parse_law_xml(
    xml_bytes: bytes,
    slug: str,
    toc_title: str = "",
    xml_url: str = "",
) -> ParsedLaw:
    """Parse a single gesetze-im-internet.de law XML document into structured data."""
    root = ET.fromstring(xml_bytes)
    law_doknr = root.attrib.get("doknr")
    builddate = root.attrib.get("builddate")

    norms = root.findall("norm")
    if not norms:
        raise ValueError(f"XML for '{slug}' contains no <norm> elements")

    doc_meta = norms[0].find("metadaten")

    jurabks: list[str] = []
    amtabks: list[str] = []
    kurzue: str | None = None
    langue: str = toc_title or slug
    ausfertigung_datum: str | None = None
    fundstelle: str | None = None
    stand_parts: list[str] = []

    if doc_meta is not None:
        jurabks = [
            _element_plain_text(el)
            for el in doc_meta.findall("jurabk")
            if _element_plain_text(el)
        ]
        amtabks = [
            _element_plain_text(el)
            for el in doc_meta.findall("amtabk")
            if _element_plain_text(el)
        ]
        kurzue_el = doc_meta.find("kurzue")
        if kurzue_el is not None:
            kurzue = _element_plain_text(kurzue_el, skip_tags={"fnr"}) or None

        langue_el = doc_meta.find("langue")
        if langue_el is not None:
            parsed_langue = _element_plain_text(langue_el, skip_tags={"fnr"})
            if parsed_langue:
                langue = parsed_langue

        ausf_el = doc_meta.find("ausfertigung-datum")
        if ausf_el is not None and ausf_el.text:
            ausfertigung_datum = ausf_el.text.strip()

        fs_el = doc_meta.find("fundstelle")
        if fs_el is not None:
            periodikum = _element_plain_text(fs_el.find("periodikum"))
            zitstelle = _element_plain_text(fs_el.find("zitstelle"))
            fs = " ".join(p for p in (periodikum, zitstelle) if p)
            if fs:
                fundstelle = fs

        for stand_el in doc_meta.findall("standangabe"):
            kommentar = _element_plain_text(stand_el.find("standkommentar"))
            if kommentar:
                stand_parts.append(kommentar)

    primary_jurabk = jurabks[0] if jurabks else (amtabks[0] if amtabks else slug.upper())
    primary_amtabk = amtabks[0] if amtabks else None
    stand = "; ".join(stand_parts) if stand_parts else None
    aliases = _generate_aliases(slug, jurabks, amtabks)

    gliederung_levels: dict[int, str] = {}
    sections: list[ParsedSection] = []
    seen_page_slugs: dict[str, int] = {}
    position = 0

    for norm in norms[1:]:
        meta = norm.find("metadaten")
        if meta is None:
            continue

        own_gl_bez: str | None = None
        gl = meta.find("gliederungseinheit")
        if gl is not None:
            kennzahl = _element_plain_text(gl.find("gliederungskennzahl"))
            bez = _element_plain_text(gl.find("gliederungsbez"))
            gl_titel = _element_plain_text(gl.find("gliederungstitel"), skip_tags={"fnr"})
            if bez and bez != "-":
                own_gl_bez = bez

            if kennzahl:
                depth = len(kennzahl)
                for k in list(gliederung_levels.keys()):
                    if k >= depth:
                        del gliederung_levels[k]

                label_parts = [p for p in (bez, gl_titel) if p and p != "-"]
                if label_parts:
                    gliederung_levels[depth] = " - ".join(label_parts)

        enbez_el = meta.find("enbez")
        if enbez_el is None:
            continue
        raw_enbez = _element_plain_text(enbez_el)
        if not raw_enbez:
            continue

        if raw_enbez.lower() in ("inhaltsübersicht", "inhaltsverzeichnis"):
            continue

        # Multi-article laws (e.g. EGBGB: own <gliederungsbez>Art 229</gliederungsbez> + <enbez>§ 1</enbez>)
        own_article_prefix: str | None = None
        display_enbez = raw_enbez
        if (
            own_gl_bez
            and _ARTICLE_ENBEZ_RE.match(own_gl_bez)
            and _PARAGRAPH_ENBEZ_RE.match(raw_enbez)
        ):
            own_article_prefix = own_gl_bez
            display_enbez = f"{own_gl_bez} {raw_enbez}"

        titel_el = meta.find("titel")
        title = _element_plain_text(titel_el, skip_tags={"fnr"}) if titel_el is not None else None
        title = title or None

        textdaten = norm.find("textdaten")
        content = ""
        footnotes: str | None = None

        if textdaten is not None:
            text_el = textdaten.find("text")
            if text_el is not None:
                content = _render_content_element(text_el.find("Content"), slug=slug)
                inline_fn = _render_footnotes(text_el)
                if inline_fn:
                    content = f"{content}\n\n{inline_fn}".strip() if content else inline_fn

            fn_el = textdaten.find("fussnoten")
            if fn_el is not None:
                fn_text = _render_content_element(fn_el.find("Content"), slug=slug)
                if fn_text:
                    footnotes = fn_text

        norm_type, norm_key = classify_enbez(display_enbez)
        norm_doknr = norm.attrib.get("doknr")

        # Deduplicate adjacent identical Gliederung labels (e.g. 'Art 233 > Art 233')
        gl_parts: list[str] = []
        for _, label in sorted(gliederung_levels.items()):
            if not gl_parts or gl_parts[-1] != label:
                gl_parts.append(label)
        gliederung = " > ".join(gl_parts) if gl_parts else None

        # Compute exact URL including duplicate counter (_1, _2, ...) for repeated enbez like BKatV Anhang
        base_page_slug = build_section_page_slug(raw_enbez, own_article_prefix=own_article_prefix)
        dup_idx = 0
        if base_page_slug:
            dup_idx = seen_page_slugs.get(base_page_slug, 0)
            seen_page_slugs[base_page_slug] = dup_idx + 1

        url = build_section_url(
            slug,
            raw_enbez,
            law_doknr=law_doknr,
            norm_doknr=norm_doknr,
            own_article_prefix=own_article_prefix,
            duplicate_index=dup_idx,
        )

        position += 1
        sections.append(
            ParsedSection(
                position=position,
                enbez=display_enbez,
                norm_key=norm_key,
                norm_type=norm_type,
                title=title,
                gliederung=gliederung,
                doknr=norm_doknr,
                url=url,
                content=content,
                footnotes=footnotes,
            )
        )

    # Fallback for 1-norm laws (e.g. notices or non-BGBl-III ordinances where all text/footnotes live in norms[0])
    if not sections:
        td0 = norms[0].find("textdaten")
        if td0 is not None:
            txt0 = _render_content_element(td0.find("text/Content"), slug=slug)
            fn0 = _render_content_element(td0.find("fussnoten/Content"), slug=slug)
            combined = txt0 or fn0
            if combined:
                sections.append(
                    ParsedSection(
                        position=1,
                        enbez="Hinweis",
                        norm_key="hinweis",
                        norm_type="other",
                        title=kurzue or langue,
                        gliederung=None,
                        doknr=law_doknr,
                        url=f"{GII_BASE_URL}/{slug}/index.html",
                        content=combined,
                        footnotes=fn0 if txt0 else None,
                    )
                )

    return ParsedLaw(
        slug=slug,
        jurabk=primary_jurabk,
        amtabk=primary_amtabk,
        kurzue=kurzue,
        langue=langue,
        toc_title=toc_title or langue,
        doknr=law_doknr,
        builddate=builddate,
        ausfertigung_datum=ausfertigung_datum,
        fundstelle=fundstelle,
        stand=stand,
        xml_url=xml_url or f"{GII_BASE_URL}/{slug}/xml.zip",
        aliases=aliases,
        sections=sections,
    )


def parse_law_zip(
    zip_bytes: bytes,
    slug: str,
    toc_title: str = "",
    xml_url: str = "",
) -> ParsedLaw:
    """Extract and parse the XML file inside a gesetze-im-internet.de xml.zip archive."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        xml_names = [
            name
            for name in zf.namelist()
            if name.lower().endswith(".xml") and not name.startswith("__MACOSX/")
        ]
        if not xml_names:
            raise ValueError(f"No .xml file found in zip archive for '{slug}'")
        xml_names.sort(key=lambda n: (n.startswith("_"), len(n)))
        xml_bytes = zf.read(xml_names[0])

    return parse_law_xml(xml_bytes, slug=slug, toc_title=toc_title, xml_url=xml_url)

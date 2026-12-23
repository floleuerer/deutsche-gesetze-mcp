"""German-specific text normalization, stemming, FTS5 query building, and snippet highlighting.

Uses Snowball's German2 stemmer (pure Python, lightweight) to normalize German umlauts
(ä/ö/ü <-> ae/oe/ue), ß <-> ss, and morphological inflections inside the FTS5 search index
without ever modifying the stored official law texts in the `sections` table.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from functools import lru_cache

import snowballstemmer

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_QUERY_TOKEN_RE = re.compile(r'"[^"]*"|[^\s]+')
_WS_RE = re.compile(r"\s+")

_BOOL_OPERATORS = frozenset({"AND", "OR", "NOT"})
_MIN_AUTO_PREFIX_LEN = 4

_thread_local = threading.local()


def _get_stemmer():
    stemmer = getattr(_thread_local, "german_stemmer", None)
    if stemmer is None:
        stemmer = snowballstemmer.stemmer("german")
        _thread_local.german_stemmer = stemmer
    return stemmer


@lru_cache(maxsize=65536)
def stem_word(word: str) -> str:
    """Lowercase and stem a single German word (thread-safe, cached).

    Snowball's German2 algorithm folds ä/ö/ü and ae/oe/ue as well as ß -> ss
    and strips German inflectional suffixes while keeping numbers untouched.
    """
    lowered = word.lower()
    if not lowered or lowered.isdigit():
        return lowered
    return _get_stemmer().stemWord(lowered)


def normalize_for_fts(text: str | None) -> str:
    """Tokenize and German-stem text for indexing into the FTS5 virtual table."""
    if not text:
        return ""
    return " ".join(stem_word(m.group(0)) for m in _WORD_RE.finditer(text))


@dataclass(frozen=True)
class ParsedSearchQuery:
    """Multi-tier FTS5 queries and highlight stems derived from a user search query."""

    exact_fts: str
    prefix_fts: str | None
    relaxed_or_fts: str | None
    highlight_exact_stems: frozenset[str]
    highlight_prefix_stems: frozenset[str]


def _clean_operator_sequence(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Ensure valid FTS5 operator placement (no leading/trailing/consecutive operators)."""
    cleaned: list[tuple[str, str]] = []
    for kind, val in items:
        if kind == "op":
            if not cleaned:
                continue
            if cleaned[-1][0] == "op":
                # In FTS5, `A AND NOT B` is invalid; `A NOT B` is valid.
                if val == "NOT" and cleaned[-1][1] == "AND":
                    cleaned[-1] = ("op", "NOT")
                continue
            cleaned.append((kind, val))
        else:
            cleaned.append((kind, val))

    while cleaned and cleaned[-1][0] == "op":
        cleaned.pop()
    return cleaned


def build_fts_queries(raw_query: str) -> ParsedSearchQuery:
    """Parse a raw query into tiered German-stemmed FTS5 queries.

    - Tier 1 (`exact_fts`): Exact German-stemmed tokens (respects quotes, AND/OR/NOT, `*`).
    - Tier 2 (`prefix_fts`): Expands plain stems (>= 4 chars, non-numeric) with `*` to match
      German compound words (e.g. `Schadensersatz` -> `Schadensersatzpflicht`).
    - Tier 3 (`relaxed_or_fts`): Relaxes multi-term implicit-AND queries to `OR` (ranked by BM25)
      if Tiers 1 & 2 find no hits.
    """
    raw_tokens = _QUERY_TOKEN_RE.findall(raw_query.strip())
    if not raw_tokens:
        return ParsedSearchQuery("", None, None, frozenset(), frozenset())

    exact_items: list[tuple[str, str]] = []
    prefix_items: list[tuple[str, str]] = []
    or_terms: list[str] = []

    highlight_exact: set[str] = set()
    highlight_prefix: set[str] = set()

    has_explicit_or = False
    has_explicit_not = False
    negating = False

    for tok in raw_tokens:
        if tok in _BOOL_OPERATORS:
            if tok == "OR":
                has_explicit_or = True
            elif tok == "NOT":
                has_explicit_not = True
            negating = tok == "NOT"
            exact_items.append(("op", tok))
            prefix_items.append(("op", tok))
            continue

        # Quoted phrase: keep exact stemmed phrase semantics
        if tok.startswith('"') and tok.endswith('"') and len(tok) >= 2:
            stems = [stem_word(w) for w in _WORD_RE.findall(tok[1:-1])]
            if not stems:
                continue
            phrase = '"' + " ".join(stems) + '"'
            exact_items.append(("term", phrase))
            prefix_items.append(("term", phrase))
            if not negating:
                highlight_exact.update(stems)
                or_terms.append(phrase)
            negating = False
            continue

        # Explicit prefix wildcard (e.g. Schadensersatz* or Kündigung*)
        if tok.endswith("*") and len(tok) > 1:
            stems = [stem_word(w) for w in _WORD_RE.findall(tok[:-1])]
            if not stems:
                continue
            if len(stems) == 1:
                expr = f"{stems[0]}*"
                exact_items.append(("term", expr))
                prefix_items.append(("term", expr))
                if not negating:
                    highlight_prefix.add(stems[0])
                    or_terms.append(expr)
            else:
                head = '"' + " ".join(stems[:-1]) + '"'
                tail = f"{stems[-1]}*"
                expr = f"({head} {tail})"
                exact_items.append(("term", expr))
                prefix_items.append(("term", expr))
                if not negating:
                    highlight_exact.update(stems[:-1])
                    highlight_prefix.add(stems[-1])
                    or_terms.append(expr)
            negating = False
            continue

        # Plain word or hyphenated compound (e.g. Schadensersatz, E-Mail-Versand, § 823)
        stems = [stem_word(w) for w in _WORD_RE.findall(tok)]
        if not stems:
            continue

        if len(stems) == 1:
            s = stems[0]
            exact_items.append(("term", s))
            if not negating and not s.isdigit() and len(s) >= _MIN_AUTO_PREFIX_LEN:
                p_expr = f"{s}*"
                prefix_items.append(("term", p_expr))
                highlight_exact.add(s)
                highlight_prefix.add(s)
                or_terms.append(p_expr)
            else:
                prefix_items.append(("term", s))
                if not negating:
                    highlight_exact.add(s)
                    or_terms.append(s)
        else:
            phrase = '"' + " ".join(stems) + '"'
            exact_items.append(("term", phrase))
            last = stems[-1]
            if not negating and not last.isdigit() and len(last) >= _MIN_AUTO_PREFIX_LEN:
                head = '"' + " ".join(stems[:-1]) + '"'
                p_expr = f"({head} {last}*)"
                prefix_items.append(("term", p_expr))
                highlight_exact.update(stems)
                highlight_prefix.add(last)
                or_terms.append(p_expr)
            else:
                prefix_items.append(("term", phrase))
                if not negating:
                    highlight_exact.update(stems)
                    or_terms.append(phrase)

        negating = False

    exact_clean = _clean_operator_sequence(exact_items)
    if not exact_clean:
        return ParsedSearchQuery("", None, None, frozenset(), frozenset())

    exact_fts = " ".join(val for _, val in exact_clean)

    prefix_fts: str | None = None
    if not has_explicit_not:
        prefix_clean = _clean_operator_sequence(prefix_items)
        candidate_prefix = " ".join(val for _, val in prefix_clean)
        if candidate_prefix and candidate_prefix != exact_fts:
            prefix_fts = candidate_prefix

    relaxed_or_fts: str | None = None
    unique_or_terms = list(dict.fromkeys(or_terms))
    if not has_explicit_or and not has_explicit_not and len(unique_or_terms) >= 2:
        relaxed_or_fts = " OR ".join(unique_or_terms)

    return ParsedSearchQuery(
        exact_fts=exact_fts,
        prefix_fts=prefix_fts,
        relaxed_or_fts=relaxed_or_fts,
        highlight_exact_stems=frozenset(highlight_exact),
        highlight_prefix_stems=frozenset(highlight_prefix),
    )


def _match_stem(
    word: str,
    exact_stems: frozenset[str],
    prefix_stems: frozenset[str],
) -> str | None:
    """Return the matched query stem key if `word` matches exact or prefix stems."""
    s = stem_word(word)
    if s in exact_stems:
        return s
    for p in prefix_stems:
        if s.startswith(p):
            return p
    return None


def build_snippet(
    content: str,
    exact_stems: frozenset[str],
    prefix_stems: frozenset[str],
    max_chars: int = 320,
) -> str:
    """Extract a concise excerpt from untouched German `content` with `**bold**` match highlights."""
    clean = _WS_RE.sub(" ", content).strip()
    if not clean:
        return ""

    # Scan for matching token spans; cap scanning on huge annexes once we have a match window.
    matches: list[tuple[int, int, str]] = []
    scan_limit: int | None = None
    for m in _WORD_RE.finditer(clean):
        if scan_limit is not None and m.start() > scan_limit:
            break
        key = _match_stem(m.group(0), exact_stems, prefix_stems)
        if key is not None:
            matches.append((m.start(), m.end(), key))
            if scan_limit is None and len(clean) > 20_000:
                scan_limit = m.start() + 4_000

    if not matches:
        if len(clean) <= max_chars:
            return clean
        cut = clean.rfind(" ", 0, max_chars)
        cut = cut if cut > max_chars // 2 else max_chars
        return clean[:cut].rstrip(" ,;:") + "..."

    # Pick the match cluster maximizing distinct matched stems, then total hits, within max_chars
    best_idx = 0
    best_score = (-1, -1)
    for i, (start_i, _, _) in enumerate(matches):
        window_end = start_i + max_chars
        seen_keys: set[str] = set()
        count = 0
        for j in range(i, len(matches)):
            if matches[j][0] > window_end:
                break
            seen_keys.add(matches[j][2])
            count += 1
        score = (len(seen_keys), count)
        if score > best_score:
            best_score = score
            best_idx = i

    anchor_start = matches[best_idx][0]
    anchor_end = matches[best_idx][1]

    # Center window around anchor with slight bias toward context after the first match
    lead = max(40, max_chars // 4)
    win_start = max(0, anchor_start - lead)
    win_end = min(len(clean), win_start + max_chars)
    if win_end - win_start < max_chars:
        win_start = max(0, win_end - max_chars)

    # Snap window edges to word boundaries (without cutting inside the anchor match)
    if win_start > 0:
        space = clean.find(" ", win_start, anchor_start)
        if space != -1:
            win_start = space + 1
    if win_end < len(clean):
        space = clean.rfind(" ", anchor_end, win_end)
        if space != -1:
            win_end = space

    # Highlight all matched spans inside [win_start, win_end]
    parts: list[str] = []
    cursor = win_start
    for m_start, m_end, _ in matches:
        if m_end <= win_start:
            continue
        if m_start >= win_end:
            break
        s = max(m_start, win_start)
        e = min(m_end, win_end)
        if s > cursor:
            parts.append(clean[cursor:s])
        parts.append(f"**{clean[s:e]}**")
        cursor = e
    if cursor < win_end:
        parts.append(clean[cursor:win_end])

    snippet = "".join(parts).strip()
    if win_start > 0:
        snippet = "..." + snippet
    if win_end < len(clean):
        snippet = snippet.rstrip(" ,;:") + "..."
    return snippet

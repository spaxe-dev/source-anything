#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""scout.py - keyless media scout for Source Anything.

Search four open media sources without API keys:
  - Wikimedia Commons (images + video)
  - Openverse (images)
  - Internet Archive (images + video)
  - NASA Image and Video Library (images + video)

Standard library only. Python 3.9+.

Examples:
  python3 scout.py "1966 World Cup final" --kind video
  python3 scout.py "cricket century" --kind video --source wikimedia,archive --json
  python3 scout.py "Apollo 11" --kind image --limit 5
  python3 scout.py "India vs Australia 2023 World Cup final" --query "2023 Cricket World Cup final" --kind video
  python3 scout.py --queries "Cricket World Cup final|cricket highlights" --kind video --json
  python3 scout.py "Apollo 11" --kind image --license-type commercial,modification
"""
from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

__version__ = "0.3.0"

SOURCES = ("wikimedia", "openverse", "archive", "nasa")
ALIASES = {"commons": "wikimedia", "ia": "archive", "internetarchive": "archive"}
DEFAULT_UA = "source-anything/0.3.0 (open-source agent skill; keyless media scout)"
NASA_GUIDELINES = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
USER_AGENT = os.environ.get("SOURCE_ANYTHING_UA", DEFAULT_UA)
MAX_RETRY_WAIT = 10.0
OPENVERSE_LICENSE_TYPES = ("all", "all-cc", "commercial", "modification")
MAX_EXPAND_LANGS = 4
SOURCE_PRIOR = {
    "wikimedia": 0.5,
    "nasa": 0.4,
    "openverse": 0.35,
    "archive": 0.25,
}

# English plus common French, Spanish, Portuguese, German, Italian and Dutch
# function words. Tokens are accent-folded before this check, so accented forms
# are listed in their folded spelling (fur, uber, ete, mas, sao, ...). List
# words stay significant on purpose (final, finale, world, cup, ...).
STOPWORDS = frozenset(
    """
    a an the and or but not no nor so than then as at by for from in into of off on onto out over per
    to up via with within without is am are was were be been being has have had having do does did
    doing done this that these those it its it's they them their there here we us our you your he him his
    she her i me my mine who whom whose which what when where why how all any both each few more most
    other some such only own same too very can will just should would could may might must about after
    before between during through under above below again further once vs v versus against
    le la les un une des du de et en au aux pour sur dans avec par ce cette ces se sa son ses qui que
    quoi dont ou est sont ete comme mais plus moins tres
    el la los las un una unos unas de del al a en y o u que por para con sin sobre entre se su sus es son
    fue ser como mas pero lo
    o a os as um uma uns umas de do da dos das em no na nos nas ao aos e ou que por para com sem sobre
    entre se seu sua seus suas foi sao como mas
    der die das den dem des ein eine einen einem einer eines und oder in im am an auf aus bei mit von zu
    zum zur fur uber unter vor nach zwischen ist sind war wurde werden sich als auch nicht
    il lo la i gli le un uno una di del dello della dei degli delle a al allo alla ai agli alle da dal
    dallo dalla dai dagli dalle nel nello nella nei negli nelle su sul sullo sulla sui sugli sulle con
    col coi per tra fra ed od che chi cui non si suo sua sono essere
    de het een en van in op voor met te is zijn dat die
    contre contra gegen
    """.split()
)


# --------------------------------------------------------------------------
# Text normalisation, query planning and ranking
# --------------------------------------------------------------------------

def normalize_text(text: Any) -> str:
    """Accent-fold, case-fold and collapse whitespace for matching."""
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return " ".join(value.casefold().split())


def tokenize(text: Any) -> list[str]:
    """Return significant Unicode word tokens (stopwords removed)."""
    return [
        token
        for token in re.findall(r"[^\W_]+", normalize_text(text), flags=re.UNICODE)
        if token not in STOPWORDS
    ]


def plan_queries(query: Any, extra_queries: Any = None) -> list[str]:
    """Flatten query and aliases/translations into deduped query variants.

    ``query`` may be a string or a sequence of strings; ``extra_queries`` is an
    optional string or sequence. ``|`` separates variants inside any item.
    Whitespace is normalised, order is preserved and duplicates are removed
    case-insensitively.
    """
    raw: list[Any] = []

    def add(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                add(item)
        elif isinstance(value, (set, frozenset)):
            for item in sorted(value, key=str):
                add(item)
        else:
            raw.append(value)

    add(query)
    add(extra_queries)
    planned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        for part in str(item).split("|"):
            cleaned = " ".join(part.split())
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key in seen:
                continue
            seen.add(key)
            planned.append(cleaned)
    return planned


def parse_langs(value: Any, max_langs: int = MAX_EXPAND_LANGS) -> list[str]:
    """Normalise comma-separated language codes (capped at ``max_langs``)."""
    if value is None:
        return []
    raw: list[str] = []
    if isinstance(value, str):
        raw = value.replace(";", ",").split(",")
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in sorted(value, key=str) if isinstance(value, (set, frozenset)) else value:
            if isinstance(item, str):
                raw.extend(item.replace(";", ",").split(","))
            elif item is not None:
                raw.append(str(item))
    else:
        raw = [str(value)]
    codes: list[str] = []
    for code in raw:
        code = str(code).strip().lower()
        if not re.fullmatch(r"[a-z]{2,8}(?:-[a-z0-9]{2,8})*", code):
            continue
        if code in codes:
            continue
        codes.append(code)
        if len(codes) >= max_langs:
            break
    return codes


def parse_lang_option(value: str) -> list[str]:
    """argparse type for --lang/--expand-langs."""
    langs = parse_langs(value)
    if not langs:
        raise argparse.ArgumentTypeError("expected comma-separated language codes such as fr,es")
    return langs


def parse_license_type(value: str) -> str:
    """argparse type for Openverse license_type values."""
    parts = [part.strip().lower() for part in str(value or "").split(",") if part.strip()]
    if not parts or any(part not in OPENVERSE_LICENSE_TYPES for part in parts):
        raise argparse.ArgumentTypeError(
            "license type must be a comma-separated list from: " + ", ".join(OPENVERSE_LICENSE_TYPES)
        )
    return ",".join(dict.fromkeys(parts))


def _query_token_sets(query: Any) -> list[list[str]]:
    token_sets: list[list[str]] = []
    for variant in plan_queries(query):
        tokens = tokenize(variant)
        if tokens and tokens not in token_sets:
            token_sets.append(tokens)
    return token_sets


def _token_present(token: str, tokens: list[str], joined: str) -> bool:
    if token in tokens:
        return True
    # Non-Latin scripts often have no spaces between words; allow substring
    # matches so CJK and inflected non-ASCII forms still count as hits.
    return any(ord(ch) > 127 for ch in token) and token in joined


def _best_match(
    token_sets: list[list[str]], title_text: Any, metadata_text: Any = ""
) -> tuple[float, float, int, float]:
    """Return (relevance, title_coverage, title_hits, metadata_coverage)."""
    title_tokens = tokenize(title_text)
    title_joined = " ".join(title_tokens)
    meta_tokens = tokenize(metadata_text)
    meta_joined = " ".join(meta_tokens)
    best = (0.0, 0.0, 0, 0.0)
    for tokens in token_sets:
        hits = sum(1 for token in tokens if _token_present(token, title_tokens, title_joined))
        coverage = hits / len(tokens)
        precision = hits / max(1, len(title_tokens))
        phrase = 1.0 if " ".join(tokens) in title_joined else 0.0
        meta_hits = sum(1 for token in tokens if _token_present(token, meta_tokens, meta_joined))
        meta_cov = meta_hits / len(tokens)
        meta_phrase = 1.0 if " ".join(tokens) in meta_joined else 0.0
        score = 3.0 * coverage + 2.0 * precision + phrase + 0.25 * meta_cov + 0.25 * meta_phrase
        candidate = (score, coverage, hits, meta_cov)
        if candidate > best:
            best = candidate
    return best


def _result_metadata_text(item: dict) -> str:
    parts: list[str] = []
    for key in ("description", "subject", "keywords", "provider", "author"):
        value = item.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend(str(part) for part in value if part)
        elif value:
            parts.append(str(value))
    return " ".join(parts)


def rank_open_results(
    results: list[dict],
    query: Any,
    *,
    min_coverage: float = 0.0,
    limit: Optional[int] = None,
) -> list[dict]:
    """Rank open-source results by source reliability and title/metadata relevance.

    ``query`` may be one string or a list/pipe-separated set of alias or
    translation variants; each result takes its best score across variants.
    ``min_coverage`` optionally drops items whose title contains less than that
    fraction of a variant's significant tokens (0 keeps everything). Items are
    returned as the same dicts, unmutated, with stable tie-breaking by input
    order. No fields are added, so callers keep their output schema.
    """
    token_sets = _query_token_sets(query)
    scored: list[tuple[float, int, dict]] = []
    for position, item in enumerate(results or []):
        if not isinstance(item, dict):
            continue
        relevance, coverage, _hits, _meta_cov = _best_match(
            token_sets, item.get("title") or "", _result_metadata_text(item)
        )
        if min_coverage > 0 and coverage + 1e-9 < float(min_coverage):
            continue
        prior = SOURCE_PRIOR.get(str(item.get("source") or "").strip().lower(), 0.0)
        scored.append((relevance + prior, position, item))
    scored.sort(key=lambda triple: (-triple[0], triple[1]))
    ranked = [item for _score, _position, item in scored]
    if limit is not None:
        ranked = ranked[: max(0, int(limit))]
    return ranked


def _canonical_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return text.lower().rstrip("/")
    if not parts.scheme or not parts.netloc:
        return text.lower().rstrip("/")
    path = parts.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _result_key(item: dict) -> tuple:
    media = _canonical_url(item.get("media_url")) if item.get("media_url") else ""
    if media:
        return ("media", media)
    page = _canonical_url(item.get("page_url")) if item.get("page_url") else ""
    if page:
        return ("page", page)
    title = " ".join(tokenize(item.get("title") or ""))
    return ("title", str(item.get("source") or ""), str(item.get("kind") or ""), title)


def dedupe_results(results: list[dict]) -> list[dict]:
    """Drop duplicate merged hits, keeping the first occurrence.

    Identity prefers the media URL, then the page URL, then source+kind+title.
    Input dicts are returned unchanged.
    """
    seen: set[tuple] = set()
    unique: list[dict] = []
    for item in results or []:
        if not isinstance(item, dict):
            continue
        key = _result_key(item)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def _retry_after_seconds(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except Exception:  # noqa: BLE001 - malformed Retry-After is ignored
        return None


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(4096)
    except Exception:  # noqa: BLE001
        raw = b""
    finally:
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    detail = text
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key in ("detail", "message", "error"):
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("info") or value.get("message") or value.get("code")
                if value:
                    detail = str(value)
                    break
    detail = re.sub(r"\s+", " ", detail).strip()
    if len(detail) > 180:
        detail = detail[:179].rstrip() + "…"
    return detail


def get_json(url: str, timeout: int = 20, retries: int = 1, max_sleep: float = MAX_RETRY_WAIT) -> dict:
    """GET a JSON document with a polite User-Agent and bounded retry.

    Retries 429/5xx and transient network errors. A numeric or HTTP-date
    ``Retry-After`` is honoured when the wait is at most ``max_sleep``; a longer
    server-requested wait stops immediately and is reported in the error instead
    of sleeping or working around the limit.
    """
    last_error = "request failed"
    attempts = max(0, int(retries)) + 1
    for attempt in range(attempts):
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            netloc = urllib.parse.urlsplit(url).netloc
            headers = exc.headers or {}
            retry_header = None
            if hasattr(headers, "get"):
                retry_header = headers.get("Retry-After")
                if retry_header is None:
                    retry_header = headers.get("retry-after")
            retry_after = _retry_after_seconds(retry_header)
            detail = _http_error_detail(exc)
            last_error = f"HTTP {exc.code} from {netloc}"
            if detail:
                last_error += f": {detail}"
            if retry_after is not None:
                last_error += f" (retry after {retry_after:g}s)"
            can_retry = exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1
            if can_retry and retry_after is not None and retry_after > max_sleep:
                break
            if can_retry:
                delay = retry_after if retry_after is not None else min(float(max_sleep), 2.0 * (attempt + 1))
                time.sleep(max(0.0, delay))
                continue
            break
        except Exception as exc:  # noqa: BLE001 - report a short message to the caller
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts - 1:
                time.sleep(max(0.0, min(float(max_sleep), 1.5 * (attempt + 1))))
                continue
            break
    raise RuntimeError(last_error)


def clean_text(value, limit: Optional[int] = None) -> Optional[str]:
    """Flatten API values (strings, lists, {'value': ...}) into plain text."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("value") or value.get("text") or ""
    if isinstance(value, (list, tuple)):
        value = ", ".join(filter(None, (clean_text(item) for item in value)))
    if not isinstance(value, str):
        value = str(value)
    text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def result(**fields) -> dict:
    """Build a normalized result with stable keys."""
    item = {
        "source": None,
        "kind": None,
        "title": None,
        "page_url": None,
        "media_url": None,
        "thumbnail_url": None,
        "author": None,
        "license": "unknown — check the source page",
        "license_url": None,
        "provider": None,
        "date": None,
    }
    item.update(fields)
    return item


def interleave(groups: list[list[dict]], limit: int) -> list[dict]:
    """Round-robin merge so a mixed result is not all one media kind."""
    merged: list[dict] = []
    index = 0
    while len(merged) < limit and any(index < len(group) for group in groups):
        for group in groups:
            if index < len(group) and len(merged) < limit:
                merged.append(group[index])
        index += 1
    return merged


# --------------------------------------------------------------------------
# Wikimedia Commons
# --------------------------------------------------------------------------

def _wikimedia_search_term(query: str, kind: str) -> str:
    """Build a Commons CirrusSearch term with filetype and category support.

    ``category:"Name"`` and ``cat:Name`` are aliases for ``incategory:"Name"``.
    An explicit ``filetype:`` in the query is preserved; otherwise
    ``filetype:video`` (video) or ``filetype:bitmap`` (image) is appended.
    """
    term = " ".join(str(query or "").split())
    category = re.match(r"(?i)^(?:category|cat)\s*:\s*(.+)$", term)
    if category and not re.search(r"(?i)\b(?:incategory|deepcat)\s*:", term):
        name = category.group(1).strip().strip('"').strip("'")
        if name:
            term = f'incategory:"{name}"'
    if term and not re.search(r"(?i)\bfiletype\s*:", term):
        filetype = "video" if kind == "video" else "bitmap"
        term = f"{term} filetype:{filetype}"
    return term


def _wikimedia(kind: str, query: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "maxlag": "5",
        "generator": "search",
        "gsrsearch": _wikimedia_search_term(query, kind),
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "640",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)

    payload: dict = {}
    attempts = 3 if retries > 0 else 1
    for attempt in range(attempts):
        payload = get_json(url, timeout=timeout, retries=retries)
        error = payload.get("error") or {}
        if not error:
            break
        code = str(error.get("code", ""))
        if ("busy" in code or "rate" in code or code == "maxlag") and attempt < attempts - 1:
            time.sleep(1.5 * (attempt + 1))
            continue
        raise RuntimeError(f"Wikimedia API error: {code or 'unknown'}")
    else:
        raise RuntimeError("Wikimedia search stayed busy after repeated attempts")

    pages = (payload.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):  # formatversion=1 fallback
        pages = list(pages.values())
    pages.sort(key=lambda page: page.get("index", 0))

    items: list[dict] = []
    for page in pages[:limit]:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        mime = info.get("mime") or ""
        actual_kind = "video" if (kind == "video" or mime.startswith("video/")) else "image"
        title = clean_text(page.get("title"))
        if title and title.lower().startswith("file:"):
            title = title[5:]
        author = (
            clean_text((meta.get("Artist") or {}).get("value"), 180)
            or clean_text((meta.get("Credit") or {}).get("value"), 180)
        )
        licence = (
            clean_text((meta.get("LicenseShortName") or {}).get("value"), 120)
            or clean_text((meta.get("UsageTerms") or {}).get("value"), 120)
            or "unknown — check the file page"
        )
        items.append(
            result(
                source="wikimedia",
                kind=actual_kind,
                title=title,
                page_url=info.get("descriptionurl"),
                media_url=info.get("url"),
                thumbnail_url=info.get("thumburl"),
                author=author,
                license=licence,
                license_url=clean_text((meta.get("LicenseUrl") or {}).get("value")),
                provider="Wikimedia Commons",
                date=clean_text((meta.get("DateTimeOriginal") or {}).get("value"), 60),
            )
        )
    return items


def search_wikimedia(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    kinds = ["video", "image"] if kind == "all" else [kind]
    if len(kinds) == 1:
        return _wikimedia(kinds[0], query, limit, timeout, retries)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_wikimedia, each, query, limit, timeout, retries) for each in kinds]
        groups, errors = [], []
        for future in futures:
            try:
                groups.append(future.result())
            except Exception as exc:  # noqa: BLE001
                groups.append([])
                errors.append(exc)
    if errors and not any(groups):
        raise errors[0]
    return interleave(groups, limit)


# --------------------------------------------------------------------------
# Openverse (images)
# --------------------------------------------------------------------------

def _openverse_licence(item: dict) -> str:
    code = str(item.get("license") or "").lower().strip()
    version = str(item.get("license_version") or "").strip()
    if code == "cc0":
        return f"CC0 {version}".strip()
    if code in ("pdm", "public-domain", "publicdomain"):
        return f"Public Domain Mark {version}".strip()
    if code.startswith("by"):
        return f"CC {code.upper()} {version}".strip()
    return (code.upper() or "unknown — check the source page") + (f" {version}" if version else "")


def search_openverse(
    query: str,
    kind: str,
    limit: int,
    timeout: int,
    retries: int = 1,
    *,
    license_type: Optional[str] = None,
) -> list[dict]:
    if kind == "video":
        return []  # Openverse has no video endpoint
    params = {"q": query, "page_size": str(limit)}
    if license_type:
        # Openverse API filter: comma-separated from all, all-cc, commercial, modification.
        params["license_type"] = str(license_type).strip().lower()
    url = "https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    items: list[dict] = []
    for row in (payload.get("results") or [])[:limit]:
        items.append(
            result(
                source="openverse",
                kind="image",
                title=clean_text(row.get("title")) or "Untitled",
                page_url=row.get("foreign_landing_url"),
                media_url=row.get("url"),
                thumbnail_url=row.get("thumbnail"),
                author=clean_text(row.get("creator"), 160),
                license=_openverse_licence(row),
                license_url=row.get("license_url"),
                provider=clean_text(row.get("source") or row.get("provider")),
            )
        )
    return items


# --------------------------------------------------------------------------
# Internet Archive
# --------------------------------------------------------------------------

def _archive_is_lucene(q: str) -> bool:
    field_syntax = re.search(
        r"(?i)\b(?:title|subject|creator|description|collection|mediatype|"
        r"identifier|date|language|licenseurl|rights)\s*:",
        q,
    )
    return bool(field_syntax or re.search(r"\s(?:AND|OR|NOT)\s", q))


def _archive_plain_tokens(query: str) -> list[str]:
    q = " ".join(str(query or "").split())
    plain = re.sub(r'[":()\[\]{}^~?\\/]+', " ", q)
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain:
        plain = q
    return [
        token
        for token in re.findall(r"[^\W_]+", plain, flags=re.UNICODE)
        if token.casefold() not in STOPWORDS
    ]


def _archive_query(query: str, media: str) -> str:
    """Turn a plain query into a title/subject query; pass Lucene syntax through."""
    q = " ".join(query.split())
    if _archive_is_lucene(q):
        base = q if q.lstrip().startswith("(") else f"({q})"
        if re.search(r"(?i)\bmediatype\s*:", base):
            return base
        return f"{base} AND mediatype:({media})"

    plain = re.sub(r'[":()\[\]{}^~?\\/]+', " ", q)
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain:
        plain = q
    tokens = _archive_plain_tokens(q)
    if tokens:
        # Titles are far cleaner than Archive's full-text/subject index. Require
        # all significant words in the title (capped) so long subjects such as
        # "India vs Australia 2023 World Cup final" find the actual item.
        return f"title:({' '.join(tokens[:10])}) AND mediatype:({media})"
    return f"(title:({plain}) OR subject:({plain})) AND mediatype:({media})"


def _archive_fallbacks(query: str, media: str) -> list[str]:
    """Relaxed queries tried only when the strict title AND returns zero.

    Step 1 removes trailing title tokens (leading up to four significant words,
    still ANDed). Step 2 searches those same core tokens across title, subject
    and description; OR only joins fields, never query tokens, so this never
    turns into a broad OR soup. Explicit Lucene queries get no fallback.
    """
    q = " ".join(str(query or "").split())
    if not q or _archive_is_lucene(q):
        return []
    tokens = _archive_plain_tokens(q)
    if len(tokens) < 2:
        return []
    core = tokens[:4]
    primary = _archive_query(q, media)
    steps: list[str] = []
    if len(core) < len(tokens):
        steps.append(f"title:({' '.join(core)}) AND mediatype:({media})")
    fields = (
        f"title:({' '.join(core)}) OR subject:({' '.join(core)}) OR description:({' '.join(core)})"
    )
    steps.append(f"({fields}) AND mediatype:({media})")
    fallbacks: list[str] = []
    for step in steps:
        if step != primary and step not in fallbacks:
            fallbacks.append(step)
    return fallbacks


def _archive_fetch(search_query: str, media: str, limit: int, timeout: int, retries: int) -> list[dict]:
    fields = ["identifier", "title", "creator", "licenseurl", "rights", "downloads", "date"]
    params = [
        ("q", search_query),
        ("rows", str(limit)),
        ("page", "1"),
        ("output", "json"),
    ] + [("fl[]", field) for field in fields]
    url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    return ((payload.get("response") or {}).get("docs")) or []


def _archive(media: str, query: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    docs: list[dict] = []
    for search_query in [_archive_query(query, media)] + _archive_fallbacks(query, media):
        docs = _archive_fetch(search_query, media, limit, timeout, retries)
        if docs:
            break

    items: list[dict] = []
    for doc in docs[:limit]:
        identifier = clean_text(doc.get("identifier"))
        if not identifier:
            continue
        licence_url = clean_text(doc.get("licenseurl"))
        rights = clean_text(doc.get("rights"), 160)
        if rights:
            licence = rights
        elif licence_url:
            licence = "See license URL — open the item to confirm"
        else:
            licence = "unknown — check the item page"
        items.append(
            result(
                source="archive",
                kind="video" if media == "movies" else "image",
                title=clean_text(doc.get("title"), 180) or identifier,
                page_url="https://archive.org/details/" + urllib.parse.quote(identifier, safe=""),
                thumbnail_url="https://archive.org/services/img/" + urllib.parse.quote(identifier, safe=""),
                author=clean_text(doc.get("creator"), 160),
                license=licence,
                license_url=licence_url,
                provider="Internet Archive",
                date=clean_text(doc.get("date"), 20),
            )
        )
    return items


def search_archive(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    kinds = ["video", "image"] if kind == "all" else [kind]
    if len(kinds) == 1:
        return _archive("movies" if kinds[0] == "video" else "image", query, limit, timeout, retries)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                _archive,
                "movies" if each == "video" else "image",
                query,
                limit,
                timeout,
                retries,
            )
            for each in kinds
        ]
        groups, errors = [], []
        for future in futures:
            try:
                groups.append(future.result())
            except Exception as exc:  # noqa: BLE001
                groups.append([])
                errors.append(exc)
    if errors and not any(groups):
        raise errors[0]
    return interleave(groups, limit)


# --------------------------------------------------------------------------
# NASA Image and Video Library
# --------------------------------------------------------------------------

def _nasa_metadata_text(data: dict) -> str:
    parts: list[str] = []
    for key in ("description", "keywords", "location", "center", "photographer", "secondary_creator"):
        value = data.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend(str(part) for part in value if part)
        elif value:
            parts.append(str(value))
    return " ".join(parts)


def search_nasa(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    page_size = min(100, max(limit * 3, limit + 5))
    params = {"q": query, "page_size": str(page_size)}
    if kind in ("video", "image"):
        params["media_type"] = kind
    url = "https://images-api.nasa.gov/search?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    raw_items = ((payload.get("collection") or {}).get("items")) or []
    token_sets = _query_token_sets(query)

    scored: list[tuple[float, int, dict]] = []
    seen: set[tuple] = set()
    for position, row in enumerate(raw_items):
        if not isinstance(row, dict):
            continue
        data = (row.get("data") or [{}])[0]
        if not isinstance(data, dict):
            continue
        media_type = (data.get("media_type") or "").lower()
        if media_type not in ("image", "video"):
            continue
        if kind in ("image", "video") and media_type != kind:
            continue
        nasa_id = clean_text(data.get("nasa_id"))
        if not nasa_id:
            continue
        raw_title = clean_text(data.get("title"))
        title = clean_text(data.get("title"), 180) or nasa_id
        meta_text = _nasa_metadata_text(data)
        relevance, _coverage, title_hits, meta_coverage = _best_match(token_sets, title, meta_text)
        if token_sets and title_hits == 0 and meta_coverage < 0.5:
            continue  # NASA keyword noise: terms absent from title and most metadata
        key = (
            media_type,
            normalize_text(raw_title or nasa_id),
            (clean_text(data.get("date_created"), 20) or "")[:10],
        )
        if key in seen:
            continue  # collapse repeated same-title/same-day NASA items
        seen.add(key)
        links = row.get("links") or []
        thumb = links[0].get("href") if links and isinstance(links[0], dict) else None
        author = (
            clean_text(data.get("photographer"), 160)
            or clean_text(data.get("secondary_creator"), 160)
            or clean_text(data.get("center"), 120)
        )
        item = result(
            source="nasa",
            kind=media_type,
            title=title,
            page_url="https://images.nasa.gov/details/" + urllib.parse.quote(nasa_id, safe=""),
            thumbnail_url=thumb,
            author=author,
            license="NASA media usage guidelines (usually not copyrighted; check item for third-party material)",
            license_url=NASA_GUIDELINES,
            provider="NASA",
            date=clean_text(data.get("date_created"), 20),
            assets_url="https://images-api.nasa.gov/asset/" + urllib.parse.quote(nasa_id, safe=""),
        )
        scored.append((relevance, position, item))

    scored.sort(key=lambda triple: (-triple[0], triple[1]))
    return [item for _score, _position, item in scored[:limit]]


# --------------------------------------------------------------------------
# Optional multilingual expansion (explicit opt-in, Wikipedia langlinks)
# --------------------------------------------------------------------------

def expand_query_langs(query: str, langs: Any, timeout: int = 20, retries: int = 1) -> list[str]:
    """Best-effort Wikipedia langlink expansion of the main query.

    Searches English Wikipedia once for the query, then requests the matching
    page title in each requested language (at most four). Only called when the
    caller explicitly asks for expansion, so normal searches make no Wikipedia
    requests. Returns translated titles (possibly empty); a failed language is
    skipped, while a failed Wikipedia search raises so callers can surface it.
    """
    codes = parse_langs(langs)
    if not codes or not str(query or "").strip():
        return []
    search_params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "list": "search",
        "srsearch": query,
        "srlimit": "1",
        "srnamespace": "0",
    }
    payload = get_json(
        "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(search_params),
        timeout=timeout,
        retries=retries,
    )
    hits = ((payload.get("query") or {}).get("search")) or []
    title = clean_text(hits[0].get("title")) if hits and isinstance(hits[0], dict) else None
    if not title:
        return []
    titles: list[str] = []
    for code in codes:
        params = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "prop": "langlinks",
            "titles": title,
            "lllang": code,
            "lllimit": "1",
            "redirects": "1",
        }
        try:
            data = get_json(
                "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params),
                timeout=timeout,
                retries=retries,
            )
        except Exception:  # noqa: BLE001 - one language failing must not sink the rest
            continue
        pages = (data.get("query") or {}).get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        for page in pages:
            for link in page.get("langlinks") or []:
                translated = clean_text(link.get("title") if isinstance(link, dict) else link)
                if translated:
                    titles.append(translated)
    return plan_queries(titles)


# --------------------------------------------------------------------------
# Orchestration and output
# --------------------------------------------------------------------------

RUNNERS = {
    "wikimedia": search_wikimedia,
    "openverse": search_openverse,
    "archive": search_archive,
    "nasa": search_nasa,
}


def scout(
    query: Any,
    kind: str,
    sources: list[str],
    limit: int,
    timeout: int,
    retries: int = 1,
    extra_queries: Any = None,
    expand_langs: Any = None,
    license_type: Optional[str] = None,
) -> dict:
    """Search sources for one or more query variants, merging and ranking hits.

    ``query`` may be a string or list; ``extra_queries`` adds aliases/translations
    (strings may be pipe-separated). ``expand_langs`` opts into Wikipedia
    langlink expansion of the first query. ``license_type`` adds the Openverse
    ``license_type`` API filter. Splitting ``kind="all"`` into per-kind tasks lets
    one media kind fail (e.g. Wikimedia video timeout) while the other kind's
    results and a precise error are still returned.
    """
    queries = plan_queries(query, extra_queries)
    if not queries:
        raise ValueError("query must not be empty")
    limit = max(1, int(limit))
    errors: list[dict] = []
    seen_errors: set[tuple] = set()

    def add_error(source: str, kind_value: Optional[str], message: Any) -> None:
        text = str(message)[:300]
        key = (source, kind_value, text)
        if key in seen_errors:
            return
        seen_errors.add(key)
        entry = {"source": source, "message": text}
        if kind_value:
            entry["kind"] = kind_value
        errors.append(entry)

    if expand_langs:
        try:
            expanded = expand_query_langs(queries[0], expand_langs, timeout=timeout, retries=retries)
        except Exception as exc:  # noqa: BLE001 - expansion is optional; keep searching
            add_error("wikipedia", None, exc)
        else:
            if expanded:
                queries = plan_queries(queries, expanded)

    tasks: list[tuple[str, str]] = []
    for source in sources:
        kinds = ["video", "image"] if kind == "all" else [kind]
        for one_kind in kinds:
            if source == "openverse" and one_kind == "video":
                continue  # Openverse has no video endpoint
            tasks.append((source, one_kind))

    futures_by_task: dict[tuple[str, str], list[Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(tasks) * len(queries)))) as pool:
        for source, one_kind in tasks:
            runner = RUNNERS[source]
            variants: list[Any] = []
            for one_query in queries:
                if source == "openverse" and license_type:
                    variants.append(
                        pool.submit(
                            runner, one_query, one_kind, limit, timeout, retries, license_type=license_type
                        )
                    )
                else:
                    variants.append(pool.submit(runner, one_query, one_kind, limit, timeout, retries))
            futures_by_task[(source, one_kind)] = variants

    results: list[dict] = []
    for source in sources:
        if kind == "all":
            groups: list[list[dict]] = []
            has_task = False
            for one_kind in ("video", "image"):
                key = (source, one_kind)
                if key not in futures_by_task:
                    continue
                has_task = True
                merged: list[dict] = []
                for future in futures_by_task[key]:
                    try:
                        items = future.result()
                    except Exception as exc:  # noqa: BLE001 - keep the other kind's results
                        add_error(source, one_kind, exc)
                        continue
                    merged.extend(items or [])
                if merged:
                    ranked = rank_open_results(dedupe_results(merged), queries)
                    groups.append(ranked[:limit])
            if has_task:
                results.extend(interleave(groups, limit))
        else:
            key = (source, kind)
            if key not in futures_by_task:
                continue
            merged = []
            for future in futures_by_task[key]:
                try:
                    items = future.result()
                except Exception as exc:  # noqa: BLE001 - one failing source must not sink the rest
                    add_error(source, kind, exc)
                    continue
                merged.extend(items or [])
            if merged:
                ranked = rank_open_results(dedupe_results(merged), queries)
                results.extend(ranked[:limit])

    return {"query": queries[0], "queries": queries, "kind": kind, "results": results, "errors": errors}


def render_markdown(payload: dict) -> str:
    queries = payload.get("queries") or [payload["query"]]
    label = " | ".join(f'"{one}"' for one in queries) if len(queries) > 1 else f'"{payload["query"]}"'
    lines = [f"## Source Anything scout — {label} ({payload['kind']})", ""]
    results = payload["results"]
    if not results and not payload["errors"]:
        lines.append("No results. Try broader or alternative terms, or switch sources.")
        return "\n".join(lines)

    counts = Counter(item["source"] for item in results)
    names = {
        "wikimedia": "Wikimedia Commons",
        "openverse": "Openverse",
        "archive": "Internet Archive",
        "nasa": "NASA Image and Video Library",
    }
    for source in SOURCES:
        group = [item for item in results if item["source"] == source]
        if not group:
            continue
        lines.append(f"### {names[source]} ({counts[source]})")
        for number, item in enumerate(group, 1):
            title = (item.get("title") or "Untitled").replace("\n", " ")
            meta = [item.get("kind") or "media", item.get("license") or "unknown"]
            if item.get("author"):
                meta.append(item["author"])
            lines.append(f"{number}. **{title}** — {' · '.join(meta)}")
            if item.get("page_url"):
                lines.append(f"   - Page: {item['page_url']}")
            if item.get("media_url"):
                lines.append(f"   - File: {item['media_url']}")
            if item.get("assets_url"):
                lines.append(f"   - Asset manifest: {item['assets_url']}")
            if item.get("license_url"):
                lines.append(f"   - License: {item['license_url']}")
        lines.append("")

    if payload["errors"]:
        lines.append("### Source errors")
        for error in payload["errors"]:
            label = error["source"] + (f"/{error['kind']}" if error.get("kind") else "")
            lines.append(f"- **{label}**: {error['message']}")
        lines.append("")

    lines.append("Open each candidate page and confirm the licence before use. Results are candidates, not clearances.")
    return "\n".join(lines)


def parse_sources(value: str) -> list[str]:
    requested = [raw.strip().lower() for raw in value.split(",") if raw.strip()]
    if not requested or "all" in requested:
        return list(SOURCES)
    chosen: list[str] = []
    for raw in requested:
        name = ALIASES.get(raw, raw)
        if name not in SOURCES:
            raise argparse.ArgumentTypeError(
                f"unknown source '{raw}' (choose from: {', '.join(SOURCES)}, all)"
            )
        if name not in chosen:
            chosen.append(name)
    return [source for source in SOURCES if source in chosen]


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(
        prog="scout.py",
        description="Search open media sources without API keys (Wikimedia Commons, Openverse, Internet Archive, NASA).",
    )
    parser.add_argument(
        "query",
        nargs="*",
        help="what you are looking for (quote multi-word queries); optional when --query/--queries is used",
    )
    parser.add_argument(
        "--query",
        dest="extra_queries",
        action="append",
        default=[],
        metavar="TEXT",
        help="additional query variant or alias; repeatable (supports '|' separators)",
    )
    parser.add_argument(
        "--queries",
        dest="query_groups",
        action="append",
        default=[],
        metavar="A|B|C",
        help="query variants separated by '|'; repeatable",
    )
    parser.add_argument(
        "--lang",
        "--expand-langs",
        dest="expand_langs",
        type=parse_lang_option,
        default=None,
        metavar="LANG[,LANG]",
        help="add Wikipedia-langlink translations of the main query as extra variants (max 4, opt-in)",
    )
    parser.add_argument(
        "--license-type",
        type=parse_license_type,
        default=None,
        metavar="TYPE[,TYPE]",
        help="Openverse license_type filter: commercial, modification, all-cc, all",
    )
    parser.add_argument("--kind", choices=("video", "image", "all"), default="all", help="media kind (default: all)")
    parser.add_argument(
        "--source",
        "--sources",
        dest="sources",
        type=parse_sources,
        default=list(SOURCES),
        metavar="LIST",
        help="comma-separated: wikimedia, openverse, archive, nasa, or all (default: all). Openverse is images only.",
    )
    parser.add_argument("--limit", type=int, default=6, help="max results per source, 1-25 (default: 6)")
    parser.add_argument("--timeout", type=int, default=20, help="per-request timeout in seconds (default: 20)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    raw_queries: list[str] = []
    positional = " ".join(args.query).strip()
    if positional:
        raw_queries.append(positional)
    raw_queries.extend(args.extra_queries or [])
    raw_queries.extend(args.query_groups or [])
    queries = plan_queries(raw_queries)
    if not queries:
        parser.error("query must not be empty")
    limit = max(1, min(25, args.limit))
    timeout = max(5, min(60, args.timeout))

    payload = scout(
        queries[0],
        args.kind,
        args.sources,
        limit,
        timeout,
        extra_queries=queries[1:],
        expand_langs=args.expand_langs,
        license_type=args.license_type,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(payload))

    if payload["errors"] and not payload["results"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

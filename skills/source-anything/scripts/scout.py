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
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Optional

__version__ = "0.2.1"

SOURCES = ("wikimedia", "openverse", "archive", "nasa")
ALIASES = {"commons": "wikimedia", "ia": "archive", "internetarchive": "archive"}
DEFAULT_UA = "source-anything/0.2.1 (open-source agent skill; keyless media scout)"
NASA_GUIDELINES = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
USER_AGENT = os.environ.get("SOURCE_ANYTHING_UA", DEFAULT_UA)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def get_json(url: str, timeout: int = 20, retries: int = 1) -> dict:
    """GET a JSON document with a polite User-Agent and light retry on 429/5xx."""
    last_error = "request failed"
    for attempt in range(retries + 1):
        request = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code} from {urllib.parse.urlsplit(url).netloc}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            break
        except Exception as exc:  # noqa: BLE001 - report a short message to the caller
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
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

def _wikimedia(kind: str, query: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    filetype = "video" if kind == "video" else "bitmap"
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "maxlag": "5",
        "generator": "search",
        "gsrsearch": f"{query} filetype:{filetype}",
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


def search_openverse(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    if kind == "video":
        return []  # Openverse has no video endpoint
    params = {"q": query, "page_size": str(limit)}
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

def _archive_query(query: str, media: str) -> str:
    """Turn a plain query into a title/subject query; pass Lucene syntax through."""
    q = " ".join(query.split())
    field_syntax = re.search(
        r"(?i)\b(?:title|subject|creator|description|collection|mediatype|"
        r"identifier|date|language|licenseurl|rights)\s*:",
        q,
    )
    if field_syntax or re.search(r"\s(?:AND|OR)\s", q):
        base = q if q.lstrip().startswith("(") else f"({q})"
        if re.search(r"(?i)\bmediatype\s*:", base):
            return base
        return f"{base} AND mediatype:({media})"

    plain = re.sub(r'[":()\[\]{}^~?\\/]+', " ", q)
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain:
        plain = q
    stop = {"the", "a", "an", "of", "and", "or", "in", "on", "for", "to", "at", "by", "vs", "v", "with"}
    tokens = [token for token in re.findall(r"[A-Za-z0-9]+", plain) if token.lower() not in stop]
    if tokens:
        # Titles are far cleaner than Archive's full-text/subject index. Require
        # all significant words in the title (capped) so long subjects such as
        # "India vs Australia 2023 World Cup final" find the actual item.
        return f"title:({' '.join(tokens[:10])}) AND mediatype:({media})"
    return f"(title:({plain}) OR subject:({plain})) AND mediatype:({media})"


def _archive(media: str, query: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    fields = ["identifier", "title", "creator", "licenseurl", "rights", "downloads", "date"]
    params = [
        ("q", _archive_query(query, media)),
        ("rows", str(limit)),
        ("page", "1"),
        ("output", "json"),
    ] + [("fl[]", field) for field in fields]
    url = "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    docs = ((payload.get("response") or {}).get("docs")) or []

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

def search_nasa(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    params = {
        "q": query,
        "page_size": str(min(limit * 2, 100) if kind == "all" else limit),
    }
    if kind in ("video", "image"):
        params["media_type"] = kind
    url = "https://images-api.nasa.gov/search?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    raw_items = ((payload.get("collection") or {}).get("items")) or []

    items: list[dict] = []
    for row in raw_items:
        data = (row.get("data") or [{}])[0]
        media_type = (data.get("media_type") or "").lower()
        if media_type not in ("image", "video"):
            continue
        if kind in ("image", "video") and media_type != kind:
            continue
        nasa_id = clean_text(data.get("nasa_id"))
        if not nasa_id:
            continue
        links = row.get("links") or []
        thumb = links[0].get("href") if links and isinstance(links[0], dict) else None
        author = (
            clean_text(data.get("photographer"), 160)
            or clean_text(data.get("secondary_creator"), 160)
            or clean_text(data.get("center"), 120)
        )
        items.append(
            result(
                source="nasa",
                kind=media_type,
                title=clean_text(data.get("title"), 180) or nasa_id,
                page_url="https://images.nasa.gov/details/" + urllib.parse.quote(nasa_id, safe=""),
                thumbnail_url=thumb,
                author=author,
                license="NASA media usage guidelines (usually not copyrighted; check item for third-party material)",
                license_url=NASA_GUIDELINES,
                provider="NASA",
                date=clean_text(data.get("date_created"), 20),
                assets_url="https://images-api.nasa.gov/asset/" + urllib.parse.quote(nasa_id, safe=""),
            )
        )
        if len(items) >= limit:
            break
    return items


# --------------------------------------------------------------------------
# Orchestration and output
# --------------------------------------------------------------------------

RUNNERS = {
    "wikimedia": search_wikimedia,
    "openverse": search_openverse,
    "archive": search_archive,
    "nasa": search_nasa,
}


def scout(query: str, kind: str, sources: list[str], limit: int, timeout: int, retries: int = 1) -> dict:
    """Search sources, splitting ``kind="all"`` into per-kind tasks.

    Splitting lets one media kind fail (e.g. Wikimedia video timeout) while the
    other kind's results and a precise error are still returned.
    """
    tasks: list[tuple[str, str]] = []
    for source in sources:
        kinds = ["video", "image"] if kind == "all" else [kind]
        for one_kind in kinds:
            if source == "openverse" and one_kind == "video":
                continue  # Openverse has no video endpoint
            tasks.append((source, one_kind))

    futures: dict[tuple[str, str], Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(tasks)))) as pool:
        for source, one_kind in tasks:
            futures[(source, one_kind)] = pool.submit(
                RUNNERS[source], query, one_kind, limit, timeout, retries
            )

    results: list[dict] = []
    errors: list[dict] = []
    for source in sources:
        if kind == "all":
            groups: list[list[dict]] = []
            has_task = False
            for one_kind in ("video", "image"):
                key = (source, one_kind)
                if key not in futures:
                    continue
                has_task = True
                try:
                    items = futures[key].result()
                except Exception as exc:  # noqa: BLE001 - keep the other kind's results
                    errors.append({"source": source, "kind": one_kind, "message": str(exc)[:300]})
                    continue
                if items:
                    groups.append(items)
            if has_task:
                results.extend(interleave(groups, limit))
        else:
            key = (source, kind)
            if key not in futures:
                continue
            try:
                results.extend(futures[key].result())
            except Exception as exc:  # noqa: BLE001 - one failing source must not sink the rest
                errors.append({"source": source, "kind": kind, "message": str(exc)[:300]})

    return {"query": query, "kind": kind, "results": results, "errors": errors}


def render_markdown(payload: dict) -> str:
    query = payload["query"]
    lines = [f'## Source Anything scout — "{query}" ({payload["kind"]})', ""]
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
    parser.add_argument("query", nargs="+", help="what you are looking for (quote multi-word queries)")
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

    query = " ".join(args.query).strip()
    if not query:
        parser.error("query must not be empty")
    limit = max(1, min(25, args.limit))
    timeout = max(5, min(60, args.timeout))

    payload = scout(query, args.kind, args.sources, limit, timeout)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(payload))

    if payload["errors"] and not payload["results"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

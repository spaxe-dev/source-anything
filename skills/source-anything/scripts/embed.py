#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Pure-Python extraction of direct and embedded media URLs from HTML pages.

No browser automation. Finds what a page exposes in its HTML:

- Open Graph and Twitter video meta tags
- JSON-LD VideoObject ``contentUrl`` / ``embedUrl``
- ``<video>`` / ``<source>`` tags
- media URLs inside inline player configuration and scripts
- player ``<iframe>`` elements (known video hosts first)

The result is a prioritized candidate list. Direct media files can be fetched
with urllib; streams and iframes are handed to yt-dlp by ``sa.py``.
"""
from __future__ import annotations

import codecs
import html
import json
import os
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Optional

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
DIRECT_EXTS = (".mp4", ".webm", ".m4v", ".mov", ".ogv")
STREAM_EXTS = (".m3u8", ".mpd")

KNOWN_PLAYER_HOSTS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "vimeo.com",
    "dailymotion.com",
    "dai.ly",
    "twitch.tv",
    "streamable.com",
    "facebook.com",
    "fb.watch",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "instagram.com",
    "bilibili.com",
    "b23.tv",
    "rumble.com",
    "brightcove.net",
    "jwplayer.com",
    "jwplatform.com",
    "wistia.com",
    "wistia.net",
    "vidyard.com",
    "loom.com",
    "sproutvideo.com",
    "archive.org",
)

_META_VIDEO = {
    "og:video:secure_url": ("og:video:secure_url", 10),
    "og:video:url": ("og:video:url", 11),
    "og:video": ("og:video", 12),
    "twitter:player:stream": ("twitter:player:stream", 13),
    "video:content_loc": ("video:content_loc", 14),
    "contenturl": ("meta:contentUrl", 15),
}

_ABS_MEDIA_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>\\]+?\.(?:mp4|webm|m4v|mov|ogv|m3u8|mpd)(?:\?[^\s"'<>\\]*)?
        (?=$|["'\s<>\\,;)])""",
    re.IGNORECASE | re.VERBOSE,
)
_REL_MEDIA_RE = re.compile(
    r"""["'(](\.{0,2}/[^\s"'<>()\\]+?\.(?:mp4|webm|m4v|mov|ogv|m3u8|mpd)
        (?:\?[^\s"'<>()\\]*)?)["')]""",
    re.IGNORECASE | re.VERBOSE,
)
_CC_URL_RE = re.compile(
    r"https?://(?:www\.)?creativecommons\.org/(?:licenses|publicdomain)/[^\s\"'<>)]+",
    re.IGNORECASE,
)
_NON_MEDIA_STEMS = {
    "favicon",
    "logo",
    "icon",
    "sprite",
    "site",
    "loader",
    "spinner",
    "pixel",
    "tracking",
    "placeholder",
    "blank",
}
_SUSPICIOUS_STEM_PARTS = ("favicon", "sprite", "spinner", "loader", "tracking", "pixel")
_IGNORE_EXTS = (
    ".ogg",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".vtt",
    ".srt",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".svg",
    ".css",
    ".js",
)


def _is_suspicious_inline(url: str) -> bool:
    """Filter favicon/logo-style .webm/.mp4 strings picked up from raw HTML/JS."""
    path = urllib.parse.urlsplit(url).path.lower()
    filename = path.rsplit("/", 1)[-1]
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    if stem in _NON_MEDIA_STEMS:
        return True
    return any(part in stem for part in _SUSPICIOUS_STEM_PARTS)


class NotHtmlError(RuntimeError):
    """The requested URL did not return an HTML page."""

    def __init__(self, message: str, content_type: str = "", final_url: str = ""):
        super().__init__(message)
        self.content_type = content_type
        self.final_url = final_url


def classify_media_url(url: str) -> str:
    """Return 'direct', 'stream' or 'iframe' for a resolved URL."""
    path = urllib.parse.urlsplit(url).path.lower()
    if path.endswith(DIRECT_EXTS):
        return "direct"
    if path.endswith(STREAM_EXTS):
        return "stream"
    return "iframe"


def is_known_player(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        return False
    for known in KNOWN_PLAYER_HOSTS:
        if host == known or host.endswith("." + known):
            return True
    return host.startswith("player.") or host.startswith("embed.")


def _unescape_js_urls(text: str) -> str:
    text = text.replace("\\/", "/")
    text = re.sub(r"\\u002[fF]", "/", text)
    text = re.sub(r"\\u0026", "&", text)
    text = re.sub(r"\\u003[dD]", "=", text)
    text = re.sub(r"\\u003[fF]", "?", text)
    return text


def _resolve_url(raw: str, base_url: str) -> Optional[str]:
    raw = html.unescape(str(raw or "")).strip().strip("\"'")
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
        return None
    if raw.startswith("//"):
        scheme = "https:" if base_url.lower().startswith("https") else "http:"
        raw = scheme + raw
    try:
        absolute = urllib.parse.urljoin(base_url, raw)
        # Encode raw spaces / non-ASCII characters while keeping existing %XX escapes.
        absolute = urllib.parse.quote(absolute, safe=":/?&=#%+;,@[]!$'()*~-._")
        parts = urllib.parse.urlsplit(absolute)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if len(absolute) > 2500:
        return None
    return absolute


def _extension(url: str) -> Optional[str]:
    path = urllib.parse.urlsplit(url).path.lower()
    for ext in DIRECT_EXTS + STREAM_EXTS:
        if path.endswith(ext):
            return ext
    return None


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base_href: Optional[str] = None
        self.title_parts: list[str] = []
        self.og_title: Optional[str] = None
        self._in_title = False
        self.video_depth = 0
        self.raw: list[tuple[str, str, int]] = []
        self.iframes: list[str] = []
        self.jsonld_blocks: list[str] = []
        self._jsonld_buf: Optional[list[str]] = None
        self.license_links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        a = {key.lower(): (value or "") for key, value in attrs}

        if tag == "base":
            if not self.base_href and a.get("href"):
                self.base_href = a["href"].strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").strip().lower()
            content = (a.get("content") or a.get("value") or "").strip()
            if key == "og:title" or key == "twitter:title":
                if self.og_title is None and content:
                    self.og_title = content
            if content and key in _META_VIDEO:
                label, priority = _META_VIDEO[key]
                self.raw.append((content, label, priority))
        elif tag == "link":
            rel = a.get("rel", "").lower().split()
            if "license" in rel and a.get("href"):
                self.license_links.append(a["href"].strip())
        elif tag == "video":
            self.video_depth += 1
            src = a.get("src") or a.get("data-src") or ""
            if src:
                self.raw.append((src, "<video>", 30))
        elif tag == "source":
            if self.video_depth > 0 and a.get("src"):
                self.raw.append((a["src"], "<source>", 31))
        elif tag in ("iframe", "embed"):
            src = (a.get("src") or a.get("data-src") or "").strip()
            if src:
                self.iframes.append(src)
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                rel = a.get("rel", "").lower().split()
                if "license" in rel:
                    self.license_links.append(href)
                cleaned = href.split("?", 1)[0].split("#", 1)[0].lower()
                if cleaned.endswith(DIRECT_EXTS + STREAM_EXTS):
                    self.raw.append((href, "<a href>", 60))
        elif tag == "script":
            script_type = a.get("type", "").lower()
            if "ld+json" in script_type:
                self._jsonld_buf = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag == "video":
            self.video_depth = max(0, self.video_depth - 1)
        elif tag == "script" and self._jsonld_buf is not None:
            self.jsonld_blocks.append("".join(self._jsonld_buf))
            self._jsonld_buf = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)


def _walk_jsonld(node: Any, out: list[tuple[str, str, int]]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_jsonld(item, out)
        return
    if not isinstance(node, dict):
        return

    raw_type = node.get("@type", "")
    types = raw_type if isinstance(raw_type, list) else [raw_type]
    is_video = any("video" in str(item).lower() for item in types)
    content_url = node.get("contentUrl")
    embed_url = node.get("embedUrl")
    if is_video or (content_url and embed_url):
        if isinstance(content_url, str):
            out.append((content_url, "json-ld:contentUrl", 20))
        elif isinstance(content_url, list):
            for item in content_url:
                if isinstance(item, str):
                    out.append((item, "json-ld:contentUrl", 20))
        if isinstance(embed_url, str):
            out.append((embed_url, "json-ld:embedUrl", 21))

    for value in node.values():
        if isinstance(value, (dict, list)):
            _walk_jsonld(value, out)


def _detect_license_url(parser: _PageParser, html_text: str, base_url: str) -> Optional[str]:
    for href in parser.license_links:
        resolved = _resolve_url(href, base_url)
        if resolved:
            return resolved
    # Fallback for pages that show a licence badge/URL without rel="license".
    # Scripts and styles are stripped so bundled code or trackers do not count.
    stripped = re.sub(
        r"(?is)<(?:script|style)\b[^>]*>.*?</(?:script|style)\s*>",
        " ",
        html_text or "",
    )
    match = _CC_URL_RE.search(html.unescape(stripped))
    if match:
        return match.group(0).rstrip(".,;\"'")
    return None


def extract_embedded(html_text: str, base_url: str) -> dict:
    """Extract prioritized media candidates from an HTML page.

    Returns ``{"title": str | None, "license_url": str | None, "candidates": [...]}``.
    Each candidate is ``{"url", "kind", "source", "priority", "extension"}`` with
    ``kind`` one of ``direct``, ``stream`` or ``iframe``.
    """
    parser = _PageParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield what was parsed
        pass

    base = urllib.parse.urljoin(base_url, parser.base_href) if parser.base_href else base_url
    raw_items: list[tuple[str, str, int]] = list(parser.raw)

    for block in parser.jsonld_blocks:
        block = block.strip()
        if not block:
            continue
        try:
            data = json.loads(block)
        except (ValueError, TypeError):
            continue
        _walk_jsonld(data, raw_items)

    # Media URLs sitting in inline scripts / player configs.
    unescaped = _unescape_js_urls(html.unescape(html_text or ""))
    seen_inline: set[str] = set()
    for match in _ABS_MEDIA_RE.finditer(unescaped):
        found = match.group(0).rstrip(".,;")
        if found not in seen_inline:
            seen_inline.add(found)
            raw_items.append((found, "inline script/url", 40))
    for match in _REL_MEDIA_RE.finditer(unescaped):
        found = match.group(1)
        if found not in seen_inline:
            seen_inline.add(found)
            raw_items.append((found, "inline script/url", 40))

    collected: list[dict] = []

    def add(raw_url: str, label: str, base_priority: int) -> None:
        resolved = _resolve_url(raw_url, base)
        if not resolved:
            return
        if urllib.parse.urlsplit(resolved).path.lower().endswith(_IGNORE_EXTS):
            return
        kind = classify_media_url(resolved)
        label_lower = label.lower()
        if label_lower == "inline script/url" and kind == "direct" and _is_suspicious_inline(resolved):
            return
        if kind == "iframe":
            priority = base_priority if is_known_player(resolved) else 80 + min(base_priority, 10)
        elif kind == "stream":
            priority = base_priority + (5 if base_priority < 40 else 3)
        elif label_lower == "inline script/url":
            # Weak evidence: always after explicit media tags and player embeds.
            priority = base_priority + 10
        else:
            priority = base_priority
        collected.append(
            {
                "url": resolved,
                "kind": kind,
                "source": label,
                "priority": priority,
                "_order": len(collected),
            }
        )

    for raw_url, label, priority in raw_items:
        add(raw_url, label, priority)
    for iframe_src in parser.iframes:
        add(iframe_src, "<iframe>", 46)

    collected.sort(key=lambda item: (item["priority"], item["_order"]))

    candidates: list[dict] = []
    seen: set[str] = set()
    unknown_iframes = 0
    for item in collected:
        url = item["url"]
        if url in seen:
            continue
        if item["kind"] == "iframe" and not is_known_player(url):
            unknown_iframes += 1
            if unknown_iframes > 3:
                continue
        seen.add(url)
        candidates.append(
            {
                "url": url,
                "kind": item["kind"],
                "source": item["source"],
                "priority": item["priority"],
                "extension": _extension(url),
            }
        )
        if len(candidates) >= 40:
            break

    title_source = parser.og_title or "".join(parser.title_parts)
    title = re.sub(r"\s+", " ", title_source).strip()
    if len(title) > 180:
        title = title[:179].rstrip() + "…"
    return {
        "title": title or None,
        "license_url": _detect_license_url(parser, html_text or "", base),
        "candidates": candidates,
    }


def fetch_html(url: str, timeout: int = 25, max_bytes: int = 5_000_000) -> tuple[str, str]:
    """Fetch an HTML page with a browser-like User-Agent.

    Returns ``(final_url, html_text)``. Raises :class:`NotHtmlError` when the
    response is not HTML so callers can fall back to direct-download handling.
    """
    headers = {
        "User-Agent": os.environ.get("SOURCE_ANYTHING_WEB_UA", BROWSER_UA),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()
            content_type = (response.headers.get_content_type() or "").lower()
            if content_type and content_type not in (
                "text/html",
                "application/xhtml+xml",
            ):
                raise NotHtmlError(
                    f"URL returned {content_type}, not HTML",
                    content_type=content_type,
                    final_url=final_url,
                )
            try:
                charset = response.headers.get_content_charset() or "utf-8"
                codecs.lookup(charset)
            except (LookupError, TypeError):
                charset = "utf-8"
            data = response.read(max_bytes + 1)
    except NotHtmlError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"could not fetch page: {type(exc).__name__}: {exc}") from exc
    if len(data) > max_bytes:
        raise RuntimeError(f"page larger than {max_bytes} bytes; refusing to parse")
    try:
        text = data.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        text = data.decode("utf-8", errors="replace")
    return final_url, text

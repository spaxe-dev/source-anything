#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Open-web discovery for Source Anything.

Turns search-provider results or URLs found by the host agent's own web search
into ranked media candidates. It searches with an optional configured provider
(SearXNG, Brave or Tavily), then fetches a bounded number of pages and feeds
(robots.txt respected, no logins/challenges/DRM bypasses) and extracts direct
media files, streams and player/iframe URLs from embedded markup, player
configs, inline scripts, anchor links, RSS/Atom feeds and XML sitemaps.

This is discovery, not clearance: candidates still need source-page checks and
visual verification. Standard library only.
"""
from __future__ import annotations

import gzip
import heapq
import html
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import browser_fetch
import embed
import research
import scout

DEFAULT_SEARCH_LIMIT = 15
DEFAULT_QUERIES = 3
DEFAULT_MAX_PAGES = 15
DEFAULT_DEPTH = 1
DEFAULT_TIMEOUT = 15
DEFAULT_DELAY = 0.25

MAX_SEARCH_LIMIT = 50
MAX_QUERIES = 4
MAX_PAGES_LIMIT = 40
MAX_DEPTH = 2
MAX_SEED_URLS = 200
MAX_CANDIDATES = 120
MAX_CANDIDATES_PER_PAGE = 40
MAX_DIRECT_VALIDATIONS = 30
MAX_PLAYER_VALIDATIONS = 20
PLAYER_VALIDATION_MAX_BYTES = 262_144
VALIDATION_MAX_TIMEOUT = 8.0
PLAYER_KINDS = ("iframe", "embed", "player_page")
MAX_LINKS_PER_PAGE = 250
MAX_FEED_ENDPOINTS = 8
MAX_SITEMAP_ENDPOINTS = 5
MAX_FEEDS_PER_PAGE = 5
MAX_SITEMAPS_PER_PAGE = 3
MAX_CHILD_SITEMAPS = 4
MAX_SITEMAP_URLS_QUEUED = 25
MAX_PAGE_BYTES = 3_000_000
MAX_FEED_BYTES = 1_000_000
MAX_ROBOTS_BYTES = 65_536
ROBOTS_TIMEOUT = 10

SEARCH_ENV_KEYS = (
    "SOURCE_ANYTHING_SEARCH_PROVIDER",
    "SOURCE_ANYTHING_SEARXNG_URL",
    "SOURCE_ANYTHING_BRAVE_API_KEY",
    "BRAVE_API_KEY",
    "SOURCE_ANYTHING_TAVILY_API_KEY",
    "TAVILY_API_KEY",
    "SOURCE_ANYTHING_GOOGLE_CSE_KEY",
    "GOOGLE_CSE_KEY",
    "GOOGLE_API_KEY",
    "SOURCE_ANYTHING_GOOGLE_CSE_CX",
    "GOOGLE_CSE_CX",
    "SOURCE_ANYTHING_BING_API_KEY",
    "BING_SEARCH_V7_SUBSCRIPTION_KEY",
    "BING_API_KEY",
    "SOURCE_ANYTHING_BING_URL",
    "SOURCE_ANYTHING_MOJEEK_API_KEY",
    "MOJEEK_API_KEY",
    "SOURCE_ANYTHING_MOJEEK_URL",
    "SOURCE_ANYTHING_MARGINALIA_API_KEY",
    "MARGINALIA_API_KEY",
    "SOURCE_ANYTHING_MARGINALIA_URL",
    "SOURCE_ANYTHING_COMMONCRAWL_INDEX",
    "COMMONCRAWL_INDEX",
    "SOURCE_ANYTHING_GDELT",
    "SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL",
)

VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v", ".ogv", ".mkv", ".avi", ".mpg", ".mpeg", ".ts", ".flv", ".3gp")
STREAM_EXTS = (".m3u8", ".mpd")
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".tif", ".tiff", ".bmp")
DOC_EXTS = (".pdf", ".zip", ".rar", ".7z", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".key")
SKIP_EXTS = (
    ".css", ".js", ".mjs", ".cjs", ".json", ".map", ".ico", ".svg", ".woff", ".woff2", ".ttf",
    ".eot", ".otf", ".rss", ".atom", ".txt", ".md", ".csv", ".sql", ".tar", ".gz", ".bz2", ".xz",
)

_MEDIA_HINTS = {
    "video": 1.2, "videos": 1.2, "footage": 1.5, "clip": 1.1, "clips": 1.1, "watch": 0.7,
    "stream": 0.8, "streaming": 0.7, "download": 0.9, "downloads": 0.7, "media": 0.5,
    "film": 0.8, "films": 0.8, "movie": 0.8, "movies": 0.8, "documentary": 0.9, "archive": 0.9,
    "archival": 1.0, "raw": 0.7, "unedited": 0.8, "b-roll": 1.4, "broll": 1.4, "reel": 0.7,
    "scene": 0.6, "scenes": 0.6, "trailer": 0.5, "teaser": 0.4, "highlight": 0.7, "highlights": 0.7,
    "interview": 0.5, "full": 0.4, "uncut": 0.8, "original": 0.4, "restored": 0.6,
    "hd": 0.3, "1080p": 0.5, "720p": 0.4, "4k": 0.5, "uhd": 0.4, "mp4": 0.8, "webm": 0.7,
    "mp3": 0.5, "audio": 0.5, "photo": 0.4, "photos": 0.4, "image": 0.3, "images": 0.3,
    "gallery": 0.5, "screener": 0.5, "cam": 0.4, "camera": 0.4, "recording": 0.7,
    "broadcast": 0.7, "newsreel": 1.0, "stock": 0.4, "vault": 0.6, "collection": 0.5,
}
_SKIP_LINK_WORDS = {
    "about", "contact", "privacy", "privacy-policy", "terms", "tos", "cookies", "cookie-policy",
    "login", "signin", "sign-in", "signup", "sign-up", "register", "account", "accounts", "cart",
    "checkout", "shop", "store", "pricing", "careers", "jobs", "advertise", "newsletter",
    "subscribe", "unsubscribe", "faq", "help", "support", "accessibility", "sitemap", "search",
    "imprint", "legal", "disclaimer", "dmca", "rss", "feed",
}
_SHARE_HOSTS = {
    "facebook.com", "facebook.net", "twitter.com", "x.com", "linkedin.com", "pinterest.com",
    "reddit.com", "whatsapp.com", "wa.me", "t.me", "telegram.me", "vk.com", "weibo.com",
    "addthis.com", "sharethis.com", "doubleclick.net", "googlesyndication.com", "google-analytics.com",
}
_LOGIN_HOST_PARTS = (
    "accounts.google.", "login.", "signin.", "auth.", "sso.", "id.", "account.",
)
_FEED_PATH_RE = re.compile(r"(?:^|/)(?:feed|feeds|rss|atom|rss2|feed\.xml|rss\.xml|atom\.xml)(?:/|$|\?)", re.I)
_SITEMAP_PATH_RE = re.compile(r"(?:sitemap[^/]*\.xml(?:\.gz)?|sitemap_index\.xml)(?:$|\?)", re.I)
_ROBOTS_PATH_RE = re.compile(r"/robots\.txt$", re.I)
_TRACKING_PATH_PARTS = ("/share", "/sharer", "/intent/", "/submit", "/pin/create", "/dialog/")
_UI_PATH_RE = re.compile(
    r"/(?:images?/cc|images?/licen[cs]e|licen[cs]es?|badges?|icons?|sprites?|avatars?|emoji|services/img)(?:/|$)",
    re.I,
)
_ARCHIVE_DERIVATIVE_RE = re.compile(
    r"(?:[_.-](?:\d+kb(?:ps)?|vbr|ia|derivative|h\.?264[^.]*|mpeg4[^.]*|vp9[^.]*|hires|std))+$",
    re.I,
)
_BOILERPLATE_PATH_RE = re.compile(
    r"(?:^|/)(?:hello[-_]?world|lorem[-_]?ipsum(?:[-_]?dolor)?|sample[-_]page|test[-_]post(?:-[a-z0-9-]+)?|"
    r"uncategorized|(?:lorem|ipsum|ridiculus|sodales|tincidunt|curabitur|ornare)(?:[-_/]|$))(?:/|$|[-_])",
    re.I,
)
_BOILERPLATE_TEXT_RE = re.compile(
    r"\b(?:hello[\s_-]*world|lorem[\s_-]+ipsum|dolor[\s_-]+sit[\s_-]+amet|ornare[\s_-]+ridiculus|"
    r"ridiculus[\s_-]+sodales|proin[\s_-]+tincidunt|consectetur[\s_-]+adipiscing)\b",
    re.I,
)
_QUERY_MEDIA_GENERIC = frozenset({
    "film", "films", "movie", "movies", "footage", "video", "videos", "clip", "clips",
    "archive", "archival", "raw", "unedited", "download", "downloads", "stream", "streaming",
    "watch", "media", "photo", "photos", "image", "images", "trailer", "trailers", "teaser",
    "teasers", "reel", "reels", "b-roll", "broll", "hd", "4k", "uhd", "1080p", "720p", "mp4",
    "webm", "mov", "m4v", "m3u8", "mpd", "documentary", "newsreel", "scene", "scenes", "stock",
})
_NAV_PATH_RE = re.compile(
    r"/(?:category|categories|tag|tags|author|authors|events?|calendar|membership|support|donate|shop|cart|account|wp-json|page/\d+)(?:/|$)",
    re.I,
)
DISCOVER_KINDS = ("all", "video", "image", "audio")

HTML_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,text/xml;q=0.9,"
    "application/rss+xml;q=0.8,application/atom+xml;q=0.8,*/*;q=0.5"
)
_META_TAG_RE = re.compile(r"<meta\b([^>]{0,1000})>", re.I | re.S)
_IMG_TAG_RE = re.compile(r"<img\b([^>]{0,2000})>", re.I | re.S)
_ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.S)


def _one_line(text: Any, max_len: int = 0) -> str:
    value = re.sub(r"\s+", " ", html.unescape(str(text or ""))).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(low, min(high, number))


def _is_http_url(url: Any) -> bool:
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _canonical(url: Any, base: Optional[str] = None) -> Optional[str]:
    if base:
        try:
            url = urllib.parse.urljoin(base, str(url or "").strip())
        except ValueError:
            return None
    return research.canonical_url(str(url or ""))


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _origin(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc.lower()}"
    return ""


def _path(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).path or "/"
    except ValueError:
        return "/"


def _extension(url: str) -> str:
    return Path(urllib.parse.unquote(_path(url))).suffix.lower()


def _is_login_like_url(url: str) -> bool:
    if not url:
        return False
    if research._looks_like_login_url(url):
        return True
    host = _host(url)
    if any(part in host for part in _LOGIN_HOST_PARTS):
        return True
    low = url.lower()
    return any(marker in low for marker in ("/login", "/signin", "/sign-in", "/wp-login", "/auth/", "serviceLogin"))


_SOCIAL_HOSTS = (
    "instagram.com", "facebook.com", "fb.com", "fb.watch", "twitter.com", "x.com",
    "tiktok.com", "linkedin.com", "threads.net", "reddit.com", "snapchat.com", "pinterest.com",
)


def _bare_host(url: str) -> str:
    host = _host(url)
    return host[4:] if host.startswith("www.") else host


def _is_social_host(url: str) -> bool:
    bare = _bare_host(url)
    return any(bare == item or bare.endswith("." + item) for item in _SOCIAL_HOSTS)


def _social_media_url(url: str) -> Optional[bool]:
    """None for non-social hosts; True for a single post/reel/video, False for a profile/page."""
    if not _is_social_host(url):
        return None
    bare = _bare_host(url)
    path = _path(url).lower()
    if bare.endswith("instagram.com"):
        return bool(re.match(r"^/(?:p|reel|reels|tv)/", path))
    if bare in ("twitter.com", "x.com") or bare.endswith((".twitter.com", ".x.com")):
        return "/status/" in path or path.startswith("/i/status/")
    if bare.endswith("facebook.com") or bare.endswith("fb.watch"):
        return bare.endswith("fb.watch") or any(part in path for part in ("/watch", "/reel", "/videos/", "/video.php", "/share/v/", "/story.php"))
    if bare.endswith("tiktok.com"):
        return "/video/" in path or "/v/" in path or "/t/" in path
    if bare.endswith("reddit.com"):
        return "/comments/" in path
    if bare.endswith("pinterest.com"):
        return "/pin/" in path
    if bare.endswith("linkedin.com"):
        return "/posts/" in path or "/feed/update/" in path
    return False


def _is_share_or_tracker_url(url: str) -> bool:
    host = _host(url)
    bare = host[4:] if host.startswith("www.") else host
    if any(bare == item or bare.endswith("." + item) for item in _SHARE_HOSTS):
        return True
    path = _path(url).lower()
    return any(part in path for part in _TRACKING_PATH_PARTS)


def _media_kind_for_ext(ext: str) -> Optional[str]:
    if ext in VIDEO_EXTS or ext in STREAM_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in DOC_EXTS:
        return "document"
    return None


def _media_kind_for_content_type(content_type: str) -> Optional[str]:
    ctype = (content_type or "").lower().split(";")[0].strip()
    if ctype.startswith("video/"):
        return "video"
    if ctype.startswith("audio/"):
        return "audio"
    if ctype.startswith("image/"):
        return "image"
    if ctype in (
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/dash+xml",
    ):
        return "video"
    return None


def _extension_for_content_type(content_type: str) -> str:
    ctype = (content_type or "").lower().split(";")[0].strip()
    return {
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "video/quicktime": ".mov",
        "video/x-m4v": ".m4v",
        "video/ogg": ".ogv",
        "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "application/vnd.apple.mpegurl": ".m3u8",
        "application/x-mpegurl": ".m3u8",
        "application/dash+xml": ".mpd",
    }.get(ctype, "")


_UI_IMAGE_TOKENS = (
    "tracking", "tracker", "track_", "pixel", "analytics", "widget", "button", "badge", "sprite",
    "avatar", "emoji", "spinner", "loading", "placeholder", "share", "social", "icon", "logo",
    "redball", "publicdomain", "public-domain", "public_domain", "cc0", "creativecommons",
    "creative-commons", "license", "licence", "gravatar", "wordmark", "favicon", "banner",
    "close", "arrow", "chevron", "play_button", "play-button", "play_icon",
)


def _is_icon_or_thumb(url: str, text: str = "") -> bool:
    if embed.is_tracker_url(url) or embed.is_thumbnail_url(url):
        return True
    if _is_ui_asset_path(url):
        return True
    lowered = urllib.parse.unquote(url or "").lower()
    if any(token in lowered for token in ("track_js", "tracking", "analytics", "pixel.gif", "1x1.gif")):
        return True
    filename = Path(urllib.parse.unquote(_path(url))).name
    if research._is_icon_like(filename):
        return True
    stem = filename.lower().rsplit(".", 1)[0]
    if stem in (
        "0", "cc", "cc0", "pd", "blank", "spacer", "transparent", "pixel", "1x1",
        "by", "by-sa", "by-nc", "by-nd", "by-nc-sa", "by-nc-nd",
        "cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nd", "cc-by-nc-sa", "cc-by-nc-nd",
        "zero", "publicdomain", "public-domain",
    ):
        return True
    return any(token in stem for token in _UI_IMAGE_TOKENS)


def _is_ui_asset_path(url: str) -> bool:
    path = urllib.parse.unquote(_path(url) or "")
    return bool(_UI_PATH_RE.search(path))


def _is_boilerplate(url: str, text: str = "") -> bool:
    raw_path = urllib.parse.unquote(_path(url) or "")
    if _BOILERPLATE_PATH_RE.search(raw_path):
        return True
    title = str(text or "")
    return bool(title and _BOILERPLATE_TEXT_RE.search(title))


def _archive_route(url: str) -> Optional[dict]:
    """Parse bare archive.org details/embed/download URL forms (not CDN hosts)."""
    host = _host(url)
    if host not in ("archive.org", "www.archive.org"):
        return None
    parts = [urllib.parse.unquote(part) for part in _path(url).split("/") if part]
    if len(parts) < 2:
        return None
    route = parts[0].lower()
    if route not in ("details", "embed", "download"):
        return None
    return {
        "route": route,
        "identifier": parts[1],
        "file": "/".join(parts[2:]) if len(parts) > 2 else None,
    }


def _archive_identity(url: str) -> Optional[dict]:
    """Collapse Archive /download/<id>/<derivative file> variants of one base file."""
    route = _archive_route(url)
    if not route or route["route"] != "download" or not route.get("file"):
        return None
    name = urllib.parse.unquote(route["file"].split("/")[-1])
    if "." not in name:
        return None
    stem, _ext = name.rsplit(".", 1)
    base = stem
    previous = None
    while previous != base:
        previous = base
        base = _ARCHIVE_DERIVATIVE_RE.sub("", base)
    base_key = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
    if not base_key:
        return None
    return {
        "identity": f"archive:{route['identifier'].lower()}:{base_key}",
        "identifier": route["identifier"],
        "base_file": base_key,
    }


def _variant_entry(item: dict) -> dict:
    return {
        "url": item.get("url"),
        "extension": item.get("extension"),
        "media_kind": item.get("media_kind"),
        "discovered_via": item.get("discovered_via"),
    }


def _merge_archive_variant(existing: dict, incoming: dict, identity: dict) -> None:
    """Merge Archive derivative variants of the same movie into one candidate."""
    existing_variants = [
        dict(v) for v in (existing.get("variants") or []) if isinstance(v, dict) and v.get("url")
    ]
    incoming_variants = [
        dict(v) for v in (incoming.get("variants") or []) if isinstance(v, dict) and v.get("url")
    ]
    old_primary = dict(existing)
    all_variants = existing_variants + incoming_variants
    existing_rank = (float(existing.get("score") or 0.0), float(existing.get("confidence") or 0.0))
    incoming_rank = (float(incoming.get("score") or 0.0), float(incoming.get("confidence") or 0.0))
    if incoming_rank > existing_rank:
        primary = dict(incoming)
        loser = old_primary
    else:
        primary = old_primary
        loser = incoming
    pages: List[str] = []
    for page in [*(existing.get("also_found_on") or []), existing.get("page_url"),
                 *(incoming.get("also_found_on") or []), incoming.get("page_url")]:
        if page and page != primary.get("page_url") and page not in pages:
            pages.append(page)
    vias: List[str] = []
    for via in [*(existing.get("also_found_via") or []), existing.get("discovered_via"),
                *(incoming.get("also_found_via") or []), incoming.get("discovered_via")]:
        if via and via != primary.get("discovered_via") and via not in vias:
            vias.append(via)
    variant_pool = [*all_variants, _variant_entry(loser)]
    variants: List[dict] = []
    seen_urls = {primary.get("url")}
    for variant in variant_pool:
        url = variant.get("url")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        variants.append(variant)
    existing.clear()
    existing.update(primary)
    existing["archive_identifier"] = identity.get("identifier")
    existing["archive_file"] = identity.get("base_file")
    existing["variants"] = variants[:8]
    if pages:
        existing["also_found_on"] = pages[:8]
    if vias:
        existing["also_found_via"] = vias[:6]


def _query_tokens(query: str) -> List[str]:
    tokens: List[str] = []
    for token in research._meaningful_tokens(query or ""):
        if token not in tokens:
            tokens.append(token)
    return tokens


def _token_hits(query: str, texts: Iterable[Any]) -> List[str]:
    clean = [str(text or "") for text in texts if text]
    if not clean:
        return []
    hits: List[str] = []
    for token in _query_tokens(query):
        if any(research._text_matches_token(text, token) for text in clean):
            hits.append(token)
    return hits


def _topic_tokens(query: str) -> List[str]:
    tokens = _query_tokens(query)
    subject = [token for token in tokens if token not in _QUERY_MEDIA_GENERIC]
    return subject or tokens


def _hits_for_tokens(tokens: Sequence[str], texts: Iterable[Any]) -> List[str]:
    clean = [str(text or "") for text in texts if text]
    if not clean:
        return []
    hits: List[str] = []
    for token in tokens:
        if any(research._text_matches_token(text, token) for text in clean):
            hits.append(token)
    return hits


def _topic_hits(query: str, texts: Iterable[Any]) -> List[str]:
    return _hits_for_tokens(_topic_tokens(query), texts)


def _required_topic_hits(token_count: int) -> int:
    if token_count <= 0:
        return 0
    if token_count <= 2:
        return 1
    return int(math.ceil(token_count * 0.6))


def _visible_text(html_text: str, limit: int = 20000) -> str:
    text = str(html_text or "")
    text = re.sub(r"(?is)<(script|style|noscript|template|svg)\b[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<!--.*?-->", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return _one_line(text, limit)


def _media_group_rank(item: dict) -> int:
    media_kind = str(item.get("media_kind") or "").lower()
    kind = str(item.get("kind") or "").lower()
    if media_kind == "video" or kind in ("stream", "iframe", "embed", "player_page"):
        return 0
    if media_kind == "audio":
        return 1
    if media_kind == "image":
        return 2
    if media_kind == "document":
        return 3
    return 4


def _video_validation_tier(item: dict) -> int:
    """Within the video/player group: validated media first, blocked players last."""
    kind = str(item.get("kind") or "").lower()
    if kind in ("direct", "stream"):
        validation = item.get("validation") if isinstance(item.get("validation"), dict) else {}
        return 0 if validation.get("ok") else 1
    if kind in ("iframe", "embed", "player_page"):
        validation = item.get("validation") if isinstance(item.get("validation"), dict) else {}
        status = str(validation.get("status") or item.get("availability") or "").lower()
        if status in ("available", "valid"):
            return 2
        if status in ("blocked", "login_gated", "invalid", "not_found", "error"):
            return 4
        return 3  # unvalidated iframe/player
    return 1


def _discover_rank_key(item: dict) -> tuple:
    return (
        _media_group_rank(item),
        _video_validation_tier(item),
        -float(item.get("score") or 0.0),
        0 if item.get("kind") in ("direct", "stream") else 1,
        str(item.get("url") or ""),
    )


def _media_hint_score(url: str, text: str = "") -> Tuple[float, List[str]]:
    raw = (urllib.parse.unquote(url or "") + " " + str(text or "")).lower()
    tokens = set(re.findall(r"[a-z0-9]+", raw))
    score = 0.0
    matched: List[str] = []
    for term, weight in _MEDIA_HINTS.items():
        if "-" in term:
            found = term in raw
        else:
            found = term in tokens
        if found:
            score += weight
            matched.append(term)
    return round(score, 2), matched


def _fallback_title(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    name = Path(urllib.parse.unquote(parts.path)).stem
    name = re.sub(r"[-_]+", " ", name).strip()
    if name and len(name) > 1:
        return _one_line(name, 100)
    return _host(url) or url


# --------------------------------------------------------------------------
# Query expansion and URL input
# --------------------------------------------------------------------------

def _split_operator_values(values: Any) -> List[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out: List[str] = []
    for value in values or []:
        for part in str(value or "").split(","):
            clean = _one_line(part, 120).strip()
            if clean and clean not in out:
                out.append(clean)
    return out


def expand_queries(
    query: str,
    max_queries: int = DEFAULT_QUERIES,
    *,
    sites: Optional[Sequence[str]] = None,
    filetypes: Optional[Sequence[str]] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    lang: Optional[str] = None,
) -> List[str]:
    """Expand one subject/query into wide-net and media-biased provider queries.

    Optional recipe constraints append standard search operators: ``site:``
    (rotated across variants when multiple domains are given), ``filetype:``
    (OR-ed extension list), ``after:``/``before:`` date limits and ``lang:``.
    Provider support for operators varies; results stay provider-attributed.
    """
    base = _one_line(query, 200)
    if not base:
        return []
    limit = _clamp_int(max_queries, DEFAULT_QUERIES, 1, MAX_QUERIES)
    quoted = base if (base.startswith('"') and base.endswith('"')) else f'"{base}"'
    candidates = [
        base,
        f"{quoted} video footage clip",
        f"{quoted} mp4 OR webm OR download OR archive",
        f"{quoted} raw OR unedited OR b-roll OR film",
    ]
    site_list = []
    for raw_site in _split_operator_values(sites):
        site = re.sub(r"^https?://", "", raw_site, flags=re.I).strip("/")
        if site and site not in site_list:
            site_list.append(site)
    type_list = []
    for raw_type in _split_operator_values(filetypes):
        clean = raw_type.lstrip(".").lower()
        if clean and clean not in type_list:
            type_list.append(clean)
    file_clause = ""
    if type_list:
        file_clause = " OR ".join(f"filetype:{ext}" for ext in type_list)
    date_clause = " ".join(
        part for part in (
            f"after:{_one_line(after, 40)}" if after else "",
            f"before:{_one_line(before, 40)}" if before else "",
        ) if part
    )
    lang_clause = f"lang:{_one_line(lang, 20).strip()}" if lang else ""
    out: List[str] = []
    seen: set[str] = set()
    for index, candidate in enumerate(candidates):
        parts = [candidate]
        if site_list:
            parts.append(f"site:{site_list[index % len(site_list)]}")
        if file_clause:
            parts.append(file_clause)
        if date_clause:
            parts.append(date_clause)
        if lang_clause:
            parts.append(lang_clause)
        clean = _one_line(" ".join(parts), 320)
        key = clean.lower()
        if clean and key not in seen:
            seen.add(key)
            out.append(clean)
        if len(out) >= limit:
            break
    return out


def load_provider_env(environ: Optional[dict] = None) -> dict:
    """Return environment plus known search-provider vars from project .env."""
    base = dict(os.environ if environ is None else environ)
    if environ is None:
        path = Path.cwd() / ".env"
        if path.is_file():
            try:
                parsed = scout.parse_dotenv(path.read_text(encoding="utf-8", errors="replace"))
            except Exception:  # noqa: BLE001
                parsed = {}
            for name in SEARCH_ENV_KEYS:
                if not str(base.get(name) or "").strip():
                    value = str(parsed.get(name) or "").strip()
                    if value:
                        base[name] = value
    return base


def provider_config(environ: Optional[dict] = None) -> Optional[dict]:
    """Detect the configured search provider, also reading a project .env."""
    env = load_provider_env(environ) if environ is None else dict(environ)
    return research.detect_provider(env)


SEARCH_PROVIDER_ENV = {
    "searxng": ["SOURCE_ANYTHING_SEARXNG_URL"],
    "brave": ["SOURCE_ANYTHING_BRAVE_API_KEY (or BRAVE_API_KEY)"],
    "tavily": ["SOURCE_ANYTHING_TAVILY_API_KEY (or TAVILY_API_KEY)"],
    "google_cse": [
        "SOURCE_ANYTHING_GOOGLE_CSE_KEY (or GOOGLE_CSE_KEY / GOOGLE_API_KEY)",
        "SOURCE_ANYTHING_GOOGLE_CSE_CX (or GOOGLE_CSE_CX)",
    ],
    "bing": ["SOURCE_ANYTHING_BING_API_KEY (or BING_SEARCH_V7_SUBSCRIPTION_KEY / BING_API_KEY)"],
    "mojeek": ["SOURCE_ANYTHING_MOJEEK_API_KEY (or MOJEEK_API_KEY)"],
    "marginalia": [
        "SOURCE_ANYTHING_MARGINALIA_URL or SOURCE_ANYTHING_MARGINALIA_API_KEY (or MARGINALIA_API_KEY)",
    ],
    "commoncrawl": ["SOURCE_ANYTHING_COMMONCRAWL_INDEX (or COMMONCRAWL_INDEX)"],
    "gdelt": ["SOURCE_ANYTHING_GDELT=1 (keyless opt-in) or SOURCE_ANYTHING_SEARCH_PROVIDER=gdelt"],
    "aggressive": [
        "--aggressive CLI flag or SOURCE_ANYTHING_SEARCH_PROVIDER=aggressive",
        "optional endpoint: SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL",
    ],
}


def _search_env_value(env: dict, *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def search_provider_status(env: Optional[dict] = None) -> dict:
    """Describe configured/unconfigured optional search providers (never prints secret values)."""
    env_map = load_provider_env() if env is None else dict(env)
    choice = str(env_map.get("SOURCE_ANYTHING_SEARCH_PROVIDER") or "").strip().lower() or "auto"
    config = research.detect_provider(env_map)
    active = str(config.get("name")) if isinstance(config, dict) and not config.get("error") else None
    error = str(config.get("error")) if isinstance(config, dict) and config.get("error") else None
    searx = _search_env_value(env_map, "SOURCE_ANYTHING_SEARXNG_URL")
    brave = _search_env_value(env_map, "SOURCE_ANYTHING_BRAVE_API_KEY", "BRAVE_API_KEY")
    tavily = _search_env_value(env_map, "SOURCE_ANYTHING_TAVILY_API_KEY", "TAVILY_API_KEY")
    google_key = _search_env_value(env_map, "SOURCE_ANYTHING_GOOGLE_CSE_KEY", "GOOGLE_CSE_KEY", "GOOGLE_API_KEY")
    google_cx = _search_env_value(env_map, "SOURCE_ANYTHING_GOOGLE_CSE_CX", "GOOGLE_CSE_CX")
    bing = _search_env_value(env_map, "SOURCE_ANYTHING_BING_API_KEY", "BING_SEARCH_V7_SUBSCRIPTION_KEY", "BING_API_KEY")
    mojeek = _search_env_value(env_map, "SOURCE_ANYTHING_MOJEEK_API_KEY", "MOJEEK_API_KEY")
    marginalia = _search_env_value(env_map, "SOURCE_ANYTHING_MARGINALIA_URL", "SOURCE_ANYTHING_MARGINALIA_API_KEY", "MARGINALIA_API_KEY")
    commoncrawl = _search_env_value(env_map, "SOURCE_ANYTHING_COMMONCRAWL_INDEX", "COMMONCRAWL_INDEX")
    gdelt_raw = _search_env_value(env_map, "SOURCE_ANYTHING_GDELT").lower()
    gdelt = gdelt_raw in ("1", "true", "yes", "on") or choice == "gdelt"
    providers = {
        "searxng": {"configured": bool(searx), "env": SEARCH_PROVIDER_ENV["searxng"]},
        "brave": {"configured": bool(brave), "env": SEARCH_PROVIDER_ENV["brave"]},
        "tavily": {"configured": bool(tavily), "env": SEARCH_PROVIDER_ENV["tavily"]},
        "google_cse": {"configured": bool(google_key and google_cx), "env": SEARCH_PROVIDER_ENV["google_cse"]},
        "bing": {"configured": bool(bing), "env": SEARCH_PROVIDER_ENV["bing"]},
        "mojeek": {"configured": bool(mojeek), "env": SEARCH_PROVIDER_ENV["mojeek"]},
        "marginalia": {"configured": bool(marginalia), "env": SEARCH_PROVIDER_ENV["marginalia"]},
        "commoncrawl": {"configured": bool(commoncrawl), "env": SEARCH_PROVIDER_ENV["commoncrawl"]},
        "gdelt": {
            "configured": bool(gdelt), "env": SEARCH_PROVIDER_ENV["gdelt"],
            "note": "keyless but opt-in; not auto-enabled without SOURCE_ANYTHING_GDELT=1 or explicit provider selection",
        },
        "aggressive": {
            "configured": choice == "aggressive", "env": SEARCH_PROVIDER_ENV["aggressive"],
            "note": "never auto-enabled; use --aggressive or explicit SOURCE_ANYTHING_SEARCH_PROVIDER=aggressive",
        },
    }
    return {
        "selection": choice,
        "active": active,
        "configured": [name for name, item in providers.items() if item.get("configured")],
        "unconfigured": [name for name, item in providers.items() if not item.get("configured")],
        "providers": providers,
        "error": error,
        "note": (
            "No optional search provider configured; discover still works with --url/--url-file seed URLs, "
            "or explicit --aggressive."
            if not providers["searxng"]["configured"] and not active and not error
            else "Provider values are read from the environment and project .env; secrets are never printed."
        ),
    }


def _walk_json_urls(node: Any, out: List[str]) -> None:
    if isinstance(node, str):
        value = node.strip()
        if value.startswith(("http://", "https://")):
            out.append(value)
        return
    if isinstance(node, list):
        for item in node:
            _walk_json_urls(item, out)
        return
    if isinstance(node, dict):
        found_explicit = False
        for key in ("url", "link", "href", "uri", "webpage_url", "source_url"):
            value = node.get(key)
            if isinstance(value, str) and value.strip().startswith(("http://", "https://")):
                out.append(value.strip())
                found_explicit = True
        # Recurse into common containers when this node has no direct URL keys.
        for key in ("results", "data", "items", "pages", "links", "sources", "organic_results", "web_pages"):
            if key in node and not found_explicit:
                _walk_json_urls(node[key], out)
        if not found_explicit and not any(key in node for key in ("results", "data", "items", "pages", "links", "sources", "organic_results", "web_pages")):
            for value in node.values():
                if isinstance(value, (dict, list)):
                    _walk_json_urls(value, out)


def load_urls_from_text(text: str, base_dir: Optional[Path] = None) -> List[str]:
    """Extract seed URLs from plain pasted search output, Markdown or JSON.

    Accepts one URL per line, arbitrary text containing URLs (e.g. copied
    citations or a host-agent search answer), JSON arrays/objects with ``url``/
    ``link``/``href`` fields, and Markdown links.
    """
    raw = str(text or "").lstrip("\ufeff").strip()
    if not raw:
        return []
    found: List[str] = []
    if raw[0] in "[{":
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if data is not None:
            _walk_json_urls(data, found)
    if not found:
        for match in re.finditer(r"https?://[^\s<>\"'`]+", raw):
            url = match.group(0).rstrip(".,;:!?")
            while url.endswith((")", "]", "}")) and url.count(url[-1]) > url.count({")": "(", "]": "[", "}": "{"}[url[-1]]):
                url = url[:-1]
            addr = _canonical(url)
            if addr:
                found.append(addr)
    if not found and base_dir is not None:
        for line in raw.splitlines():
            token = line.strip().strip("-*").strip()
            if token and "/" in token and not token.startswith(("http://", "https://")):
                candidate = Path(token)
                if not candidate.is_absolute():
                    candidate = base_dir / candidate
                if candidate.is_file():
                    try:
                        found.extend(load_urls_from_text(candidate.read_text(encoding="utf-8", errors="replace")))
                    except OSError:
                        pass
    result: List[str] = []
    seen: set[str] = set()
    for item in found:
        canon = _canonical(item)
        if not canon:
            continue
        key = research._dedupe_key(canon)
        if key in seen:
            continue
        seen.add(key)
        result.append(canon)
        if len(result) >= MAX_SEED_URLS:
            break
    return result


def load_urls_from_files(paths: Sequence[str], stdin: Any = None) -> Tuple[List[dict], List[dict]]:
    """Read URLs from files (or ``-`` for stdin). Returns (entries, errors)."""
    entries: List[dict] = []
    errors: List[dict] = []
    for raw_path in paths:
        path_text = str(raw_path or "").strip()
        if not path_text:
            continue
        if path_text == "-":
            text = stdin.read() if stdin is not None else ""
            source_label = "stdin"
        else:
            path = Path(path_text).expanduser()
            if not path.is_file():
                errors.append({"source": "url_file", "url": path_text, "message": "URL file not found"})
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                errors.append({"source": "url_file", "url": path_text, "message": f"could not read URL file: {exc}"})
                continue
            source_label = str(path)
        for url in load_urls_from_text(text, base_dir=Path(path_text).expanduser().parent if path_text != "-" else None):
            entries.append({"url": url, "source": "url_file", "source_ref": source_label})
    return entries, errors


# --------------------------------------------------------------------------
# Search provider fan-out
# --------------------------------------------------------------------------

def search_open_web(
    query: str,
    *,
    provider: Optional[dict] = None,
    env: Optional[dict] = None,
    limit: int = DEFAULT_SEARCH_LIMIT,
    queries: int = DEFAULT_QUERIES,
    timeout: float = DEFAULT_TIMEOUT,
    sites: Optional[Sequence[str]] = None,
    filetypes: Optional[Sequence[str]] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    lang: Optional[str] = None,
    aggressive: bool = False,
) -> dict:
    """Run expanded queries through the configured search provider and dedupe hits."""
    total_limit = _clamp_int(limit, DEFAULT_SEARCH_LIMIT, 1, MAX_SEARCH_LIMIT)
    config = provider if provider is not None else provider_config(env)
    aggressive_used = False
    if not config and aggressive and _one_line(query):
        env_map = env if env is not None else os.environ
        config = {
            "name": "aggressive_html",
            "base_url": str(env_map.get("SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL") or "").strip()
            or research._DEFAULT_AGGRESSIVE_SEARCH_URL,
        }
        aggressive_used = True
    summary: dict = {
        "name": (config or {}).get("name") if isinstance(config, dict) else None,
        "configured": bool(config),
        "enabled": bool(config and not config.get("error")),
        "queries": [],
        "results_count": 0,
        "errors": [],
        "note": None,
    }
    if aggressive_used:
        summary["note"] = (
            "Aggressive opt-in HTML search fallback enabled (no provider configured); "
            "best-effort public search-result HTML, no challenge/login bypass — review search-engine terms yourself."
        )
    if not config:
        summary["note"] = (
            "No optional search provider configured. Use your agent's own web search and pass result URLs "
            "with --url / --url-file, or configure SearXNG/Brave/Tavily/Google CSE/Bing/Mojeek/Marginalia/"
            "Common Crawl/GDELT (environment or project .env), or pass --aggressive for the opt-in HTML fallback."
        )
        return {"provider": summary, "queries": [], "results": [], "errors": []}
    if isinstance(config, dict) and config.get("error"):
        message = str(config.get("error") or "search provider configuration error")
        summary["note"] = message
        summary["errors"].append(message)
        return {
            "provider": summary,
            "queries": [],
            "results": [],
            "errors": [{"source": f"provider:{summary.get('name') or 'search'}", "url": None, "message": message}],
        }

    query_list = expand_queries(
        query, queries, sites=sites, filetypes=filetypes, after=after, before=before, lang=lang
    )
    if not query_list:
        summary["note"] = "empty query; no provider search was run"
        return {"provider": summary, "queries": [], "results": [], "errors": []}
    per_query = max(2, min(20, int(math.ceil(total_limit / float(len(query_list))))))
    results: List[dict] = []
    seen: set[str] = set()
    errors: List[dict] = []
    for variant in query_list:
        if len(results) >= total_limit:
            break
        block = research.run_search_provider(config, variant, per_query, timeout)
        rows = block.get("results") or []
        error = block.get("error")
        summary["queries"].append(
            {"query": variant, "count": len(rows), "error": _one_line(error, 240) if error else None}
        )
        if error:
            errors.append(
                {
                    "source": f"provider:{summary.get('name') or 'search'}",
                    "url": None,
                    "query": variant,
                    "message": _one_line(error, 300),
                }
            )
            continue
        for rank, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                continue
            canon = _canonical(row.get("url"))
            if not canon:
                continue
            key = research._dedupe_key(canon)
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "url": canon,
                    "title": _one_line(row.get("title"), 200),
                    "snippet": _one_line(row.get("snippet"), 300),
                    "engine": _one_line(row.get("engine"), 60) or summary.get("name"),
                    "query": variant,
                    "rank": rank,
                }
            )
            if len(results) >= total_limit:
                break
    summary["results_count"] = len(results)
    if not summary["errors"]:
        summary["errors"] = [item["message"] for item in errors]
    return {"provider": summary, "queries": query_list, "results": results, "errors": errors}


# --------------------------------------------------------------------------
# Bounded HTTP client and robots.txt policy
# --------------------------------------------------------------------------

def default_http_transport(
    url: str,
    *,
    accept: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_PAGE_BYTES,
    method: str = "GET",
    range_bytes: bool = False,
) -> dict:
    """Fetch one URL, reading bodies only for text/HTML/XML/JSON types.

    ``HEAD`` and tiny ``Range: bytes=0-0`` GET probes return headers/content-type
    without downloading media. Binary media responses on normal GETs also
    return headers/content-type without reading the body.
    """
    http_method = str(method or "GET").upper()
    headers = {
        "User-Agent": research._user_agent(),
        "Accept": accept or HTML_ACCEPT,
        "Accept-Language": "en-US,en;q=0.8",
    }
    if range_bytes:
        headers["Range"] = "bytes=0-0"
    request = urllib.request.Request(url, headers=headers, method=http_method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200) or 200
            final_url = response.geturl()
            content_type = (response.headers.get("Content-Type") or "").lower()
            ctype = (response.headers.get_content_type() or "").lower()
            charset = response.headers.get_content_charset()
            encoding = (response.headers.get("Content-Encoding") or "").lower()
            if http_method == "HEAD":
                return {
                    "status": status,
                    "final_url": final_url,
                    "content_type": ctype or content_type,
                    "text": "",
                    "bytes": 0,
                    "truncated": False,
                }
            readable = (
                not ctype
                or ctype.startswith("text/")
                or ctype in (
                    "application/xhtml+xml", "application/xml", "application/rss+xml",
                    "application/atom+xml", "application/json", "application/ld+json",
                    "application/x-ndjson",
                )
            )
            if not readable:
                return {
                    "status": status,
                    "final_url": final_url,
                    "content_type": ctype or content_type,
                    "text": "",
                    "bytes": 0,
                    "truncated": False,
                }
            raw = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        reason = exc.reason or ""
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        if code in (401, 403, 407, 429, 451):
            detail = f"HTTP {code} {reason}: access blocked, rate-limited or behind a challenge; not bypassed"
        else:
            detail = f"HTTP {code} {reason}"
        raise research.FetchError(f"{detail} ({url})", status=code) from None
    except (TimeoutError, OSError) as exc:
        if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
            raise research.FetchError(f"request timed out after {timeout}s ({url})") from exc
        raise research.FetchError(f"request failed ({url}): {type(exc).__name__}: {exc}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, OSError)) and "timed out" in str(reason).lower():
            raise research.FetchError(f"request timed out after {timeout}s ({url})") from exc
        raise research.FetchError(f"network error ({url}): {reason}") from exc
    except Exception as exc:  # noqa: BLE001
        raise research.FetchError(f"request failed ({url}): {type(exc).__name__}: {exc}") from exc

    wire_truncated = len(raw) > max_bytes
    if raw[:2] == b"\x1f\x8b" or encoding == "gzip":
        try:
            raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, max_bytes + 1)
        except zlib.error:
            raw = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else b""
    truncated = wire_truncated or len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    try:
        if charset:
            import codecs

            codecs.lookup(charset)
        else:
            charset = "utf-8"
    except LookupError:
        charset = "utf-8"
    try:
        text = raw.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        text = raw.decode("utf-8", errors="replace")
    return {
        "status": status,
        "final_url": final_url,
        "content_type": ctype or content_type,
        "text": text,
        "bytes": len(raw),
        "truncated": truncated,
    }


class WebFetcher:
    """Small bounded HTTP client with counters and injectable transport."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        transport: Optional[Callable[..., dict]] = None,
    ):
        self.timeout = _clamp_float(timeout, DEFAULT_TIMEOUT, 1.0, 120.0)
        self.transport = transport or default_http_transport
        self.requests = 0
        self.bytes = 0

    def _call(
        self,
        url: str,
        *,
        accept: Optional[str] = None,
        timeout: Optional[float] = None,
        max_bytes: int = MAX_PAGE_BYTES,
        method: str = "GET",
        range_bytes: bool = False,
    ) -> dict:
        if not _is_http_url(url):
            raise research.FetchError(f"not an http(s) URL: {url!r}")
        self.requests += 1
        try:
            response = self.transport(
                url,
                accept=accept or HTML_ACCEPT,
                timeout=float(timeout or self.timeout),
                max_bytes=int(max_bytes),
                method=method,
                range_bytes=bool(range_bytes),
            )
        except research.FetchError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise research.FetchError(f"request failed ({url}): {type(exc).__name__}: {exc}") from exc
        if not isinstance(response, dict):
            raise research.FetchError(f"invalid response for {url}")
        response = dict(response)
        response.setdefault("status", 200)
        response.setdefault("final_url", url)
        response.setdefault("content_type", "")
        response.setdefault("text", "")
        response.setdefault("bytes", len(str(response.get("text") or "").encode("utf-8", errors="replace")))
        response.setdefault("truncated", False)
        self.bytes += int(response.get("bytes") or 0)
        return response

    def fetch(
        self,
        url: str,
        *,
        accept: Optional[str] = None,
        timeout: Optional[float] = None,
        max_bytes: int = MAX_PAGE_BYTES,
    ) -> dict:
        response = self._call(
            url, accept=accept, timeout=timeout, max_bytes=max_bytes, method="GET", range_bytes=False
        )
        final_url = str(response.get("final_url") or url)
        ctype = str(response.get("content_type") or "").lower()
        text = str(response.get("text") or "")
        if research._is_html_type(ctype):
            if research._looks_like_challenge(final_url, text):
                raise research.FetchError(
                    f"bot challenge page at {final_url}; skipped (Source Anything never bypasses challenges)"
                )
            if research._looks_like_login_url(final_url):
                raise research.FetchError(
                    f"redirected to a login page ({final_url}); skipped (never bypassed)"
                )
        return response

    def probe(self, url: str, *, timeout: Optional[float] = None) -> dict:
        """Bounded HEAD + tiny Range GET fallback for direct-candidate validation."""
        probe_timeout = min(self.timeout, VALIDATION_MAX_TIMEOUT)
        if timeout is not None:
            probe_timeout = min(float(timeout), VALIDATION_MAX_TIMEOUT)
        head_error: Optional[research.FetchError] = None
        try:
            response = self._call(
                url, accept="*/*", timeout=probe_timeout, max_bytes=2048, method="HEAD", range_bytes=False
            )
        except research.FetchError as exc:
            status = getattr(exc, "status", None)
            if status in (400, 403, 405, 501):
                head_error = exc
            else:
                return {
                    "ok": False, "method": "HEAD", "status": status,
                    "error": research._one_line(str(exc), 240),
                }
        else:
            ctype = str(response.get("content_type") or "").strip()
            status = int(response.get("status") or 200)
            if status in (400, 403, 405, 501) or not ctype:
                if status not in (400, 403, 405, 501) and ctype:
                    return {
                        "ok": True, "method": "HEAD", "status": status,
                        "final_url": response.get("final_url") or url,
                        "content_type": ctype,
                    }
                head_error = research.FetchError(f"HEAD HTTP {status}", status=status)
            else:
                return {
                    "ok": True, "method": "HEAD", "status": status,
                    "final_url": response.get("final_url") or url,
                    "content_type": ctype,
                }
        try:
            response = self._call(
                url, accept="*/*", timeout=probe_timeout, max_bytes=2048, method="GET", range_bytes=True
            )
        except research.FetchError as exc:
            return {
                "ok": False, "method": "GET range", "status": getattr(exc, "status", None),
                "error": research._one_line(str(exc), 240),
            }
        return {
            "ok": True, "method": "GET range", "status": int(response.get("status") or 200),
            "final_url": response.get("final_url") or url,
            "content_type": str(response.get("content_type") or "").strip(),
        }


class RobotsPolicy:
    """Cached robots.txt checks for crawled pages; conservative on blocked origins."""

    def __init__(self, fetcher: WebFetcher):
        self.fetcher = fetcher
        self.cache: Dict[str, dict] = {}

    def _load(self, origin: str) -> dict:
        if origin in self.cache:
            return self.cache[origin]
        entry: dict = {"rules": [], "blocked": None, "note": None}
        try:
            response = self.fetcher.fetch(
                origin + "/robots.txt",
                accept="text/plain,*/*;q=0.5",
                timeout=min(self.fetcher.timeout, ROBOTS_TIMEOUT),
                max_bytes=MAX_ROBOTS_BYTES,
            )
        except research.FetchError as exc:
            status = getattr(exc, "status", None)
            if status in (404, 410):
                entry["note"] = f"robots.txt HTTP {status} (no rules)"
            else:
                entry["blocked"] = f"robots.txt unavailable ({research._one_line(str(exc), 180)}); not crawling this host"
        else:
            ctype = str(response.get("content_type") or "").lower()
            if not ctype or research._is_textual_type(ctype):
                parsed = research.parse_robots(str(response.get("text") or ""))
                entry["rules"] = parsed.get("rules") or []
                entry["note"] = "robots.txt rules loaded"
            else:
                entry["note"] = f"robots.txt returned non-text content ({ctype}); no rules"
        self.cache[origin] = entry
        return entry

    def allows(self, url: str) -> Tuple[bool, str]:
        origin = _origin(url)
        if not origin:
            return False, "invalid origin"
        entry = self._load(origin)
        if entry.get("blocked"):
            return False, str(entry["blocked"])
        parts = urllib.parse.urlsplit(url)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        if research.robots_allows(path, entry.get("rules") or []):
            return True, ""
        return False, f"disallowed by robots.txt ({path})"


# --------------------------------------------------------------------------
# Page metadata, link scoring and packing
# --------------------------------------------------------------------------

def _extract_meta(html_text: str) -> dict:
    metas: Dict[str, str] = {}
    for match in _META_TAG_RE.finditer(html_text or ""):
        attrs: Dict[str, str] = {}
        for attr in _ATTR_RE.finditer(match.group(1)):
            key = attr.group(1).lower()
            value = attr.group(2) if attr.group(2) is not None else (attr.group(3) if attr.group(3) is not None else attr.group(4))
            if key and value is not None and key not in attrs:
                attrs[key] = html.unescape(value.strip())
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        content = attrs.get("content") or attrs.get("value") or ""
        if key and content and key not in metas:
            metas[key] = content
    title = metas.get("og:title") or metas.get("twitter:title") or ""
    description = metas.get("og:description") or metas.get("twitter:description") or metas.get("description") or ""
    image = metas.get("og:image") or metas.get("og:image:url") or metas.get("twitter:image") or ""
    site_name = metas.get("og:site_name") or ""
    return {
        "title": _one_line(title, 200) or None,
        "description": _one_line(description, 400) or None,
        "image": _one_line(image, 500) or None,
        "site_name": _one_line(site_name, 120) or None,
    }


def _extract_img_candidates(
    html_text: str,
    base_url: str,
    *,
    page_title: str,
    query: str,
    limit: int = 12,
) -> List[dict]:
    """Extract plausible in-page photo candidates from <img> tags (bounded)."""
    out: List[dict] = []
    seen: set[str] = set()
    for match in _IMG_TAG_RE.finditer(html_text or ""):
        attrs: Dict[str, str] = {}
        for attr in _ATTR_RE.finditer(match.group(1)):
            key = attr.group(1).lower()
            value = attr.group(2) if attr.group(2) is not None else (attr.group(3) if attr.group(3) is not None else attr.group(4))
            if key and value is not None and key not in attrs:
                attrs[key] = html.unescape(value.strip())
        if attrs.get("width", "").strip().isdigit() and int(attrs["width"]) < 100:
            continue
        if attrs.get("height", "").strip().isdigit() and int(attrs["height"]) < 80:
            continue
        raw_url = ""
        for key in ("src", "data-src", "data-lazy-src", "data-original"):
            value = attrs.get(key) or ""
            if value and not value.lower().startswith(("data:", "blob:", "javascript:")):
                raw_url = value
                break
        if not raw_url:
            for key in ("srcset", "data-srcset"):
                value = attrs.get(key) or ""
                first = value.split(",", 1)[0].strip().split()
                if first and not first[0].lower().startswith(("data:", "blob:", "javascript:")):
                    raw_url = first[0]
                    break
        if not raw_url:
            continue
        url = _canonical(raw_url, base_url)
        if not url:
            continue
        ext = _extension(url)
        if ext not in IMAGE_EXTS:
            continue
        alt = _one_line(attrs.get("alt") or attrs.get("title"), 160)
        if _is_icon_or_thumb(url, alt):
            continue
        key = _canonical_key(url)
        if key in seen:
            continue
        hits = _topic_hits(query, [url, alt])
        if query and not hits:
            continue
        seen.add(key)
        cls = {"kind": "direct", "media_kind": "image", "extension": ext, "downloadable": True, "base_score": 1.6}
        candidate = _candidate(
            url, cls,
            title=alt or page_title,
            discovered_via="img",
            evidence="img tag" + (f": alt={alt}" if alt else ""),
            page_url=base_url,
            page_title=page_title,
            query=query,
            page_texts=[alt],
        )
        out.append(candidate)
        if len(out) >= limit:
            break
    return out


def _link_relevance(url: str, text: str, query: str) -> Tuple[float, List[str], List[str]]:
    """Score a candidate page link against subject terms and media hints."""
    hints, hint_words = _media_hint_score(url, text)
    hits = _topic_hits(query, [url, text])
    score = hints * 0.45 + len(hits) * 1.5
    return score, hits, hint_words


def _should_follow_link(
    url: str,
    text: str,
    *,
    query: str,
    same_site_bonus: bool,
    cross_site: bool,
) -> Optional[dict]:
    if _is_login_like_url(url) or _is_share_or_tracker_url(url):
        return None
    if _feed_or_sitemap_url(url):
        return None
    if _is_boilerplate(url, text):
        return None
    if _is_social_host(url) and _social_media_url(url) is not True:
        return None
    if not cross_site and not same_site_bonus:
        return None
    if not (url.startswith("http://") or url.startswith("https://")):
        return None
    parts = urllib.parse.urlsplit(url)
    if not parts.netloc:
        return None
    ext = _extension(url)
    if ext in SKIP_EXTS:
        return None
    filename = Path(urllib.parse.unquote(parts.path or "")).name
    if ext in IMAGE_EXTS and research._is_icon_like(filename):
        return None
    path_low = (parts.path or "/").lower().rstrip("/")
    # Never follow homepages, site-root navigation or taxonomy/archive listings.
    if path_low in ("", "/"):
        return None
    if _NAV_PATH_RE.search("/" + path_low.strip("/") + "/"):
        return None
    raw_text = _one_line(text, 200)
    tokens = set(re.findall(r"[a-z0-9]+", (raw_text + " " + urllib.parse.unquote(parts.path or "")).lower()))
    noise_hits = sum(1 for token in tokens if token in _SKIP_LINK_WORDS)
    if tokens and noise_hits >= max(1, len(tokens) // 2) and not _topic_hits(query, [url, raw_text]):
        return None
    score, hits, hint_words = _link_relevance(url, raw_text, query)
    if same_site_bonus:
        score += 0.25
    if not cross_site:
        score -= 1.2
    if query:
        if len(hits) < _required_topic_hits(len(_topic_tokens(query))):
            return None
    elif not hint_words:
        return None
    threshold = 0.8 if query else 0.45
    if score < threshold:
        return None
    return {"score": round(score, 2), "token_hits": hits, "hint_words": hint_words[:4]}


def _canonical_key(url: str) -> str:
    return research._dedupe_key(url)


def _content_type_family(content_type: str) -> str:
    ctype = (content_type or "").lower().split(";")[0].strip()
    if ctype in ("text/html", "application/xhtml+xml") or ctype == "application/xhtml+xml":
        return "html"
    if ctype in ("application/rss+xml", "application/atom+xml", "application/rdf+xml"):
        return "feed"
    if ctype in ("application/xml", "text/xml"):
        return "xml"
    if ctype in ("application/json", "application/ld+json", "text/plain"):
        return "text"
    if ctype.startswith("video/") or ctype.startswith("audio/") or ctype.startswith("image/"):
        return "media"
    if ctype.startswith("application/vnd.apple.mpegurl") or ctype in ("application/x-mpegurl", "application/dash+xml"):
        return "media"
    if not ctype:
        return "unknown"
    return "other"


def _feed_or_sitemap_url(url: str) -> Optional[str]:
    path = urllib.parse.unquote(_path(url))
    if _SITEMAP_PATH_RE.search(path):
        return "sitemap"
    if _FEED_PATH_RE.search(path) or path.lower().endswith((".rss", ".atom", ".rss.xml", ".atom.xml")):
        return "feed"
    return None


def _guess_player_candidate(url: str, text: str) -> Optional[dict]:
    """Recognise single-video player pages vs channel/playlist pages."""
    host = _host(url)
    if not host:
        return None
    bare = host[4:] if host.startswith("www.") else host
    # Archive.org item pages are HTML pages with embedded media, not player URLs.
    if bare in ("archive.org", "web.archive.org") or bare.endswith(".archive.org"):
        return None
    social = _social_media_url(url)
    if social is False:
        return {
            "kind": "player_page", "media_kind": "video", "extension": None,
            "downloadable": False, "base_score": 0.5,
            "note": "social platform profile/page; pass a direct post/reel/video URL instead",
        }
    if social is True:
        return {"kind": "embed", "media_kind": "video", "extension": None, "downloadable": True, "base_score": 3.0, "note": "social media post/reel/video"}
    if not (embed.is_known_player(url) or research._is_video_platform_host(host)):
        return None
    cls = research.classify_link(url, text, same_site=True)
    if cls and cls.get("kind") in ("embed", "media", "stream") and cls.get("downloadable"):
        return {
            "kind": "embed",
            "media_kind": "video",
            "extension": None,
            "downloadable": True,
            "base_score": 3.0,
            "note": cls.get("note"),
        }
    # Other known-player hosts (iframe/player endpoints) are still useful leads.
    if embed.is_known_player(url) and not cls:
        return {
            "kind": "iframe",
            "media_kind": "video",
            "extension": None,
            "downloadable": True,
            "base_score": 2.6,
            "note": "known player endpoint",
        }
    if cls and not cls.get("downloadable"):
        return {
            "kind": "player_page",
            "media_kind": "video",
            "extension": None,
            "downloadable": False,
            "base_score": 1.0,
            "note": cls.get("note") or "player channel/playlist page; not a single media URL",
        }
    return None


def _guess_media_candidate(url: str, text: str = "") -> Optional[dict]:
    ext = _extension(url)
    media_kind = _media_kind_for_ext(ext)
    if ext in DOC_EXTS:
        return {
            "kind": "document",
            "media_kind": "document",
            "extension": ext,
            "downloadable": False,
            "base_score": 1.5,
            "note": "document/archive file; not extracted as media",
        }
    if ext in VIDEO_EXTS:
        return {"kind": "direct", "media_kind": "video", "extension": ext, "downloadable": True, "base_score": 2.8}
    if ext in STREAM_EXTS:
        return {"kind": "stream", "media_kind": "video", "extension": ext, "downloadable": True, "base_score": 3.5}
    if ext in AUDIO_EXTS:
        return {"kind": "direct", "media_kind": "audio", "extension": ext, "downloadable": True, "base_score": 3.1}
    if ext in IMAGE_EXTS:
        if _is_icon_or_thumb(url, text):
            return None
        return {"kind": "direct", "media_kind": "image", "extension": ext, "downloadable": True, "base_score": 2.4}
    return None


def _classify_url(url: str, text: str = "") -> Optional[dict]:
    if _is_ui_asset_path(url) or _is_boilerplate(url, text):
        return None
    archive = _archive_route(url)
    if archive:
        if archive["route"] == "details":
            # Archive item pages are HTML (crawl them); /details/<file>.mp4 is never direct media.
            return None
        if archive["route"] == "embed":
            return {
                "kind": "iframe", "media_kind": "video", "extension": None,
                "downloadable": True, "base_score": 2.2,
                "note": "Archive.org embed page (iframe/player), not a direct media file",
            }
        if archive["route"] == "download" and archive.get("file"):
            media = _guess_media_candidate(url, text)
            if media and media.get("kind") != "document":
                return media
        return None
    player = _guess_player_candidate(url, text)
    if player:
        return player
    return _guess_media_candidate(url, text)


# --------------------------------------------------------------------------
# Candidate packing
# --------------------------------------------------------------------------

def _score_to_confidence(score: float) -> float:
    return round(max(0.10, min(0.96, 0.22 + 0.085 * max(0.0, float(score)))), 2)


def _candidate(
    url: str,
    classified: dict,
    *,
    title: str,
    discovered_via: str,
    evidence: str,
    page_url: Optional[str],
    page_title: Optional[str],
    query: str,
    page_texts: Optional[Sequence[Any]] = None,
    provider_info: Optional[dict] = None,
    extra_score: float = 0.0,
) -> dict:
    hints, hint_words = _media_hint_score(url, title)
    texts = [title, page_title, page_url or ""] + list(page_texts or [])
    hits = _token_hits(query, texts)
    base_score = float(classified.get("base_score") or 2.4)
    score = base_score + extra_score + min(1.2, 0.4 * hints) + min(2.4, 0.9 * len(hits))
    if classified.get("media_kind") == "image":
        score -= 0.3
        if not hits and not hint_words:
            score -= 0.3
    score = round(score, 2)
    confidence = _score_to_confidence(score)
    reason_bits = [evidence]
    if hits:
        reason_bits.append("matched query terms: " + ", ".join(hits[:5]))
    elif hint_words:
        reason_bits.append("media terms: " + ", ".join(hint_words[:4]))
    if provider_info and provider_info.get("query"):
        reason_bits.append(f"provider query: {_one_line(provider_info['query'], 100)}")
    item: dict = {
        "url": url,
        "kind": classified.get("kind") or "page",
        "media_kind": classified.get("media_kind"),
        "extension": classified.get("extension") or (_extension(url) or None),
        "downloadable": bool(classified.get("downloadable", True)),
        "title": _one_line(title or _fallback_title(url), 180),
        "confidence": confidence,
        "score": score,
        "discovered_via": discovered_via,
        "evidence": _one_line(evidence, 200),
        "reason": _one_line("; ".join(reason_bits), 320),
        "page_url": page_url,
        "page_title": _one_line(page_title, 180) if page_title else None,
        "page_origin": _origin(page_url) if page_url else None,
        "found_on": page_url,
        "note": classified.get("note"),
    }
    if hits:
        item["matched_terms"] = hits[:6]
    if hint_words:
        item["media_terms"] = hint_words[:5]
    if provider_info:
        for key in ("query", "rank", "engine"):
            value = provider_info.get(key)
            if value not in (None, ""):
                item[f"provider_{key}"] = value
    return item


def _merge_candidate(existing: dict, incoming: dict) -> None:
    older_pages = list(existing.get("also_found_on") or [])
    new_page = incoming.get("page_url")
    old_page = existing.get("page_url")
    if new_page and new_page != old_page and new_page not in older_pages:
        older_pages.append(new_page)
    if older_pages:
        existing["also_found_on"] = older_pages[:8]
    if incoming.get("score", 0) > existing.get("score", 0):
        keep = {key: existing[key] for key in ("also_found_on", "also_found_via") if key in existing}
        existing.clear()
        existing.update(incoming)
        if older_pages:
            existing["also_found_on"] = older_pages[:8]
        for key, value in keep.items():
            existing.setdefault(key, value)
    extras = list(existing.get("also_found_via") or [])
    via = incoming.get("discovered_via")
    if via and via != existing.get("discovered_via") and via not in extras:
        extras.append(via)
        existing["also_found_via"] = extras
    rank = existing.get("provider_rank")
    inc_rank = incoming.get("provider_rank")
    if isinstance(inc_rank, int) and (not isinstance(rank, int) or inc_rank < rank):
        existing["provider_rank"] = inc_rank


# --------------------------------------------------------------------------
# Main crawl
# --------------------------------------------------------------------------

def _normalize_seed(seed: Any, default_source: str = "url") -> Optional[dict]:
    if isinstance(seed, dict):
        raw = seed.get("url") or seed.get("link") or seed.get("href")
        canon = _canonical(raw)
        if not canon:
            return None
        entry = {
            "url": canon,
            "title": _one_line(seed.get("title"), 200) or None,
            "snippet": _one_line(seed.get("snippet"), 300) or None,
            "source": str(seed.get("source") or default_source),
            "provider": seed.get("provider"),
            "provider_queries": list(seed.get("provider_queries") or ([seed.get("query")] if seed.get("query") else [])),
            "provider_rank": seed.get("rank") if seed.get("rank") is not None else seed.get("provider_rank"),
            "engine": seed.get("engine"),
            "source_ref": seed.get("source_ref"),
        }
        return entry
    canon = _canonical(seed)
    if not canon:
        return None
    return {
        "url": canon, "title": None, "snippet": None, "source": default_source,
        "provider": None, "provider_queries": [], "provider_rank": None,
        "engine": None, "source_ref": None,
    }


def _merge_seed(target: dict, incoming: dict) -> None:
    if not target.get("title") and incoming.get("title"):
        target["title"] = incoming["title"]
    if not target.get("snippet") and incoming.get("snippet"):
        target["snippet"] = incoming["snippet"]
    for query in incoming.get("provider_queries") or []:
        if query not in (target.get("provider_queries") or []):
            target.setdefault("provider_queries", []).append(query)
    if incoming.get("provider") and not target.get("provider"):
        target["provider"] = incoming["provider"]
    if isinstance(incoming.get("provider_rank"), int):
        rank = target.get("provider_rank")
        if not isinstance(rank, int) or incoming["provider_rank"] < rank:
            target["provider_rank"] = incoming["provider_rank"]
    if incoming.get("engine") and not target.get("engine"):
        target["engine"] = incoming["engine"]


def _host_delay(
    last_request: Dict[str, float],
    host: str,
    delay: float,
    sleep: Callable[[float], None],
) -> None:
    if delay <= 0 or not host:
        return
    now = time.monotonic()
    previous = last_request.get(host)
    if previous is not None:
        wait = delay - (now - previous)
        if wait > 0:
            sleep(wait)
    last_request[host] = time.monotonic()


def _sorted_media_from_embedded(
    embedded: dict,
    *,
    page_url: str,
    page_title: str,
    page_texts: Sequence[Any],
    query: str,
    provider_info: Optional[dict],
    rendered: bool,
) -> List[dict]:
    out: List[dict] = []
    for candidate in embedded.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        kind = str(candidate.get("kind") or "").lower()
        if kind == "render":
            continue
        raw_url = candidate.get("url")
        url = _canonical(raw_url, page_url)
        if not url or _is_login_like_url(url):
            continue
        ext = _extension(url) or (str(candidate.get("extension") or "").lower() or "")
        if _is_ui_asset_path(url) or _is_icon_or_thumb(url, page_title):
            continue
        archive = _archive_route(url)
        if archive:
            if archive["route"] == "details":
                continue
            if archive["route"] == "embed":
                kind = "iframe"
        if kind in ("direct", "media"):
            if ext in STREAM_EXTS:
                kind = "stream"
                media_kind = "video"
            elif ext in AUDIO_EXTS:
                media_kind = "audio"
            elif ext in IMAGE_EXTS:
                media_kind = "image"
            elif ext in VIDEO_EXTS or not ext:
                media_kind = "video"
            else:
                media_kind = _media_kind_for_ext(ext) or "video"
            base_score = 3.2 if media_kind != "image" else 2.2
            cls = {"kind": "direct", "media_kind": media_kind, "extension": ext or None, "downloadable": True, "base_score": base_score}
        elif kind == "stream":
            cls = {"kind": "stream", "media_kind": "video", "extension": ext or None, "downloadable": True, "base_score": 3.0}
        elif kind == "iframe":
            if _is_social_host(url) and _social_media_url(url) is not True:
                continue
            known = embed.is_known_player(url)
            cls = {
                "kind": "iframe", "media_kind": "video", "extension": ext or None, "downloadable": True,
                "base_score": 2.8 if known else 2.2, "note": "iframe/player URL; download auto tries yt-dlp/embedded" if not known else None,
            }
        else:
            continue
        source_desc = str(candidate.get("source") or "embedded")
        evidence = ("rendered page: " if rendered else "embedded: ") + source_desc
        item = _candidate(
            url, cls,
            title=page_title or _fallback_title(url),
            discovered_via="embedded",
            evidence=evidence,
            page_url=page_url,
            page_title=page_title,
            query=query,
            page_texts=page_texts,
            provider_info=provider_info,
        )
        out.append(item)
    return out


def _oembed_candidates(
    client: "WebFetcher",
    oembed_urls: Sequence[str],
    *,
    page_url: str,
    page_title: str,
    page_texts: Sequence[Any],
    query: str,
    provider_info: Optional[dict],
    robots: "RobotsPolicy",
    timeout: float,
    stats: dict,
    skipped: List[dict],
) -> List[dict]:
    """Fetch a page's oEmbed discovery endpoint and turn its payload into candidates."""
    out: List[dict] = []
    for endpoint in list(oembed_urls or [])[:1]:
        if not _is_http_url(endpoint) or _is_login_like_url(endpoint):
            continue
        allowed, reason = robots.allows(endpoint)
        if not allowed:
            skipped.append({"url": endpoint, "source": "oembed", "reason": reason})
            continue
        try:
            response = client.fetch(
                endpoint,
                accept="application/json,text/xml;q=0.5,*/*;q=0.1",
                timeout=min(10.0, float(timeout)),
                max_bytes=262_144,
            )
        except research.FetchError as exc:
            skipped.append(
                {"url": endpoint, "source": "oembed", "reason": f"oEmbed fetch failed: {_one_line(str(exc), 180)}"}
            )
            continue
        stats["oembed_endpoints_fetched"] = int(stats.get("oembed_endpoints_fetched") or 0) + 1
        raw_text = str(response.get("text") or "")
        if not raw_text.strip():
            continue
        oembed_title = page_title
        embedded_html = ""
        direct_values: List[str] = []
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            oembed_title = _one_line(data.get("title"), 180) or page_title
            html_value = data.get("html")
            if isinstance(html_value, str) and html_value.strip():
                embedded_html = html_value
            for key in ("url", "video_url", "content_url"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    direct_values.append(value.strip())
        else:
            embedded_html = raw_text[:100_000]
        embedded_payloads: List[dict] = []
        if embedded_html:
            parsed = embed.extract_embedded(embedded_html, page_url)
            for candidate in parsed.get("candidates") or []:
                if not isinstance(candidate, dict) or candidate.get("kind") == "render":
                    continue
                item = dict(candidate)
                item["source"] = "oEmbed " + str(item.get("source") or "payload")
                embedded_payloads.append(item)
        for item in _sorted_media_from_embedded(
            {"candidates": embedded_payloads},
            page_url=page_url,
            page_title=oembed_title,
            page_texts=page_texts + [oembed_title],
            query=query,
            provider_info=provider_info,
            rendered=False,
        ):
            item["discovered_via"] = "oembed"
            out.append(item)
        for raw_value in direct_values:
            url = _canonical(raw_value, page_url)
            if not url or _is_login_like_url(url):
                continue
            cls = _classify_url(url, oembed_title)
            if not cls or not cls.get("downloadable") or cls.get("kind") == "document":
                continue
            out.append(
                _candidate(
                    url, cls,
                    title=oembed_title or _fallback_title(url),
                    discovered_via="oembed",
                    evidence="oEmbed url field",
                    page_url=page_url,
                    page_title=page_title,
                    query=query,
                    page_texts=page_texts + [oembed_title],
                    provider_info=provider_info,
                )
            )
    return out


def _feed_candidates_and_links(
    feed: dict,
    *,
    feed_url: str,
    query: str,
    depth: int,
    max_depth: int,
    follow_cross_site: bool,
    enqueue: Callable[[str, int, Optional[str], str, float, Optional[dict]], bool],
) -> Tuple[List[dict], int]:
    candidates: List[dict] = []
    queued = 0
    feed_title = _one_line(feed.get("title"), 180) or _fallback_title(feed_url)
    raw_items = [item for item in (feed.get("items") or []) if isinstance(item, dict)]
    if query:
        # Process the most query-relevant feed items first so a long feed cannot
        # crowd the page queue with low-relevance entries before useful ones.
        def _scored_feed_item(pair: Tuple[int, dict]) -> Tuple[float, int]:
            pos, item = pair
            score, _hits, _words = _link_relevance(
                str(item.get("url") or ""), str(item.get("title") or "") + " " + str(item.get("content") or ""), query
            )
            return (-round(score, 4), pos)
        raw_items = [item for _rank, item in sorted(enumerate(raw_items), key=_scored_feed_item)]
    required_hits = _required_topic_hits(len(_topic_tokens(query))) if query else 0
    for item in raw_items:
        title = _one_line(item.get("title"), 180)
        item_url = _canonical(item.get("url"), feed_url)
        content = _one_line(item.get("content"), 300)
        if _is_boilerplate(item_url or "", title) or _is_boilerplate(feed_url, title):
            continue
        if query and len(_topic_hits(query, [title, content, item_url or ""])) < required_hits:
            continue
        for media in item.get("media") or []:
            if not isinstance(media, dict):
                continue
            media_url = _canonical(media.get("url"), feed_url)
            if not media_url or _is_login_like_url(media_url):
                continue
            if query and len(_topic_hits(query, [title, content, media_url])) < required_hits:
                continue
            cls = _guess_media_candidate(media_url, title)
            if not cls:
                mtype = str(media.get("type") or "")
                mkind = _media_kind_for_content_type(mtype) or "video"
                cls = {"kind": "direct", "media_kind": mkind, "extension": _extension(media_url) or None, "downloadable": True, "base_score": 2.8}
            if cls.get("kind") == "document":
                continue
            candidates.append(
                _candidate(
                    media_url, cls,
                    title=title or feed_title,
                    discovered_via="feed_media",
                    evidence=f"feed enclosure in {feed_url}",
                    page_url=feed_url,
                    page_title=feed_title,
                    query=query,
                    page_texts=[title, content],
                )
            )
        if item_url and depth < max_depth:
            if _is_login_like_url(item_url) or (_is_social_host(item_url) and _social_media_url(item_url) is not True):
                continue
            relevance, hits, hint_words = _link_relevance(item_url, title + " " + content, query)
            if not query or len(hits) >= required_hits:
                same_site_bonus = research.site_key(_host(item_url)) == research.site_key(_host(feed_url))
                if follow_cross_site or same_site_bonus:
                    priority = 0.6 + relevance
                    if enqueue(item_url, depth + 1, feed_url, "feed_item", priority, {"seed": {"title": title, "snippet": content, "source": "feed"}}):
                        queued += 1
    return candidates, queued


def _sitemap_links_or_candidates(
    sitemap: dict,
    *,
    sitemap_url: str,
    query: str,
    depth: int,
    max_depth: int,
    follow_cross_site: bool,
    enqueue: Callable[[str, int, Optional[str], str, float, Optional[dict]], bool],
    add_candidate: Callable[[dict], None],
) -> Tuple[int, int]:
    if sitemap.get("type") == "sitemapindex":
        count = 0
        for entry in (sitemap.get("sitemaps") or [])[:MAX_CHILD_SITEMAPS]:
            loc = _canonical(entry.get("loc") if isinstance(entry, dict) else entry, sitemap_url)
            if not loc:
                continue
            same_site = research.site_key(_host(loc)) == research.site_key(_host(sitemap_url))
            if not follow_cross_site and not same_site:
                continue
            if enqueue(loc, depth, sitemap_url, "sitemap", 0.7, {"kind": "sitemap", "title": _fallback_title(loc)}):
                count += 1
        return 0, count
    ranked: List[Tuple[float, str, str, List[str]]] = []
    for entry in sitemap.get("urls") or []:
        if not isinstance(entry, dict):
            continue
        loc = _canonical(entry.get("loc"), sitemap_url)
        if not loc or _is_login_like_url(loc):
            continue
        title = _one_line(entry.get("title"), 180)
        if _is_boilerplate(loc, title):
            continue
        media_cls = _guess_media_candidate(loc, title)
        if media_cls and media_cls.get("kind") != "document":
            add_candidate(
                _candidate(
                    loc, media_cls,
                    title=title or _fallback_title(loc),
                    discovered_via="sitemap_media",
                    evidence=f"sitemap URL in {sitemap_url}",
                    page_url=sitemap_url,
                    page_title=_fallback_title(sitemap_url),
                    query=query,
                    page_texts=[title],
                )
            )
            continue
        sitemap_required = _required_topic_hits(len(_topic_tokens(query))) if query else 0
        for video in entry.get("videos") or []:
            if not isinstance(video, dict):
                continue
            video_title = _one_line(video.get("title") or title, 180)
            content_loc = _canonical(video.get("content_loc"), sitemap_url)
            player_loc = _canonical(video.get("player_loc"), sitemap_url)
            if query:
                video_hits = _topic_hits(
                    query,
                    [video_title, loc, content_loc or "", player_loc or "", video.get("description") or ""],
                )
                if len(video_hits) < sitemap_required:
                    continue
            page_loc = loc if _is_http_url(loc) else sitemap_url
            if content_loc:
                video_cls = _guess_media_candidate(content_loc, video_title)
                if video_cls and video_cls.get("downloadable") and video_cls.get("kind") != "document":
                    add_candidate(
                        _candidate(
                            content_loc, video_cls,
                            title=video_title or _fallback_title(content_loc),
                            discovered_via="sitemap_video",
                            evidence=f"video sitemap content_loc in {sitemap_url}",
                            page_url=page_loc,
                            page_title=video_title or _fallback_title(page_loc),
                            query=query,
                            page_texts=[video_title, video.get("description") or ""],
                        )
                    )
            if player_loc and player_loc != content_loc:
                player_cls = _guess_player_candidate(player_loc, video_title) or _guess_media_candidate(player_loc, video_title)
                if not player_cls:
                    player_cls = {
                        "kind": "iframe", "media_kind": "video", "extension": _extension(player_loc) or None,
                        "downloadable": True, "base_score": 2.2,
                        "note": "video sitemap player_loc",
                    }
                if player_cls.get("downloadable") and player_cls.get("kind") != "document":
                    add_candidate(
                        _candidate(
                            player_loc, player_cls,
                            title=video_title or _fallback_title(player_loc),
                            discovered_via="sitemap_video",
                            evidence=f"video sitemap player_loc in {sitemap_url}",
                            page_url=page_loc,
                            page_title=video_title or _fallback_title(page_loc),
                            query=query,
                            page_texts=[video_title, video.get("description") or ""],
                        )
                    )
        relevance, hits, hint_words = _link_relevance(loc, title, query)
        if query:
            if len(hits) < _required_topic_hits(len(_topic_tokens(query))):
                continue
        elif not hint_words:
            continue
        ranked.append((0.5 + relevance, loc, title, hits))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    queued = 0
    for priority, loc, title, _hits in ranked[:MAX_SITEMAP_URLS_QUEUED]:
        if depth >= max_depth:
            break
        same_site = research.site_key(_host(loc)) == research.site_key(_host(sitemap_url))
        if not follow_cross_site and not same_site:
            continue
        if enqueue(loc, depth + 1, sitemap_url, "sitemap_item", priority, {"seed": {"title": title or None, "source": "sitemap"}}):
            queued += 1
    return 0, queued


def _probe_media_candidate(
    fetcher: "WebFetcher",
    url: str,
    *,
    extension: Optional[str],
    expected_kind: Optional[str],
) -> dict:
    """Bounded content-type validation for one direct/stream candidate."""
    try:
        probe = fetcher.probe(url)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "invalid", "ok": False, "method": "probe", "http_status": None,
            "content_type": None, "reason": f"validation error: {_one_line(str(exc), 200)}",
        }
    method = str(probe.get("method") or "probe")
    status = probe.get("status")
    if not probe.get("ok"):
        detail = _one_line(probe.get("error"), 220) or "request failed"
        return {
            "status": "invalid", "ok": False, "method": method, "http_status": status,
            "content_type": None,
            "reason": f"validation failed ({method}" + (f" HTTP {status}" if status else "") + f"): {detail}",
        }
    ctype_raw = str(probe.get("content_type") or "").strip()
    ctype = ctype_raw.lower().split(";")[0].strip()
    final_url = str(probe.get("final_url") or url)
    resolved_ext = (extension or _extension(final_url) or "").lower()
    http_status = int(status) if isinstance(status, (int, float)) and not isinstance(status, bool) else None
    result: dict = {
        "status": "valid", "ok": True, "method": method, "http_status": http_status,
        "content_type": ctype_raw or None, "final_url": final_url,
    }
    if http_status is not None and not (200 <= http_status < 300):
        return {**result, "status": "invalid", "ok": False, "reason": f"validation got HTTP {http_status}"}
    media_kind = _media_kind_for_content_type(ctype)
    generic_types = {
        "", "application/octet-stream", "binary/octet-stream", "application/binary",
        "application/x-download", "application/download", "application/force-download",
    }
    if media_kind:
        if expected_kind and media_kind != expected_kind:
            return {
                **result, "status": "invalid", "ok": False,
                "reason": f"validation content-type {ctype or 'missing'} does not match expected {expected_kind}",
            }
        return result
    if resolved_ext in STREAM_EXTS and ctype in ("text/plain", "application/octet-stream", "binary/octet-stream", ""):
        return result
    if ctype in generic_types and resolved_ext and (_media_kind_for_ext(resolved_ext) or resolved_ext in STREAM_EXTS):
        return result
    return {
        **result, "status": "invalid", "ok": False,
        "reason": f"validation content-type {ctype or 'missing'} is not media",
    }


def _player_validation_result(
    status_label: str,
    *,
    ok: bool,
    method: str,
    http_status: Optional[int],
    content_type: Optional[str],
    final_url: Optional[str],
    reason: str,
    challenge: bool = False,
) -> dict:
    return {
        "ok": bool(ok),
        "status": status_label,
        "method": method,
        "http_status": http_status,
        "content_type": content_type,
        "final_url": final_url,
        "reason": reason,
        "challenge": bool(challenge),
    }


def _probe_player_candidate(fetcher: "WebFetcher", url: str) -> tuple[dict, Optional[str], Optional[str]]:
    """Bounded GET probe for iframe/player candidates.

    Returns ``(validation, availability, html_text)`` where availability is
    ``available``/``blocked``/``login_gated``/``not_found``/``error``.
    Challenge/login/403 pages are recorded and kept as leads, never bypassed.
    """
    probe_timeout = min(fetcher.timeout, VALIDATION_MAX_TIMEOUT)
    try:
        response = fetcher._call(
            url,
            accept=HTML_ACCEPT,
            timeout=probe_timeout,
            max_bytes=PLAYER_VALIDATION_MAX_BYTES,
            method="GET",
            range_bytes=False,
        )
    except research.FetchError as exc:
        status = getattr(exc, "status", None)
        if not isinstance(status, int):
            match = re.search(r"\b(202|401|403|404|407|410|429|451)\b", str(exc))
            status = int(match.group(1)) if match else None
        detail = research._one_line(str(exc), 240)
        if status == 401 or "login" in detail.lower():
            return _player_validation_result(
                "login_gated", ok=False, method="GET", http_status=status, content_type=None,
                final_url=None, reason=f"login-gated ({detail}); kept as lead, not bypassed",
            ), "login_gated", None
        if status in (403, 407, 429, 451) or status == 202:
            return _player_validation_result(
                "blocked", ok=False, method="GET", http_status=status, content_type=None,
                final_url=None, reason=f"blocked/challenged ({detail}); kept as lead, not bypassed",
                challenge=True,
            ), "blocked", None
        if status in (404, 410):
            return _player_validation_result(
                "not_found", ok=False, method="GET", http_status=status, content_type=None,
                final_url=None, reason=f"endpoint returned HTTP {status} ({detail}); kept as lead",
            ), "not_found", None
        return _player_validation_result(
            "error", ok=False, method="GET", http_status=status, content_type=None,
            final_url=None, reason=f"probe failed ({detail}); kept as lead",
        ), "error", None
    status = int(response.get("status") or 200) if isinstance(response.get("status"), (int, float)) else 200
    final_url = str(response.get("final_url") or url)
    ctype = str(response.get("content_type") or "").strip()
    text = str(response.get("text") or "")
    challenge = status == 202 or bool(research._looks_like_challenge(final_url, text))
    login_redirect = bool(research._looks_like_login_url(final_url))
    if status == 401:
        return _player_validation_result(
            "login_gated", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url, reason="HTTP 401 login-gated; kept as lead, not bypassed",
        ), "login_gated", None
    if challenge:
        return _player_validation_result(
            "blocked", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url,
            reason=f"HTTP {status} challenge/anti-bot page; kept as lead, not bypassed",
            challenge=True,
        ), "blocked", None
    if status in (403, 407, 429, 451):
        return _player_validation_result(
            "blocked", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url, reason=f"HTTP {status} access blocked/rate-limited; kept as lead, not bypassed",
            challenge=True,
        ), "blocked", None
    if login_redirect:
        return _player_validation_result(
            "login_gated", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url, reason=f"redirected to login page ({final_url}); kept as lead, not bypassed",
        ), "login_gated", None
    if status in (404, 410):
        return _player_validation_result(
            "not_found", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url, reason=f"HTTP {status} endpoint not found; kept as lead",
        ), "not_found", None
    if not (200 <= status < 300):
        return _player_validation_result(
            "error", ok=False, method="GET", http_status=status, content_type=ctype or None,
            final_url=final_url, reason=f"invalid HTTP status {status}; kept as lead",
        ), "error", None
    is_html = bool(research._is_html_type(ctype) or (not ctype and text.lstrip().startswith("<")))
    return _player_validation_result(
        "available", ok=True, method="GET", http_status=status, content_type=ctype or None,
        final_url=final_url,
        reason="player/iframe endpoint reachable" + (" (HTML)" if is_html else ""),
    ), "available", text if is_html else None


def _validate_player_candidates(
    fetcher: "WebFetcher",
    items: Sequence[dict],
    *,
    query: str,
    stats: dict,
) -> List[dict]:
    """Validate iframe/player candidates, keep blocked ones as leads, extract nested media.

    Returns nested candidates extracted from reachable self-hosted /embed/ HTML
    pages (bounded, one level; added to the crawl by the caller).
    """
    nested_candidates: List[dict] = []
    validation_limit = MAX_PLAYER_VALIDATIONS
    for item in items:
        kind = str(item.get("kind") or "").lower()
        if kind not in PLAYER_KINDS:
            continue
        url = str(item.get("url") or "")
        if not _is_http_url(url):
            continue
        if int(stats.get("validated_player_candidates") or 0) >= validation_limit:
            item["availability"] = "unvalidated"
            item["validation"] = _player_validation_result(
                "not_checked", ok=False, method="probe", http_status=None, content_type=None,
                final_url=None, reason=f"player validation limit {validation_limit} reached",
            )
            stats["player_validation_not_checked"] = int(stats.get("player_validation_not_checked") or 0) + 1
            continue
        original_downloadable = bool(item.get("downloadable", True))
        stats["validated_player_candidates"] = int(stats.get("validated_player_candidates") or 0) + 1
        validation, availability, html_text = _probe_player_candidate(fetcher, url)
        item["validation"] = validation
        item["availability"] = availability
        if validation.get("ok"):
            if not original_downloadable:
                item["downloadable"] = False
            if availability == "available":
                stats["validated_player_candidates"] = int(stats.get("validated_player_candidates") or 0)
            path = urllib.parse.urlsplit(url).path.lower()
            parent_host = _host(str(item.get("page_url") or item.get("found_on") or ""))
            self_hosted_embed = (
                "/embed" in path and (not parent_host or parent_host == _host(url))
            )
            if self_hosted_embed and html_text:
                stats["embed_pages_inspected"] = int(stats.get("embed_pages_inspected") or 0) + 1
                try:
                    extracted = embed.extract_embedded(html_text, validation.get("final_url") or url)
                except Exception:  # noqa: BLE001
                    extracted = {}
                parent_provider = {
                    "query": item.get("provider_query"),
                    "rank": item.get("provider_rank"),
                    "engine": item.get("provider_engine"),
                } if item.get("provider_query") else None
                nested = _sorted_media_from_embedded(
                    {"candidates": extracted.get("candidates") or []},
                    page_url=validation.get("final_url") or url,
                    page_title=str(extracted.get("title") or item.get("title") or ""),
                    page_texts=[item.get("title"), item.get("page_title")],
                    query=query,
                    provider_info=parent_provider,
                    rendered=False,
                )
                added_nested = 0
                for candidate in nested:
                    if not isinstance(candidate, dict) or not candidate.get("downloadable"):
                        continue
                    if _canonical(candidate.get("url")) == _canonical(url):
                        continue
                    candidate["discovered_via"] = "embed_page"
                    candidate["resolved_from_embed_page"] = url
                    candidate["evidence"] = _one_line(
                        "nested media on self-hosted embed page " + url + ": " + str(candidate.get("evidence") or ""),
                        240,
                    )
                    nested_candidates.append(candidate)
                    added_nested += 1
                stats["embed_page_candidates"] = int(stats.get("embed_page_candidates") or 0) + added_nested
        else:
            stats["player_validation_blocked"] = int(stats.get("player_validation_blocked") or 0) + 1
            item["downloadable"] = False
            extra_note = f"availability {availability}: {validation.get('reason')}"
            existing_note = str(item.get("note") or "").strip()
            item["note"] = _one_line(
                (existing_note + "; " if existing_note else "") + extra_note, 320
            )
    return nested_candidates


def _validate_direct_candidates(
    fetcher: "WebFetcher",
    ordered: Sequence[dict],
    skipped: List[dict],
) -> Tuple[List[dict], dict]:
    """Validate direct/stream candidates with bounded probes; drop invalid ones."""
    stats = {"validated": 0, "invalid": 0, "not_checked": 0, "skipped": 0}
    valid: List[dict] = []
    for item in ordered:
        if item.get("kind") not in ("direct", "stream"):
            valid.append(item)
            continue
        if stats["validated"] >= MAX_DIRECT_VALIDATIONS:
            item["validation"] = {
                "status": "not_checked",
                "reason": f"validation limit {MAX_DIRECT_VALIDATIONS} reached",
            }
            stats["not_checked"] += 1
            valid.append(item)
            continue
        stats["validated"] += 1
        result = _probe_media_candidate(
            fetcher,
            str(item.get("url") or ""),
            extension=item.get("extension"),
            expected_kind=item.get("media_kind"),
        )
        if not result.get("ok") and item.get("variants"):
            dead_variants: List[dict] = []
            for variant in list(item.get("variants") or []):
                if not isinstance(variant, dict) or not variant.get("url"):
                    continue
                if stats["validated"] >= MAX_DIRECT_VALIDATIONS:
                    break
                stats["validated"] += 1
                variant_result = _probe_media_candidate(
                    fetcher,
                    str(variant["url"]),
                    extension=variant.get("extension"),
                    expected_kind=variant.get("media_kind"),
                )
                if variant_result.get("ok"):
                    old_url = item.get("url")
                    dead_variants.append({"url": old_url, "validation": result})
                    item["url"] = variant["url"]
                    item["extension"] = variant.get("extension") or _extension(str(variant["url"])) or item.get("extension")
                    item["media_kind"] = variant.get("media_kind") or item.get("media_kind")
                    item["downloadable"] = True
                    item["note"] = "Archive.org direct file (validated variant)"
                    remaining = [
                        v for v in item.get("variants") or []
                        if not (isinstance(v, dict) and v.get("url") == variant["url"])
                    ]
                    if remaining:
                        item["variants"] = remaining
                    else:
                        item.pop("variants", None)
                    result = variant_result
                    break
            for dead in dead_variants:
                stats["skipped"] += 1
                skipped.append(
                    {
                        "url": dead["url"], "source": "validation",
                        "reason": dead["validation"].get("reason") or "validation failed",
                        "validation": dead["validation"], "kind": "direct", "media_kind": item.get("media_kind"),
                    }
                )
        item["validation"] = result
        if result.get("ok"):
            valid.append(item)
            continue
        stats["invalid"] += 1
        skipped.append(
            {
                "url": item.get("url"), "source": "validation",
                "reason": result.get("reason") or "validation failed",
                "validation": result, "kind": item.get("kind"), "media_kind": item.get("media_kind"),
            }
        )
    return valid, stats


def discover_web(
    query: str = "",
    *,
    seed_urls: Optional[Sequence[Any]] = None,
    seed_entries: Optional[Sequence[dict]] = None,
    provider: Optional[dict] = None,
    env: Optional[dict] = None,
    use_provider: bool = True,
    search_limit: int = DEFAULT_SEARCH_LIMIT,
    queries: int = DEFAULT_QUERIES,
    max_pages: int = DEFAULT_MAX_PAGES,
    depth: int = DEFAULT_DEPTH,
    same_site_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    delay: float = DEFAULT_DELAY,
    render: bool = False,
    render_backend: Optional[str] = None,
    fetcher: Optional[WebFetcher] = None,
    transport: Optional[Callable[..., dict]] = None,
    renderer: Optional[Callable[..., dict]] = None,
    kind: str = "all",
    sites: Optional[Sequence[str]] = None,
    filetypes: Optional[Sequence[str]] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    lang: Optional[str] = None,
    aggressive: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Search and crawl the open web for playable/downloadable media candidates.

    ``seed_urls``/``seed_entries`` may be supplied manually (for example from
    the host agent's own web search) or left empty to use the configured
    search provider. Pages are bounded by ``max_pages`` and ``depth``; every
    page/feed fetch is checked against robots.txt. Media URLs are reported,
    not downloaded; pass them to ``sa.py download``/``preview``.
    """
    query = _one_line(query, 240)
    search_limit = _clamp_int(search_limit, DEFAULT_SEARCH_LIMIT, 1, MAX_SEARCH_LIMIT)
    queries = _clamp_int(queries, DEFAULT_QUERIES, 1, MAX_QUERIES)
    max_pages = _clamp_int(max_pages, DEFAULT_MAX_PAGES, 1, MAX_PAGES_LIMIT)
    depth = _clamp_int(depth, DEFAULT_DEPTH, 0, MAX_DEPTH)
    timeout = _clamp_float(timeout, DEFAULT_TIMEOUT, 1.0, 120.0)
    delay = _clamp_float(delay, DEFAULT_DELAY, 0.0, 10.0)
    requested_kind = str(kind or "all").strip().lower()
    if requested_kind not in DISCOVER_KINDS:
        requested_kind = "all"
    follow_cross_site = not same_site_only
    client = fetcher or WebFetcher(timeout=timeout, transport=transport)
    robots = RobotsPolicy(client)
    renderer_fn = renderer or browser_fetch.render_page

    errors: List[dict] = []
    skipped: List[dict] = []
    pages: List[dict] = []
    candidates: List[dict] = []
    candidate_index: Dict[str, dict] = {}
    archive_index: Dict[str, dict] = {}
    provider_summary: dict = {
        "name": None, "configured": False, "enabled": False, "queries": [],
        "results_count": 0, "errors": [], "note": None,
    }
    provider_seed_entries: List[dict] = []
    provider_results: List[dict] = []

    if use_provider and query:
        search = search_open_web(
            query,
            provider=provider,
            env=env,
            limit=search_limit,
            queries=queries,
            timeout=min(timeout, 30.0),
            sites=sites,
            filetypes=filetypes,
            after=after,
            before=before,
            lang=lang,
            aggressive=bool(aggressive),
        )
        provider_summary = search["provider"]
        provider_results = search["results"]
        errors.extend(search.get("errors") or [])
        for result in provider_results:
            provider_seed_entries.append(
                {
                    "url": result["url"],
                    "title": result.get("title"),
                    "snippet": result.get("snippet"),
                    "source": "provider",
                    "provider": provider_summary.get("name"),
                    "provider_queries": [result.get("query")] if result.get("query") else [],
                    "provider_rank": result.get("rank"),
                    "engine": result.get("engine"),
                }
            )
    elif not use_provider:
        provider_summary["note"] = "Provider search disabled (--no-provider); using supplied URLs only."
    elif not query:
        provider_summary["note"] = "No query supplied; using supplied URLs only."

    all_seed_entries: List[dict] = []
    seed_by_key: Dict[str, dict] = {}
    for raw in list(seed_entries or []) + list(seed_urls or []) + provider_seed_entries:
        entry = _normalize_seed(raw, "url")
        if not entry:
            errors.append({"source": "seed", "url": str(raw)[:300], "message": "invalid or unsupported seed URL"})
            continue
        key = _canonical_key(entry["url"])
        if key in seed_by_key:
            _merge_seed(seed_by_key[key], entry)
            continue
        if len(seed_by_key) >= MAX_SEED_URLS:
            skipped.append({"url": entry["url"], "source": "seed", "reason": f"more than {MAX_SEED_URLS} seed URLs"})
            continue
        seed_by_key[key] = entry
        all_seed_entries.append(entry)

    stats = {
        "provider_results": len(provider_results),
        "seed_urls": len(all_seed_entries),
        "pages_fetched": 0,
        "pages_skipped": 0,
        "pages_queued_left": 0,
        "fetch_errors": 0,
        "render_errors": 0,
        "embedded_candidates_seen": 0,
        "links_considered": 0,
        "links_queued": 0,
        "feed_items_seen": 0,
        "sitemap_urls_seen": 0,
        "media_candidates": 0,
        "html_pages_fetched": 0,
        "feed_endpoints_fetched": 0,
        "sitemap_endpoints_fetched": 0,
        "validated_direct_candidates": 0,
        "validation_invalid": 0,
        "validation_not_checked": 0,
        "validated_player_candidates": 0,
        "player_validation_blocked": 0,
        "player_validation_not_checked": 0,
        "embed_pages_inspected": 0,
        "embed_page_candidates": 0,
        "pages_irrelevant": 0,
        "filtered_by_kind": 0,
        "oembed_endpoints_fetched": 0,
        "requests": 0,
        "bytes_read": 0,
    }
    heap: List[Tuple[int, float, int, dict]] = []
    seq = 0
    observed_keys: set[str] = set()
    queued_keys: set[str] = set()
    last_request: Dict[str, float] = {}

    def push(
        url: str,
        item_depth: int,
        found_on: Optional[str],
        via: str,
        priority: float,
        meta: Optional[dict] = None,
    ) -> bool:
        nonlocal seq
        if item_depth > depth or item_depth > MAX_DEPTH:
            return False
        canon = _canonical(url)
        if not canon or _is_login_like_url(canon):
            return False
        key = _canonical_key(canon)
        if key in observed_keys or key in queued_keys:
            return False
        queued_keys.add(key)
        queued_meta = dict(meta or {})
        queued_meta.update({"url": canon, "depth": item_depth, "found_on": found_on, "via": via})
        seq += 1
        heapq.heappush(heap, (item_depth, -float(priority), seq, queued_meta))
        return True

    def add_candidate(item: dict) -> None:
        if not isinstance(item, dict):
            return
        canon = _canonical(item.get("url"))
        if not canon:
            return
        if _is_ui_asset_path(canon) or _is_boilerplate(canon, str(item.get("title") or "")):
            return
        item = dict(item)
        item["url"] = canon
        if not item.get("downloadable"):
            return
        key = _canonical_key(canon)
        existing = candidate_index.get(key)
        if existing is not None:
            _merge_candidate(existing, item)
            return
        identity = _archive_identity(canon)
        if identity:
            existing_archive = archive_index.get(identity["identity"])
            if existing_archive is not None:
                _merge_archive_variant(existing_archive, item, identity)
                # Exact-URL lookups should reach the surviving merged record too.
                candidate_index[key] = existing_archive
                return
            item["archive_identifier"] = identity.get("identifier")
            item["archive_file"] = identity.get("base_file")
            archive_index[identity["identity"]] = item
        candidate_index[key] = item
        candidates.append(item)

    # Seeds: classify media/player URLs immediately; queue HTML/feed/sitemap URLs.
    for seed in all_seed_entries:
        url = seed["url"]
        provider_info = {
            "query": (seed.get("provider_queries") or [None])[-1],
            "rank": seed.get("provider_rank"),
            "engine": seed.get("engine"),
        } if seed.get("source") == "provider" else None
        if _is_login_like_url(url):
            skipped.append({"url": url, "source": "seed", "reason": "login/challenge URL skipped"})
            continue
        classified = _classify_url(url, seed.get("title") or "")
        if classified:
            if not classified.get("downloadable"):
                skipped.append(
                    {
                        "url": url, "source": "seed",
                        "reason": classified.get("note") or "not a single downloadable media URL",
                    }
                )
                continue
            item = _candidate(
                url, classified,
                title=seed.get("title") or _fallback_title(url),
                discovered_via="provider_result" if seed.get("source") == "provider" else "seed",
                evidence=("search result" if seed.get("source") == "provider" else "supplied URL"),
                page_url=None,
                page_title=None,
                query=query,
                page_texts=[seed.get("snippet")],
                provider_info=provider_info,
                extra_score=0.2 if seed.get("source") == "provider" else 0.0,
            )
            if seed.get("snippet"):
                item["snippet"] = seed.get("snippet")
            add_candidate(item)
            observed_keys.add(_canonical_key(url))
            continue
        kind = _feed_or_sitemap_url(url)
        if kind:
            push(url, 0, None, "seed", 5.0, {"kind": kind, "seed": seed})
            continue
        push(url, 0, None, "seed", 5.0, {"kind": "page", "seed": seed})

    deferred_budget: List[Tuple[int, float, int, dict]] = []
    while heap:
        item_depth, _neg_priority, _order, queued = heapq.heappop(heap)
        url = queued["url"]
        key = _canonical_key(url)
        queued_keys.discard(key)
        if key in observed_keys:
            continue
        if _is_login_like_url(url):
            skipped.append({"url": url, "source": queued.get("via") or "discover", "reason": "login/challenge URL skipped"})
            continue
        kind = queued.get("kind") or _feed_or_sitemap_url(url) or "page"
        if kind == "feed" and _extension(url) in (".xml", ".rss", ".atom"):
            kind = "xml"
        if kind in ("feed", "xml"):
            if stats["feed_endpoints_fetched"] >= MAX_FEED_ENDPOINTS:
                skipped.append({
                    "url": url, "source": "budget",
                    "reason": f"feed/sitemap endpoint budget ({MAX_FEED_ENDPOINTS} feeds) reached; not fetched",
                })
                continue
        elif kind == "sitemap":
            if stats["sitemap_endpoints_fetched"] >= MAX_SITEMAP_ENDPOINTS:
                skipped.append({
                    "url": url, "source": "budget",
                    "reason": f"sitemap endpoint budget ({MAX_SITEMAP_ENDPOINTS} sitemaps) reached; not fetched",
                })
                continue
        elif stats["html_pages_fetched"] >= max_pages:
            deferred_budget.append((item_depth, _neg_priority, _order, queued))
            continue
        allowed, reason = robots.allows(url)
        if not allowed:
            stats["pages_skipped"] += 1
            skipped.append({"url": url, "source": queued.get("via") or "discover", "reason": reason})
            continue
        observed_keys.add(key)
        _host_delay(last_request, _host(url), delay, sleep)
        feed_bytes = MAX_FEED_BYTES if kind in ("feed", "sitemap", "xml") else MAX_PAGE_BYTES
        try:
            response = client.fetch(url, accept=HTML_ACCEPT, max_bytes=feed_bytes)
        except research.FetchError as exc:
            stats["fetch_errors"] += 1
            message = research._one_line(str(exc), 300)
            errors.append({"source": "fetch", "url": url, "message": message})
            if getattr(exc, "status", None) in (401, 403, 407, 429, 451):
                skipped.append({"url": url, "source": queued.get("via") or "discover", "reason": message})
            continue
        stats["pages_fetched"] += 1
        if kind in ("feed", "xml"):
            stats["feed_endpoints_fetched"] += 1
        elif kind == "sitemap":
            stats["sitemap_endpoints_fetched"] += 1
        else:
            stats["html_pages_fetched"] += 1
        stats["requests"] = client.requests
        stats["bytes_read"] = client.bytes
        final_url = _canonical(response.get("final_url") or url) or url
        if _canonical_key(final_url) != key:
            final_allowed, final_reason = robots.allows(final_url)
            if not final_allowed:
                stats["pages_skipped"] += 1
                skipped.append({"url": final_url, "source": queued.get("via") or "discover", "reason": final_reason})
                continue
            observed_keys.add(_canonical_key(final_url))
        ctype = str(response.get("content_type") or "").lower()
        ctype_family = _content_type_family(ctype)
        text = str(response.get("text") or "")
        seed_meta = queued.get("seed") if isinstance(queued.get("seed"), dict) else {}
        provider_info = {
            "query": (seed_meta.get("provider_queries") or [None])[-1] if seed_meta else None,
            "rank": seed_meta.get("provider_rank") if seed_meta else None,
            "engine": seed_meta.get("engine") if seed_meta else None,
        } if seed_meta.get("source") == "provider" else None
        page_texts = [seed_meta.get("title"), seed_meta.get("snippet"), queued.get("via")]
        base_page = {
            "url": url,
            "final_url": final_url,
            "status": int(response.get("status") or 200),
            "content_type": ctype,
            "depth": item_depth,
            "found_on": queued.get("found_on"),
            "via": queued.get("via"),
            "provider": {
                "query": provider_info.get("query"),
                "rank": provider_info.get("rank"),
                "engine": provider_info.get("engine"),
            } if provider_info and provider_info.get("query") else None,
        }

        # A response with a media Content-Type on an unclassified URL is a direct media endpoint.
        if ctype_family == "media" or (ctype_family in ("other", "unknown") and _extension(url) not in (".html", ".htm", ".php", ".asp", ".aspx")):
            media_kind = _media_kind_for_content_type(ctype)
            if media_kind:
                ext = _extension_for_content_type(ctype) or _extension(final_url) or None
                cls = {
                    "kind": "stream" if ext in STREAM_EXTS else "direct",
                    "media_kind": media_kind,
                    "extension": ext,
                    "downloadable": True,
                    "base_score": 2.8,
                }
                add_candidate(
                    _candidate(
                        final_url, cls,
                        title=seed_meta.get("title") or _fallback_title(final_url),
                        discovered_via="seed" if queued.get("via") == "seed" else "content_type",
                        evidence=f"URL returned {ctype or 'media content-type'}",
                        page_url=None,
                        page_title=None,
                        query=query,
                        page_texts=page_texts,
                        provider_info=provider_info,
                    )
                )
                page_record = dict(base_page)
                page_record.update({"kind": "media", "title": seed_meta.get("title") or _fallback_title(final_url), "media_type": media_kind})
                pages.append(page_record)
                continue

        if (kind in ("feed", "sitemap", "xml") or ctype_family in ("feed", "xml")) and ctype_family != "html":
            parsed_feed = None
            parsed_sitemap = None
            try:
                parsed_feed = research.parse_feed(text)
            except Exception:  # noqa: BLE001
                parsed_feed = None
            if parsed_feed is None:
                try:
                    parsed_sitemap = research.parse_sitemap(text)
                except Exception:  # noqa: BLE001
                    parsed_sitemap = None
            if parsed_feed is not None:
                items_seen = len(parsed_feed.get("items") or [])
                stats["feed_items_seen"] += items_seen
                feed_title = _one_line(parsed_feed.get("title"), 180) or seed_meta.get("title") or _fallback_title(final_url)
                # Queue feed item pages first so _feed_candidates_and_links can enqueue.
                feed_candidates, queued_count = _feed_candidates_and_links(
                    parsed_feed,
                    feed_url=final_url,
                    query=query,
                    depth=item_depth,
                    max_depth=depth,
                    follow_cross_site=follow_cross_site,
                    enqueue=push,
                )
                stats["links_queued"] += queued_count
                for candidate in feed_candidates:
                    add_candidate(candidate)
                page_record = dict(base_page)
                page_record.update(
                    {
                        "kind": "feed",
                        "title": feed_title,
                        "published_items": items_seen,
                        "links_queued": queued_count,
                        "candidates_on_page": len(feed_candidates),
                        "truncated": bool(response.get("truncated")),
                        "seed_title": seed_meta.get("title"),
                        "seed_snippet": seed_meta.get("snippet"),
                    }
                )
                pages.append(page_record)
                continue
            if parsed_sitemap is not None:
                stats["sitemap_urls_seen"] += len(parsed_sitemap.get("urls") or []) + len(parsed_sitemap.get("sitemaps") or [])
                _media, queued_count = _sitemap_links_or_candidates(
                    parsed_sitemap,
                    sitemap_url=final_url,
                    query=query,
                    depth=item_depth,
                    max_depth=depth,
                    follow_cross_site=follow_cross_site,
                    enqueue=push,
                    add_candidate=add_candidate,
                )
                stats["links_queued"] += queued_count
                page_record = dict(base_page)
                page_record.update(
                    {
                        "kind": "sitemap",
                        "title": _fallback_title(final_url),
                        "sitemap_type": parsed_sitemap.get("type"),
                        "urls_seen": len(parsed_sitemap.get("urls") or []) + len(parsed_sitemap.get("sitemaps") or []),
                        "links_queued": queued_count,
                        "truncated": bool(response.get("truncated")),
                    }
                )
                pages.append(page_record)
                continue
            errors.append({"source": "parse", "url": final_url, "message": "XML response was neither a supported feed nor a sitemap"})
            skipped.append({"url": url, "source": queued.get("via") or "discover", "reason": "unrecognized XML feed/sitemap"})
            continue

        if ctype_family != "html":
            stats["pages_skipped"] += 1
            skipped.append(
                {
                    "url": url,
                    "source": "content_type",
                    "reason": f"non-HTML response ({ctype or 'unknown content-type'}) not parsed",
                }
            )
            continue

        extracted = embed.extract_embedded(text, final_url)
        parsed_html = research.parse_html(text, final_url, max_links=MAX_LINKS_PER_PAGE)
        meta = _extract_meta(text)
        title = _one_line(
            extracted.get("title") or parsed_html.get("title") or meta.get("title") or seed_meta.get("title"),
            200,
        ) or _fallback_title(final_url)
        description = meta.get("description") or _one_line(seed_meta.get("snippet"), 400) or None
        visible_text = _visible_text(text)
        topic_tokens = _topic_tokens(query)
        topic_hits = _topic_hits(query, [title, description or "", visible_text])
        topic_required = _required_topic_hits(len(topic_tokens))
        topic_relevant = not query or len(topic_hits) >= topic_required
        if not topic_relevant:
            stats["pages_irrelevant"] += 1
            skipped.append(
                {
                    "url": final_url,
                    "source": "relevance",
                    "reason": (
                        f"page title/description/body matched {len(topic_hits)}/{len(topic_tokens)} subject term(s) "
                        f"(need {topic_required}); not crawled further"
                    ),
                }
            )
            page_record = dict(base_page)
            page_record.update(
                {
                    "kind": "page",
                    "title": title,
                    "description": description,
                    "site_name": meta.get("site_name"),
                    "image": _canonical(meta.get("image"), final_url),
                    "rendered": False,
                    "needs_render": bool(extracted.get("needs_render")),
                    "render_reasons": list(extracted.get("render_reasons") or [])[:4],
                    "embedded_candidates": 0,
                    "links_found": len(parsed_html.get("links") or []),
                    "links_queued": 0,
                    "candidate_urls": [],
                    "candidate_signals": [],
                    "topic_relevant": False,
                    "topic_hits": topic_hits,
                    "topic_required": topic_required,
                    "feeds": [],
                    "sitemaps": [],
                    "truncated": bool(response.get("truncated")),
                    "seed_title": seed_meta.get("title"),
                    "seed_snippet": seed_meta.get("snippet"),
                }
            )
            pages.append(page_record)
            continue
        embedded_candidates = extracted.get("candidates") or []
        embedded_media_count = sum(1 for candidate in embedded_candidates if isinstance(candidate, dict) and candidate.get("kind") != "render")
        rendered_flag = False
        if render and (extracted.get("needs_render") or embedded_media_count == 0):
            try:
                rendered = renderer_fn(final_url, backend=render_backend, timeout=max(10, min(25, int(timeout))))
            except Exception as exc:  # noqa: BLE001
                stats["render_errors"] += 1
                errors.append({"source": "render", "url": final_url, "message": _one_line(str(exc), 300)})
            else:
                if isinstance(rendered, dict):
                    rendered_flag = True
                    embedded_candidates = list(embedded_candidates) + list(rendered.get("candidates") or [])
                    title = _one_line(rendered.get("title") or title, 200) or title
                    if rendered.get("needs_render"):
                        extracted = dict(extracted)
                        extracted["needs_render"] = True

        page_candidates = _sorted_media_from_embedded(
            {"candidates": embedded_candidates},
            page_url=final_url,
            page_title=title,
            page_texts=page_texts + [description],
            query=query,
            provider_info=provider_info,
            rendered=rendered_flag,
        )
        if requested_kind in ("all", "image") and _path(final_url).strip("/"):
            page_candidates.extend(
                _extract_img_candidates(
                    text, final_url, page_title=title, query=query, limit=8
                )
            )
        oembed_urls = [url for url in (extracted.get("oembed_urls") or []) if isinstance(url, str)]
        if oembed_urls and requested_kind in ("all", "video"):
            page_candidates.extend(
                _oembed_candidates(
                    client,
                    oembed_urls,
                    page_url=final_url,
                    page_title=title,
                    page_texts=page_texts + [description or ""],
                    query=query,
                    provider_info=provider_info,
                    robots=robots,
                    timeout=timeout,
                    stats=stats,
                    skipped=skipped,
                )
            )
        stats["embedded_candidates_seen"] += len(page_candidates)
        before_count = len(pages)
        added_here = 0
        page_candidate_urls: List[str] = []
        for candidate in page_candidates:
            if added_here >= MAX_CANDIDATES_PER_PAGE:
                break
            add_candidate(candidate)
            added_here += 1
        for candidate in page_candidates:
            candidate_url = candidate.get("url")
            if candidate_url and candidate_url not in page_candidate_urls:
                page_candidate_urls.append(candidate_url)
            if len(page_candidate_urls) >= 12:
                break

        links_queued_here = 0
        candidate_signals: List[str] = []
        for link in parsed_html.get("links") or []:
            if not isinstance(link, dict):
                continue
            stats["links_considered"] += 1
            link_url = _canonical(link.get("url"), final_url)
            if not link_url or link_url == final_url or _is_login_like_url(link_url) or _is_share_or_tracker_url(link_url):
                continue
            anchor = _one_line(link.get("text"), 200)
            media_cls = _classify_url(link_url, anchor)
            if media_cls:
                if not media_cls.get("downloadable"):
                    continue
                if media_cls.get("kind") == "document":
                    continue
                if media_cls.get("media_kind") == "image":
                    if requested_kind not in ("all", "image"):
                        continue
                    if _is_icon_or_thumb(link_url, anchor):
                        continue
                    hits = _topic_hits(query, [link_url, anchor])
                    if query and not hits:
                        continue
                candidate_item = _candidate(
                    link_url, media_cls,
                    title=anchor or title,
                    discovered_via="link",
                    evidence=("anchor link: " + anchor) if anchor else "anchor link",
                    page_url=final_url,
                    page_title=title,
                    query=query,
                    page_texts=[description],
                    provider_info=None,
                )
                if added_here < MAX_CANDIDATES_PER_PAGE:
                    add_candidate(candidate_item)
                    added_here += 1
                    if candidate_item.get("matched_terms"):
                        candidate_signals.extend(candidate_item["matched_terms"])
                    if link_url not in page_candidate_urls and len(page_candidate_urls) < 12:
                        page_candidate_urls.append(link_url)
                continue
            if link_url == final_url or link_url == parsed_html.get("base"):
                continue
            if _feed_or_sitemap_url(link_url) or link_url in (parsed_html.get("feeds") or []) or link_url in (parsed_html.get("sitemaps") or []):
                continue  # handled through feed/sitemap queues below
            if item_depth >= depth:
                continue
            same_site_bonus = research.site_key(_host(link_url)) == research.site_key(_host(final_url))
            follow = _should_follow_link(
                link_url, anchor, query=query, same_site_bonus=same_site_bonus, cross_site=follow_cross_site
            )
            if not follow:
                continue
            if push(
                link_url,
                item_depth + 1,
                final_url,
                "link",
                float(follow["score"]),
                {"title": anchor or None, "follow_score": follow["score"]},
            ):
                links_queued_here += 1
                stats["links_queued"] += 1

        # Feed and sitemap links declared by the page are fetched independent of
        # link-follow depth (they use their own endpoint budgets, not --max-pages).
        for feed_url in (parsed_html.get("feeds") or [])[:MAX_FEEDS_PER_PAGE]:
            canon_feed = _canonical(feed_url, final_url)
            if not canon_feed or _is_login_like_url(canon_feed):
                continue
            if "comments/feed" in canon_feed.lower() or "comment-feed" in canon_feed.lower():
                continue
            same_site = research.site_key(_host(canon_feed)) == research.site_key(_host(final_url))
            if not follow_cross_site and not same_site:
                continue
            if push(canon_feed, item_depth, final_url, "feed_link", 1.2, {"kind": "feed", "title": _fallback_title(canon_feed)}):
                links_queued_here += 1
                stats["links_queued"] += 1
        for sitemap_url in (parsed_html.get("sitemaps") or [])[:MAX_SITEMAPS_PER_PAGE]:
            canon_sitemap = _canonical(sitemap_url, final_url)
            if not canon_sitemap or _is_login_like_url(canon_sitemap):
                continue
            same_site = research.site_key(_host(canon_sitemap)) == research.site_key(_host(final_url))
            if not follow_cross_site and not same_site:
                continue
            if embedded_media_count == 0 and push(
                canon_sitemap, item_depth, final_url, "sitemap_link", 0.7,
                {"kind": "sitemap", "title": _fallback_title(canon_sitemap)},
            ):
                links_queued_here += 1
                stats["links_queued"] += 1

        page_record = dict(base_page)
        page_record.update(
            {
                "kind": "page",
                "title": title,
                "description": description,
                "site_name": meta.get("site_name"),
                "image": _canonical(meta.get("image"), final_url),
                "rendered": rendered_flag,
                "needs_render": bool(extracted.get("needs_render")),
                "render_reasons": list(extracted.get("render_reasons") or [])[:4],
                "embedded_candidates": len(page_candidates),
                "links_found": len(parsed_html.get("links") or []),
                "links_queued": links_queued_here,
                "candidate_urls": page_candidate_urls,
                "candidate_signals": sorted(set(candidate_signals))[:8] if candidate_signals else [],
                "feeds": [_canonical(value, final_url) for value in (parsed_html.get("feeds") or [])[:MAX_FEEDS_PER_PAGE] if _canonical(value, final_url)],
                "sitemaps": [_canonical(value, final_url) for value in (parsed_html.get("sitemaps") or [])[:MAX_SITEMAPS_PER_PAGE] if _canonical(value, final_url)],
                "oembed_urls": oembed_urls[:3],
                "truncated": bool(response.get("truncated")),
                "topic_relevant": True,
                "topic_hits": topic_hits,
                "topic_required": topic_required,
                "seed_title": seed_meta.get("title"),
                "seed_snippet": seed_meta.get("snippet"),
            }
        )
        if embedded_media_count == 0 and extracted.get("needs_render") and not rendered_flag:
            page_record["note"] = "page looks JS-only/blob-player; re-run with --render (optional browser backend) or open it yourself"
        pages.append(page_record)
        _ = before_count

    if heap:
        deferred_budget.extend(list(heap))
    if deferred_budget:
        stats["pages_queued_left"] = len(deferred_budget)
        for _depth, _prio, _seq, item in deferred_budget[:10]:
            skipped.append(
                {
                    "url": item.get("url"),
                    "source": "budget",
                    "reason": f"not fetched: page limit {max_pages} reached (depth {item.get('depth')})",
                }
            )

    nested_embed_candidates = _validate_player_candidates(client, candidates, query=query, stats=stats)
    for nested in nested_embed_candidates:
        add_candidate(nested)
    pre_ranked = sorted(candidates, key=_discover_rank_key)
    validated_items, validation_stats = _validate_direct_candidates(client, pre_ranked, skipped)
    stats["validated_direct_candidates"] = validation_stats.get("validated", 0)
    stats["validation_invalid"] = validation_stats.get("invalid", 0)
    stats["validation_not_checked"] = validation_stats.get("not_checked", 0)
    if requested_kind != "all":
        filtered_items = []
        for item in validated_items:
            if str(item.get("media_kind") or "").lower() == requested_kind:
                filtered_items.append(item)
            else:
                stats["filtered_by_kind"] += 1
        validated_items = filtered_items
    ranked = sorted(validated_items, key=_discover_rank_key)
    truncated_candidates = 0
    if len(ranked) > MAX_CANDIDATES:
        truncated_candidates = len(ranked) - MAX_CANDIDATES
        ranked = ranked[:MAX_CANDIDATES]
    for index, item in enumerate(ranked, 1):
        item["rank"] = index
    stats["media_candidates"] = len(ranked)
    stats["skipped_items"] = len(skipped)
    payload = {
        "query": query or None,
        "generated_at": research.utc_now(),
        "provider": provider_summary,
        "seeds": all_seed_entries,
        "pages": pages,
        "candidates": ranked,
        "errors": errors,
        "skipped": skipped,
        "stats": stats,
        "limits": {
            "search_limit": search_limit,
            "queries": queries,
            "max_pages": max_pages,
            "depth": depth,
            "same_site_only": bool(same_site_only),
            "timeout": timeout,
            "delay": delay,
            "render": bool(render),
            "kind": requested_kind,
            "sites": list(sites or []),
            "filetypes": list(filetypes or []),
            "after": after,
            "before": before,
            "lang": lang,
            "aggressive": bool(aggressive),
            "truncated_candidates": truncated_candidates,
        },
        "note": (
            "Open-web discovery lists candidates only; it never bypasses logins, challenges, DRM or robots.txt. "
            "Pass URLs to `sa.py download` (or `inspect`/`preview`) and verify rights/frames yourself."
        ),
    }
    if not query and not all_seed_entries:
        payload["note"] = (
            "No query or seed URLs supplied. Use `sa.py discover \"subject\"` with a configured search provider, "
            "or pass URLs from your agent's own web search with --url/--url-file."
        )
    return payload


def render_markdown(payload: dict) -> str:
    """Render a discover payload as readable Markdown."""
    lines: List[str] = []
    query = payload.get("query")
    title = f"## Open-web discovery — {query}" if query else "## Open-web discovery"
    lines.extend([title, ""])
    provider = payload.get("provider") or {}
    if provider.get("enabled"):
        lines.append(
            f"Provider: **{provider.get('name') or 'search'}** — "
            f"{provider.get('results_count', 0)} result(s) from {len(provider.get('queries') or [])} query(ies)."
        )
    elif provider.get("configured") and provider.get("errors"):
        lines.append(f"Provider: **{provider.get('name') or 'search'}** — error: {'; '.join(str(e) for e in provider.get('errors') or [])}")
    else:
        note = provider.get("note") or "No search provider configured; using supplied URLs."
        lines.append(f"Provider: none — {note}")
    stats = payload.get("stats") or {}
    candidates = payload.get("candidates") or []
    lines.append(
        f"Seeds: {stats.get('seed_urls', len(payload.get('seeds') or []))} · "
        f"Pages fetched: {stats.get('pages_fetched', len(payload.get('pages') or []))} · "
        f"Media candidates: {len(candidates)}"
    )
    lines.append("")
    if candidates:
        lines.append(f"### Media candidates ({len(candidates)})")
        lines.append("")
        for item in candidates:
            bits = [f"[{item.get('kind') or 'media'}", f"{item.get('media_kind') or 'media'}]", f"score {item.get('score')}",
                    f"confidence {item.get('confidence')}"]
            lines.append(f"{item.get('rank', '')}. {_one_line(item.get('title') or _fallback_title(item.get('url') or ''), 180)} — {' · '.join(bits)}")
            lines.append(f"   {item.get('url')}")
            origin = item.get("page_url") or "provider result"
            line = f"   via {item.get('discovered_via') or 'unknown'} · {item.get('evidence') or 'evidence'} · found on: {origin}"
            if item.get("page_title"):
                line += f" (page: {_one_line(item['page_title'], 120)})"
            lines.append(line)
            if item.get("reason"):
                lines.append(f"   {item.get('reason')}")
            if item.get("provider_query"):
                lines.append(
                    f"   provider: {item.get('provider_query')} (#{item.get('provider_rank') or '?'}, {item.get('engine') or 'search'})"
                )
            if item.get("note"):
                lines.append(f"   note: {_one_line(item['note'], 180)}")
        lines.append("")
    else:
        lines.append("_No media candidates found._")
        lines.append("")
    pages = payload.get("pages") or []
    if pages:
        lines.append(f"### Pages fetched ({len(pages)})")
        lines.append("")
        for page in pages[:30]:
            bits = [f"depth {page.get('depth')}", str(page.get("kind") or "page")]
            if page.get("rendered"):
                bits.append("rendered")
            if page.get("needs_render") and not page.get("rendered"):
                bits.append("needs_render")
            if page.get("kind") == "page":
                bits.append(f"embedded {page.get('embedded_candidates', 0)}")
                bits.append(f"links queued {page.get('links_queued', 0)}")
            elif page.get("kind") == "feed":
                bits.append(f"items {page.get('published_items', 0)}")
                bits.append(f"links queued {page.get('links_queued', 0)}")
            elif page.get("kind") == "sitemap":
                bits.append(f"urls {page.get('urls_seen', 0)}")
                bits.append(f"links queued {page.get('links_queued', 0)}")
            lines.append(f"- {_one_line(page.get('title') or _fallback_title(page.get('final_url') or page.get('url') or ''), 160)} — {' · '.join(bits)}")
            lines.append(f"  {page.get('final_url') or page.get('url')}")
            if page.get("description"):
                lines.append(f"  {_one_line(page.get('description'), 260)}")
            if page.get("note"):
                lines.append(f"  note: {page.get('note')}")
        if len(pages) > 30:
            lines.append(f"- … {len(pages) - 30} more page(s) in JSON")
        lines.append("")
    skipped = payload.get("skipped") or []
    if skipped:
        lines.append(f"### Skipped ({len(skipped)})")
        lines.append("")
        for item in skipped[:20]:
            lines.append(f"- {item.get('url')} — {item.get('reason')}")
        if len(skipped) > 20:
            lines.append(f"- … {len(skipped) - 20} more skipped item(s) in JSON")
        lines.append("")
    errors = payload.get("errors") or []
    if errors:
        lines.append(f"### Notes and errors ({len(errors)})")
        lines.append("")
        for error in errors[:20]:
            bits = [str(error.get("source") or "error")]
            if error.get("query"):
                bits.append(str(error["query"]))
            if error.get("url"):
                bits.append(str(error["url"]))
            lines.append(f"- {' · '.join(bits)}: {_one_line(error.get('message'), 260)}")
        if len(errors) > 20:
            lines.append(f"- … {len(errors) - 20} more error(s) in JSON")
        lines.append("")
    lines.append(
        "Discovery is evidence for you to check, not clearance: open candidates/source pages, run `sa.py preview` or "
        "download + contact-sheet review, and verify licence signals yourself."
    )
    return "\n".join(lines).rstrip()

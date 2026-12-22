#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Pure-Python extraction of direct and embedded media URLs from HTML pages.

No browser automation and no third-party dependencies. Finds what a static
page exposes in its HTML and inline configuration:

- Open Graph and Twitter video meta tags
- JSON-LD VideoObject ``contentUrl`` / ``embedUrl``
- ``<video>`` / ``<video-js>`` / ``<source>`` tags (including lazy data-* sources)
- JWPlayer, video.js and Brightcove/Polymer player metadata
- nested JSON player configs and media URLs inside inline scripts
- player ``<iframe>`` elements (known video hosts first)

The result is a prioritized candidate list. Direct media files can be fetched
with urllib; streams and iframes are handed to yt-dlp by ``sa.py``. Players
that only expose ``blob:`` / MediaSource playback are classified as needing an
optional browser render (see ``browser_fetch.py``); static extraction never
requires one.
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

import licensing  # local module next to this script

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
    "brightcove.com",
    "bcove.video",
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
    r"""(?:https?:)?//[^\s"'<>\\?#]+?\.(?:mp4|webm|m4v|mov|ogv|m3u8|mpd)
        (?:\?[^\s"'<>\\]*)?(?=$|["'\s<>\\,;)])""",
    re.IGNORECASE | re.VERBOSE,
)
_REL_MEDIA_RE = re.compile(
    r"""["'(](?![a-zA-Z][a-zA-Z0-9+.-]*:|//)
        ([^\s"'<>()\\?#]+?\.(?:mp4|webm|m4v|mov|ogv|m3u8|mpd)
        (?:\?[^\s"'<>()\\]*)?)["')]""",
    re.IGNORECASE | re.VERBOSE,
)
_BLOB_LITERAL_RE = re.compile(r"blob:https?://[^\s\"'<>)]+", re.IGNORECASE)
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
    "thumb",
    "thumbnail",
    "poster",
}
_SUSPICIOUS_STEM_PARTS = (
    "favicon",
    "sprite",
    "spinner",
    "loader",
    "tracking",
    "pixel",
    "thumbnail",
    "thumb",
    "poster",
    "storyboard",
)
_IGNORE_EXTS = (
    ".ogg",
    ".mp3",
    ".opus",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".wma",
    ".mid",
    ".midi",
    ".vtt",
    ".srt",
    ".ass",
    ".ttml",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".avif",
    ".bmp",
    ".ico",
    ".gif",
    ".svg",
    ".tif",
    ".tiff",
    ".css",
    ".js",
    ".json",
    ".txt",
    ".xml",
    ".ts",
    ".m4s",
)

_TRACKER_HOSTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "connect.facebook.net",
    "scorecardresearch.com",
    "quantserve.com",
    "hotjar.com",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "amplitude.com",
    "sentry.io",
    "clarity.ms",
    "newrelic.com",
    "nr-data.net",
    "bat.bing.com",
    "adsrvr.org",
    "adnxs.com",
    "amazon-adsystem.com",
    "taboola.com",
    "outbrain.com",
    "criteo.com",
    "moatads.com",
    "imasdk.googleapis.com",
    "2mdn.net",
    "teads.tv",
    "spotxchange.com",
    "springserve.com",
    "tremorhub.com",
    "innovid.com",
    "serving-sys.com",
    "flashtalking.com",
    "adform.net",
)
_TRACKER_SEGMENTS = {
    "track",
    "tracking",
    "tracker",
    "pixel",
    "beacon",
    "analytics",
    "telemetry",
    "collect",
    "impression",
    "impressions",
    "adserver",
    "ad-serving",
    "ads",
    "ad",
    "vast",
    "vpaid",
    "advert",
    "adverts",
    "advertisement",
    "advertisements",
    "pagead",
    "doubleclick",
    "gtag",
    "metrics",
    "stats",
}
_THUMBNAIL_SEGMENTS = {
    "thumb",
    "thumbs",
    "thumbnail",
    "thumbnails",
    "poster",
    "posters",
    "sprite",
    "sprites",
    "storyboard",
    "storyboards",
    "placeholder",
    "placeholders",
}
_THUMBNAIL_TOKENS = {
    "thumb",
    "thumbs",
    "thumbnail",
    "thumbnails",
    "poster",
    "posters",
    "sprite",
    "sprites",
    "storyboard",
    "storyboards",
    "favicon",
    "placeholder",
}

_TRAILER_WORD_RE = re.compile(
    r"(?:^|[^a-z])(?:trailers?|teasers?|promos?|previews?|sizzle|sneak[\s_-]?peek|coming[\s_-]?soon)(?:[^a-z]|$)",
    re.IGNORECASE,
)
_TRAILER_DIR_RE = re.compile(r"/(?:trailers?|teasers?|promos?|previews?)/", re.IGNORECASE)

_MIME_DIRECT = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-m4v": ".m4v",
    "video/ogg": ".ogv",
}
_MIME_STREAM = {
    "application/vnd.apple.mpegurl": ".m3u8",
    "application/x-mpegurl": ".m3u8",
    "application/mpegurl": ".m3u8",
    "application/dash+xml": ".mpd",
}
_MIME_IGNORE = {
    "video/mp2t",
    "video/iso.segment",
    "video/fmp4",
    "audio/mpegurl",
    "audio/x-mpegurl",
}
# Public aliases for the optional renderer (browser_fetch.py).
MIME_DIRECT = _MIME_DIRECT
MIME_STREAM = _MIME_STREAM

# Nested JSON config keys that carry media URLs, and keys that never do.
_MEDIA_CONFIG_KEYS = {
    "file",
    "src",
    "url",
    "contenturl",
    "content_url",
    "videourl",
    "video_url",
    "playbackurl",
    "playback_url",
    "streamurl",
    "stream_url",
    "mediaurl",
    "media_url",
    "downloadurl",
    "download_url",
    "hls",
    "hlsurl",
    "hls_url",
    "dash",
    "dashurl",
    "dash_url",
    "manifest",
    "manifesturl",
    "manifest_url",
    "m3u8",
    "mp4",
    "webm",
    "m4v",
    "mov",
    "mpd",
    "file_url",
    "videofile",
    "video_file",
    "videopath",
    "video_path",
    "source",
    "sources",
    "playlist",
    "renditions",
    "stream",
    "streams",
}
_STRONG_MEDIA_KEYS = {
    "hls",
    "hlsurl",
    "hls_url",
    "dash",
    "dashurl",
    "dash_url",
    "manifest",
    "manifesturl",
    "manifest_url",
    "m3u8",
    "mp4",
    "webm",
    "m4v",
    "mov",
    "mpd",
}
_IGNORED_CONFIG_KEYS = {
    "thumbnail",
    "thumbnails",
    "thumb",
    "thumbs",
    "poster",
    "image",
    "images",
    "icon",
    "icons",
    "logo",
    "logos",
    "avatar",
    "avatars",
    "sprite",
    "sprites",
    "storyboard",
    "storyboards",
    "preview",
    "previews",
    "tracking",
    "trackers",
    "analytics",
    "telemetry",
    "beacon",
    "beacons",
    "pixel",
    "pixels",
    "metrics",
    "stats",
    "ads",
    "ad",
    "advertising",
    "adverts",
    "vast",
    "vpaid",
    "ima",
    "subtitles",
    "captions",
    "tracks",
    "texttracks",
    "chapters",
    "cues",
}
_MIME_KEYS = ("type", "mimeType", "mime_type", "mime", "contentType", "content_type")
_TITLE_KEYS = ("title", "name", "label", "ariaLabel", "aria-label", "alt", "caption")

_LAZY_URL_ATTRS = (
    "data-src",
    "data-video",
    "data-video-src",
    "data-video-url",
    "data-lazy-src",
    "data-file",
    "data-source",
    "data-mp4",
    "data-hls",
    "data-stream",
)
_STRONG_ATTRS = {"data-file", "data-mp4", "data-hls", "data-stream", "data-video-src", "data-video-url"}
_CONFIG_ATTRS = ("data-setup", "data-config", "data-player-config", "data-video-config")


# --------------------------------------------------------------------------
# URL helpers and filters
# --------------------------------------------------------------------------

def _url_path_lower(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).path.lower()
    except ValueError:
        return ""


def _is_blob_url(raw: Any) -> bool:
    return str(raw or "").strip().lower().startswith("blob:")


def _unescape_js_urls(text: str) -> str:
    """Undo common JS/JSON URL escapes found in inline configs and scripts."""
    if not text:
        return text or ""
    text = html.unescape(text)
    text = re.sub(r"\\+u002[fF]", "/", text)
    text = re.sub(r"\\+u0026", "&", text)
    text = re.sub(r"\\+u003[dD]", "=", text)
    text = re.sub(r"\\+u003[fF]", "?", text)
    text = re.sub(r"\\+u003[aA]", ":", text)
    text = re.sub(r"\\+x2[fF]", "/", text)
    text = re.sub(r"\\+x26", "&", text)
    text = re.sub(r"\\+x3[dD]", "=", text)
    text = re.sub(r"\\+x3[fF]", "?", text)
    text = re.sub(r"\\+/", "/", text)
    return text


def _has_media_extension(raw: Any) -> bool:
    text = _unescape_js_urls(str(raw or "")).strip().strip("\"'")
    if not text:
        return False
    try:
        path = urllib.parse.urlsplit(text).path.lower()
    except ValueError:
        path = text.split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith(DIRECT_EXTS + STREAM_EXTS)


def _looks_url_like(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    if text.startswith(("http://", "https://", "//", "/", "./", "../")):
        return True
    return "/" in text


def is_tracker_url(url: str) -> bool:
    """True for analytics/ad/tracking URLs that should never become candidates."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    for tracker in _TRACKER_HOSTS:
        if host == tracker or host.endswith("." + tracker):
            return True
    if (host == "facebook.com" or host.endswith(".facebook.com")) and parts.path.lower().startswith("/tr"):
        return True
    segments = [seg for seg in parts.path.lower().split("/") if seg]
    if any(seg in _TRACKER_SEGMENTS for seg in segments):
        return True
    return False


def is_thumbnail_url(url: str) -> bool:
    """True for poster/thumbnail/sprite-style media paths (not the main clip)."""
    path = urllib.parse.unquote(_url_path_lower(url))
    segments = [seg for seg in path.split("/") if seg]
    if any(seg in _THUMBNAIL_SEGMENTS for seg in segments[:-1]):
        return True
    filename = segments[-1] if segments else ""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", stem) if tok]
    return any(tok in _THUMBNAIL_TOKENS for tok in tokens)


def _is_suspicious_inline(url: str) -> bool:
    """Filter favicon/logo/spinner-style .webm/.mp4 strings picked up from HTML/JS."""
    path = _url_path_lower(url)
    filename = path.rsplit("/", 1)[-1]
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    if stem in _NON_MEDIA_STEMS:
        return True
    return any(part in stem for part in _SUSPICIOUS_STEM_PARTS)


def is_trailer_text(text: Any) -> bool:
    return bool(_TRAILER_WORD_RE.search(str(text or "")))


def is_trailer_url(url: str) -> bool:
    path = urllib.parse.unquote(_url_path_lower(url))
    filename = path.rsplit("/", 1)[-1]
    if is_trailer_text(filename):
        return True
    return bool(_TRAILER_DIR_RE.search("/" + path.lstrip("/")))


def _path_ignored(url: str) -> bool:
    return _url_path_lower(url).endswith(_IGNORE_EXTS)


def _resolve_url(raw: str, base_url: str) -> Optional[str]:
    raw = _unescape_js_urls(str(raw or "")).strip().strip("\"'")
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


def resolve_url(raw: str, base_url: str) -> Optional[str]:
    """Public wrapper for resolving a possibly-relative media URL."""
    return _resolve_url(raw, base_url)


def classify_media_url(url: str) -> str:
    """Return 'direct', 'stream' or 'iframe' for a resolved URL."""
    path = _url_path_lower(url)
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


def _extension(url: str) -> Optional[str]:
    path = _url_path_lower(url)
    for ext in DIRECT_EXTS + STREAM_EXTS:
        if path.endswith(ext):
            return ext
    return None


def parse_srcset_urls(value: Any) -> list[tuple[str, str]]:
    """Parse a srcset attribute into (url, descriptor) pairs, preserving order."""
    items: list[tuple[str, str]] = []
    for part in str(value or "").split(","):
        chunk = part.strip()
        if not chunk:
            continue
        pieces = chunk.split(None, 1)
        url = pieces[0].strip()
        descriptor = pieces[1].strip() if len(pieces) > 1 else ""
        if url:
            items.append((url, descriptor))
    return items


def _parse_srcset(value: Any) -> list[tuple[str, str]]:
    items = parse_srcset_urls(value)

    def weight(item: tuple[str, str]) -> float:
        match = re.search(r"(\d+(?:\.\d+)?)\s*[wx]", item[1], re.IGNORECASE)
        if not match:
            return 0.0
        try:
            return float(match.group(1))
        except ValueError:
            return 0.0

    items.sort(key=weight, reverse=True)
    return items


class NotHtmlError(RuntimeError):
    """The requested URL did not return an HTML page."""

    def __init__(self, message: str, content_type: str = "", final_url: str = ""):
        super().__init__(message)
        self.content_type = content_type
        self.final_url = final_url


# --------------------------------------------------------------------------
# JSON/config extraction
# --------------------------------------------------------------------------

def _prefixed_seed(
    raw: Any,
    source: str,
    priority: int,
    *,
    mime: Optional[str] = None,
    trailer: bool = False,
    allow_extensionless: bool = False,
    kind_hint: Optional[str] = None,
) -> dict:
    return {
        "url": str(raw or "").strip(),
        "source": source,
        "priority": priority,
        "mime": mime,
        "trailer": bool(trailer),
        "allow_extensionless": bool(allow_extensionless),
        "kind_hint": kind_hint,
    }


def _walk_jsonld(node: Any, out: Optional[list[dict]] = None) -> list[dict]:
    if out is None:
        out = []
    if isinstance(node, list):
        for item in node:
            _walk_jsonld(item, out)
        return out
    if not isinstance(node, dict):
        return out

    raw_type = node.get("@type", "")
    types = raw_type if isinstance(raw_type, list) else [raw_type]
    is_video = any("video" in str(item).lower() for item in types)
    content_url = node.get("contentUrl")
    embed_url = node.get("embedUrl")
    title_hint = ""
    for key in ("name", "headline", "title"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            title_hint = value
            break
    trailer = is_trailer_text(title_hint)
    if is_video or (content_url and embed_url):
        if isinstance(content_url, str):
            out.append(_prefixed_seed(content_url, "json-ld:contentUrl", 20, trailer=trailer))
        elif isinstance(content_url, list):
            for item in content_url:
                if isinstance(item, str):
                    out.append(_prefixed_seed(item, "json-ld:contentUrl", 20, trailer=trailer))
        if isinstance(embed_url, str):
            out.append(_prefixed_seed(embed_url, "json-ld:embedUrl", 21, trailer=trailer, kind_hint="iframe"))

    for value in node.values():
        if isinstance(value, (dict, list)):
            _walk_jsonld(value, out)
    return out


def _config_mime(node: dict) -> Optional[str]:
    for key in _MIME_KEYS:
        value = node.get(key)
        if isinstance(value, str) and "/" in value:
            return value.strip().lower().split(";")[0].strip()
    return None


def _dict_has_trailer(node: dict) -> bool:
    if node.get("trailer") is True:
        return True
    for key in _TITLE_KEYS:
        value = node.get(key)
        if isinstance(value, str) and is_trailer_text(value):
            return True
    return False


def _mime_is_media(mime: Optional[str]) -> bool:
    if not mime:
        return False
    mime = mime.lower()
    return mime in _MIME_DIRECT or mime in _MIME_STREAM


def _walk_config_json(
    node: Any,
    prefix: str,
    priority: int,
    *,
    trailer_hint: bool = False,
    player_context: bool = False,
    blocked_audio: Optional[list[str]] = None,
    out: Optional[list[dict]] = None,
) -> list[dict]:
    """Walk nested JSON player/state configs and collect media URL seeds."""
    if out is None:
        out = []
    if isinstance(node, list):
        for item in node:
            _walk_config_json(
                item,
                prefix,
                priority,
                trailer_hint=trailer_hint,
                player_context=player_context,
                blocked_audio=blocked_audio,
                out=out,
            )
        return out
    if not isinstance(node, dict):
        return out

    node_trailer = bool(trailer_hint) or _dict_has_trailer(node)
    mime = _config_mime(node)
    mime_lower = mime or ""
    mime_audio_or_image = mime_lower.startswith(("audio/", "image/", "text/", "application/json", "application/javascript"))

    def add_string_value(raw_value: str, key_low: str, key_label: str) -> None:
        raw = raw_value.strip()
        if not raw:
            return
        if mime_audio_or_image:
            if blocked_audio is not None:
                blocked_audio.append(raw)
            return
        if _is_blob_url(raw):
            out.append(_prefixed_seed(raw, f"{prefix}:{key_label}", priority, trailer=node_trailer))
            return
        strong_key = key_low in _STRONG_MEDIA_KEYS
        allow_ext = (
            _mime_is_media(mime)
            or strong_key
            or (player_context and key_low in ("file", "src", "url", "source"))
        )
        if _has_media_extension(raw):
            out.append(
                _prefixed_seed(
                    raw,
                    f"{prefix}:{key_label}",
                    priority,
                    mime=mime,
                    trailer=node_trailer,
                    allow_extensionless=allow_ext,
                )
            )
        elif allow_ext and _looks_url_like(raw):
            out.append(
                _prefixed_seed(
                    raw,
                    f"{prefix}:{key_label}",
                    priority,
                    mime=mime,
                    trailer=node_trailer,
                    allow_extensionless=True,
                )
            )

    for key, value in node.items():
        key_str = str(key)
        key_low = key_str.lower()
        if key_low in _IGNORED_CONFIG_KEYS:
            continue
        if key_low in _MEDIA_CONFIG_KEYS:
            if isinstance(value, str):
                add_string_value(value, key_low, key_str)
            elif isinstance(value, list):
                if all(isinstance(item, str) for item in value):
                    for item in value:
                        add_string_value(item, key_low, key_str)
                else:
                    _walk_config_json(
                        value,
                        prefix,
                        priority,
                        trailer_hint=node_trailer,
                        player_context=player_context,
                        blocked_audio=blocked_audio,
                        out=out,
                    )
            elif isinstance(value, dict):
                _walk_config_json(
                    value,
                    prefix,
                    priority,
                    trailer_hint=node_trailer,
                    player_context=player_context,
                    blocked_audio=blocked_audio,
                    out=out,
                )
            continue
        if isinstance(value, (dict, list)):
            _walk_config_json(
                value,
                prefix,
                priority,
                trailer_hint=node_trailer,
                player_context=player_context,
                blocked_audio=blocked_audio,
                out=out,
            )
    return out


def _single_to_double_quotes(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_double = False
    while i < n:
        ch = text[i]
        if in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            i += 1
            buf: list[str] = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    if nxt == "'":
                        buf.append("'")
                    elif nxt == '"':
                        buf.append('\\"')
                    else:
                        buf.append("\\" + nxt)
                    i += 2
                    continue
                if c == '"':
                    buf.append('\\"')
                    i += 1
                    continue
                if c == "'":
                    i += 1
                    break
                buf.append(c)
                i += 1
            out.append('"' + "".join(buf) + '"')
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _loose_json_loads(text: str) -> Any:
    """Parse JavaScript object literals with unquoted keys / single quotes."""
    candidate = text.strip()
    if not candidate:
        return None
    try:
        return json.loads(candidate)
    except (ValueError, TypeError):
        pass
    converted = _single_to_double_quotes(candidate)
    converted = re.sub(r'([{,]\s*)([A-Za-z_$][A-Za-z0-9_$]*)\s*:', r'\1"\2":', converted)
    converted = re.sub(r",(\s*[}\]])", r"\1", converted)
    try:
        return json.loads(converted)
    except (ValueError, TypeError):
        return None


def _parse_config_text(text: str) -> Any:
    if not text:
        return None
    value = _loose_json_loads(text)
    return value


def _extract_balanced(text: str, start: int, max_len: int = 300_000) -> Optional[str]:
    if start < 0 or start >= len(text) or text[start] not in "[{":
        return None
    pairs = {"[": "]", "{": "}"}
    stack: list[str] = []
    in_str: Optional[str] = None
    esc = False
    end_limit = min(len(text), start + max_len)
    i = start
    while i < end_limit:
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch in "[{":
                stack.append(pairs[ch])
            elif ch in "]}":
                if not stack or stack[-1] != ch:
                    return None
                stack.pop()
                if not stack:
                    return text[start : i + 1]
        i += 1
    return None


def _read_js_string(text: str, start: int) -> tuple[Optional[str], int]:
    if start >= len(text) or text[start] not in ("'", '"'):
        return None, start
    quote = text[start]
    buf: list[str] = []
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in ("'", '"', "\\", "/"):
                buf.append(nxt)
            elif nxt == "n":
                buf.append("\n")
            elif nxt == "t":
                buf.append("\t")
            else:
                buf.append("\\" + nxt)
            i += 2
            continue
        if ch == quote:
            return "".join(buf), i + 1
        buf.append(ch)
        i += 1
    return None, start


def _config_after(text: str, pos: int) -> tuple[Any, Optional[str]]:
    """Read a JSON object/array (or JSON.parse('...')) starting after pos."""
    n = len(text)
    i = pos
    while i < n and text[i].isspace():
        i += 1
    if i >= n:
        return None, None
    if text.startswith("JSON.parse", i):
        paren = text.find("(", i)
        if paren == -1:
            return None, None
        j = paren + 1
        while j < n and text[j].isspace():
            j += 1
        inner, _ = _read_js_string(text, j)
        if inner is None:
            return None, None
        parsed = _parse_config_text(inner)
        if parsed is not None:
            return parsed, None
        return None, inner[:300_000]
    if text[i] in "[{":
        chunk = _extract_balanced(text, i)
        if chunk is None:
            return None, None
        return _parse_config_text(chunk), chunk
    return None, None


_JS_MEDIA_PAIR_RE = re.compile(
    r"""["']?(file|src|url|contentUrl|contentURL|videoUrl|video_url|videoURL|playbackUrl|playback_url|
        streamUrl|stream_url|mediaUrl|media_url|hls|hlsUrl|dash|dashUrl|manifest|manifestUrl|
        mp4|webm|m3u8|mpd|source)["']?\s*:\s*["']([^"']+)["']""",
    re.IGNORECASE | re.VERBOSE,
)


def _seeds_from_js_pairs(
    text: str,
    prefix: str,
    priority: int,
    *,
    trailer_hint: bool = False,
    player_context: bool = False,
) -> list[dict]:
    """Regex fallback for JS object literals that are not valid JSON."""
    seeds: list[dict] = []
    for match in _JS_MEDIA_PAIR_RE.finditer(text[:300_000]):
        key = match.group(1)
        key_low = key.lower()
        raw = match.group(2).strip()
        if not raw:
            continue
        allow_ext = key_low in _STRONG_MEDIA_KEYS or (
            player_context and key_low in ("file", "src", "url", "source")
        )
        if _is_blob_url(raw) or _has_media_extension(raw) or (allow_ext and _looks_url_like(raw)):
            seeds.append(
                _prefixed_seed(
                    raw,
                    f"{prefix}:{key}",
                    priority,
                    trailer=trailer_hint,
                    allow_extensionless=allow_ext,
                )
            )
    return seeds


_STATE_ASSIGN_RE = re.compile(
    r"(?:window\.)?(__INITIAL_STATE__|__PRELOADED_STATE__|__APOLLO_STATE__|__NEXT_DATA__|__NUXT__|__DATA__|"
    r"playerConfig|player_config|videoConfig|video_config|videoPlayerConfig|playbackConfig|mediaConfig)\s*=\s*",
    re.IGNORECASE,
)
_PLAYER_CALL_RE = re.compile(r"\b(jwplayer|videojs)\s*\(", re.IGNORECASE)
_NAMED_COLLECTION_RE = re.compile(
    r"""["']?(sources|playlist|renditions|playback)["']?\s*:\s*\[""",
    re.IGNORECASE,
)
_PLAYER_CONFIG_NAMES = {
    "playerconfig",
    "player_config",
    "videoconfig",
    "video_config",
    "videoplayerconfig",
    "playbackconfig",
    "mediaconfig",
}


def _extract_balanced_parens(text: str, start: int, max_len: int = 6000) -> tuple[Optional[str], int]:
    if start < 0 or start >= len(text) or text[start] != "(":
        return None, start
    depth = 0
    in_str: Optional[str] = None
    esc = False
    end_limit = min(len(text), start + max_len)
    i = start
    while i < end_limit:
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[start + 1 : i], i + 1
        i += 1
    return None, start


def _extract_inline_script_seeds(script_text: str, blocked_audio: Optional[list[str]] = None) -> list[dict]:
    """Pull player configs out of inline JS (JWPlayer, video.js, state JSON)."""
    text = _unescape_js_urls(script_text)
    if not text.strip():
        return []
    seeds: list[dict] = []

    for match in _PLAYER_CALL_RE.finditer(text):
        name = match.group(1).lower()
        prefix = "jwplayer" if name == "jwplayer" else "video.js"
        call_open = match.end() - 1
        inside, after_pos = _extract_balanced_parens(text, call_open)
        if inside is None:
            continue
        # videojs("id", { ... }): options object as the second argument.
        if inside:
            abs_inside = call_open + 1
            obj_match = re.search(r",\s*([\[{])", inside)
            if obj_match:
                obj_start = abs_inside + obj_match.start(1)
                data, chunk = _config_after(text, obj_start)
                if data is not None:
                    seeds.extend(
                        _walk_config_json(data, prefix, 36, player_context=True, blocked_audio=blocked_audio)
                    )
                elif chunk:
                    seeds.extend(_seeds_from_js_pairs(chunk, prefix, 38, player_context=True))
        # jwplayer("id").setup({...}) / videojs("id").src("...")
        after = text[after_pos : after_pos + 200]
        method = re.match(r"\s*\.\s*(setup|load|src)\s*\(", after)
        if not method:
            continue
        arg_pos = after_pos + method.end()
        method_name = method.group(1).lower()
        data, chunk = _config_after(text, arg_pos)
        if data is not None:
            seeds.extend(
                _walk_config_json(data, prefix, 36, player_context=True, blocked_audio=blocked_audio)
            )
        elif chunk:
            seeds.extend(_seeds_from_js_pairs(chunk, prefix, 38, player_context=True))
        elif method_name == "src":
            j = arg_pos
            while j < len(text) and text[j].isspace():
                j += 1
            raw_string, _ = _read_js_string(text, j)
            if raw_string and (
                _is_blob_url(raw_string) or _has_media_extension(raw_string) or _looks_url_like(raw_string)
            ):
                seeds.append(
                    _prefixed_seed(
                        raw_string,
                        f"{prefix}:src",
                        36,
                        allow_extensionless=True,
                        kind_hint="direct",
                    )
                )

    for match in _STATE_ASSIGN_RE.finditer(text):
        name = match.group(1)
        data, chunk = _config_after(text, match.end())
        player_context = name.lower() in _PLAYER_CONFIG_NAMES
        if data is not None:
            seeds.extend(
                _walk_config_json(
                    data,
                    f"state:{name}",
                    38,
                    player_context=player_context,
                    blocked_audio=blocked_audio,
                )
            )
        elif chunk:
            seeds.extend(
                _seeds_from_js_pairs(chunk, f"state:{name}", 38, player_context=player_context)
            )

    for count, match in enumerate(_NAMED_COLLECTION_RE.finditer(text[:400_000])):
        if count >= 25:
            break
        key = match.group(1)
        bracket = match.end() - 1
        chunk = _extract_balanced(text, bracket)
        if not chunk:
            continue
        data = _parse_config_text(chunk)
        if data is not None:
            seeds.extend(_walk_config_json(data, f"js-config:{key}", 38, blocked_audio=blocked_audio))
        else:
            seeds.extend(_seeds_from_js_pairs(chunk, f"js-config:{key}", 40))
    return seeds


# --------------------------------------------------------------------------
# HTML parser
# --------------------------------------------------------------------------

def _attr_trailer(attrs: dict[str, str]) -> bool:
    for key in ("title", "aria-label", "data-title", "data-video-title", "alt"):
        value = attrs.get(key)
        if value and is_trailer_text(value):
            return True
    return False


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base_href: Optional[str] = None
        self.title_parts: list[str] = []
        self.og_title: Optional[str] = None
        self._in_title = False
        self.video_stack: list[dict] = []
        self.audio_depth = 0
        self.picture_depth = 0
        self.empty_videos = 0
        self.raw: list[dict] = []
        self.audio_only: list[str] = []
        self.iframes: list[dict] = []
        self.jsonld_blocks: list[str] = []
        self.json_blocks: list[tuple[str, str]] = []
        self.inline_scripts: list[str] = []
        self._script: Optional[dict] = None
        self.license_links: list[str] = []
        self.oembed_links: list[tuple[int, str]] = []
        self.brightcove: list[tuple[str, str, str, str]] = []

    # -- attribute helpers ------------------------------------------------

    def _add_seed(
        self,
        raw: str,
        label: str,
        priority: int,
        *,
        mime: Optional[str] = None,
        trailer: bool = False,
        allow_extensionless: bool = False,
        kind_hint: Optional[str] = None,
    ) -> None:
        raw = str(raw or "").strip()
        if not raw:
            return
        self.raw.append(
            _prefixed_seed(
                raw,
                label,
                priority,
                mime=mime,
                trailer=trailer,
                allow_extensionless=allow_extensionless,
                kind_hint=kind_hint,
            )
        )

    def _ingest_config(
        self,
        text: str,
        label: str,
        priority: int,
        *,
        trailer: bool = False,
        player_context: bool = True,
    ) -> int:
        text = html.unescape(str(text or "")).strip()
        if not text:
            return 0
        data = _parse_config_text(text)
        if data is not None:
            seeds = _walk_config_json(
                data,
                label,
                priority,
                trailer_hint=trailer,
                player_context=player_context,
                blocked_audio=self.audio_only,
            )
        else:
            seeds = _seeds_from_js_pairs(
                text, label, priority, trailer_hint=trailer, player_context=player_context
            )
        self.raw.extend(seeds)
        return len(seeds)

    def _collect_brightcove(self, a: dict[str, str]) -> None:
        account = (a.get("data-account") or a.get("data-account-id") or "").strip()
        player = (a.get("data-player") or a.get("data-player-id") or "").strip()
        video_id = (a.get("data-video-id") or "").strip()
        if not (account and player and video_id):
            return
        embed_kind = (a.get("data-embed") or "default").strip() or "default"
        token = re.compile(r"^[A-Za-z0-9_-]+$")
        if not (token.match(account) and token.match(player) and token.match(video_id) and token.match(embed_kind)):
            return
        item = (account, player, embed_kind, video_id)
        if item not in self.brightcove:
            self.brightcove.append(item)

    def _handle_lazy_value(
        self,
        tag: str,
        attr: str,
        value: str,
        trailer: bool,
        frame: Optional[dict] = None,
    ) -> None:
        value = (value or "").strip()
        if not value:
            return
        label = f"<{tag} {attr}>"
        if value.startswith(("{", "[")):
            count = self._ingest_config(value, attr, 34, trailer=trailer)
            if count and frame is not None:
                frame["has_src"] = True
            return
        strong = attr in _STRONG_ATTRS
        if _is_blob_url(value):
            self._add_seed(value, label, 32, trailer=trailer)
            if frame is not None:
                frame["has_src"] = True
            return
        if _has_media_extension(value):
            self._add_seed(value, label, 32, trailer=trailer)
            if frame is not None:
                frame["has_src"] = True
            return
        if _looks_like_player_url(value):
            self._add_seed(value, label, 42, trailer=trailer, kind_hint="iframe")
            if frame is not None:
                frame["has_src"] = True
            return
        if strong and _looks_url_like(value):
            self._add_seed(value, label, 32, trailer=trailer, allow_extensionless=True)
            if frame is not None:
                frame["has_src"] = True

    def _handle_video_attrs(self, tag: str, a: dict[str, str]) -> None:
        trailer = _attr_trailer(a)
        frame = {"has_src": False, "trailer": trailer}
        self.video_stack.append(frame)
        self._collect_brightcove(a)
        label = "<video>" if tag == "video" else f"<{tag}>"
        mime = (a.get("type") or "").strip().lower() or None
        src = (a.get("src") or "").strip()
        if mime and mime.startswith("audio/"):
            # Audio-only player: ignore its media URLs even if they end in .mp4.
            if src:
                self.audio_only.append(src)
            for attr in _LAZY_URL_ATTRS:
                value = (a.get(attr) or "").strip()
                if value:
                    self.audio_only.append(value)
            return
        if src:
            self._add_seed(src, label, 30, mime=mime, trailer=trailer)
            frame["has_src"] = True
        for attr in _LAZY_URL_ATTRS:
            value = (a.get(attr) or "").strip()
            if value:
                self._handle_lazy_value(tag, attr, value, trailer, frame=frame)
        for attr in _CONFIG_ATTRS:
            value = (a.get(attr) or "").strip()
            if value:
                count = self._ingest_config(value, attr, 34, trailer=trailer)
                if count:
                    frame["has_src"] = True

    def _handle_source_attrs(self, a: dict[str, str]) -> None:
        source_values = [a.get("src") or ""] + [a.get(attr) or "" for attr in _LAZY_URL_ATTRS]
        source_values += [raw for raw, _ in parse_srcset_urls(a.get("srcset") or "")]
        if self.audio_depth > 0:
            self.audio_only.extend(value.strip() for value in source_values if value.strip())
            return
        if self.picture_depth > 0:
            return
        mime = (a.get("type") or "").strip().lower() or None
        if mime and mime.startswith("audio/"):
            self.audio_only.extend(value.strip() for value in source_values if value.strip())
            return
        in_video = bool(self.video_stack)
        if not in_video and not (mime and mime.startswith("video/")):
            # Outside <video>, only accept an unambiguous media file.
            src_probe = (a.get("src") or a.get("data-src") or "").strip()
            if not (_has_media_extension(src_probe) or _is_blob_url(src_probe)):
                return
        trailer = bool(self.video_stack and self.video_stack[-1].get("trailer"))
        if not trailer:
            trailer = _attr_trailer(a)
        found = False
        src = (a.get("src") or "").strip()
        if src:
            self._add_seed(src, "<source>", 31, mime=mime, trailer=trailer)
            found = True
        for attr in _LAZY_URL_ATTRS:
            value = (a.get(attr) or "").strip()
            if not value:
                continue
            if _is_blob_url(value):
                self._add_seed(value, f"<source {attr}>", 32, mime=mime, trailer=trailer)
                found = True
            elif _has_media_extension(value):
                self._add_seed(value, f"<source {attr}>", 32, mime=mime, trailer=trailer)
                found = True
            elif attr in _STRONG_ATTRS and _looks_url_like(value):
                self._add_seed(
                    value, f"<source {attr}>", 32, mime=mime, trailer=trailer, allow_extensionless=True
                )
                found = True
        if not src:
            for raw, _descriptor in _parse_srcset(a.get("srcset") or ""):
                if _is_blob_url(raw) or _has_media_extension(raw) or _mime_is_media(mime):
                    self._add_seed(raw, "<source srcset>", 32, mime=mime, trailer=trailer)
                    found = True
        if found and self.video_stack:
            self.video_stack[-1]["has_src"] = True

    def _handle_generic_attrs(self, tag: str, a: dict[str, str]) -> None:
        self._collect_brightcove(a)
        trailer = _attr_trailer(a)
        for attr in _CONFIG_ATTRS:
            value = (a.get(attr) or "").strip()
            if value:
                self._ingest_config(value, attr, 36, trailer=trailer)
        for attr in _LAZY_URL_ATTRS:
            value = (a.get(attr) or "").strip()
            if not value:
                continue
            if value.startswith(("{", "[")):
                self._ingest_config(value, attr, 36, trailer=trailer)
                continue
            if _is_blob_url(value):
                self._add_seed(value, f"<{tag} {attr}>", 44, trailer=trailer)
            elif _has_media_extension(value):
                self._add_seed(value, f"<{tag} {attr}>", 44, trailer=trailer)
            elif _looks_like_player_url(value):
                self._add_seed(value, f"<{tag} {attr}>", 42, trailer=trailer, kind_hint="iframe")
            elif attr in _STRONG_ATTRS and _looks_url_like(value):
                self._add_seed(value, f"<{tag} {attr}>", 44, trailer=trailer, allow_extensionless=True)

    # -- HTMLParser callbacks ---------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        a = {str(key).lower(): (value or "") for key, value in attrs}

        if tag == "base":
            if not self.base_href and a.get("href"):
                self.base_href = a["href"].strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").strip().lower()
            content = (a.get("content") or a.get("value") or "").strip()
            if key in ("og:title", "twitter:title"):
                if self.og_title is None and content:
                    self.og_title = content
            if content and key in _META_VIDEO:
                label, priority = _META_VIDEO[key]
                self._add_seed(content, label, priority)
            elif content and key == "twitter:player" and _looks_url_like(content):
                self._add_seed(content, "twitter:player", 42, kind_hint="iframe")
        elif tag == "link":
            rel = a.get("rel", "").lower().split()
            href_value = (a.get("href") or "").strip()
            if "license" in rel and href_value:
                self.license_links.append(href_value)
            link_type = (a.get("type") or "").strip().lower()
            if href_value and ("alternate" in rel or "oembed" in rel) and (
                "oembed" in link_type or "oembed" in href_value.lower()
            ):
                self.oembed_links.append((0 if "json" in link_type or "json" in href_value.lower() else 1, href_value))
        elif tag in ("video", "video-js", "brightcove-player"):
            self._handle_video_attrs(tag, a)
        elif tag == "audio":
            self.audio_depth += 1
            for attr in ("src",) + _LAZY_URL_ATTRS:
                value = (a.get(attr) or "").strip()
                if value:
                    self.audio_only.append(value)
        elif tag == "picture":
            self.picture_depth += 1
        elif tag == "source":
            self._handle_source_attrs(a)
        elif tag in ("iframe", "embed"):
            self._collect_brightcove(a)
            src = (a.get("src") or a.get("data-src") or a.get("data-url") or "").strip()
            if src and not src.lower().startswith(("about:", "javascript:", "data:")):
                self.iframes.append({"url": src, "trailer": _attr_trailer(a)})
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                rel = a.get("rel", "").lower().split()
                if "license" in rel:
                    self.license_links.append(href)
                cleaned = href.split("?", 1)[0].split("#", 1)[0].lower()
                if cleaned.endswith(DIRECT_EXTS + STREAM_EXTS):
                    trailer = _attr_trailer(a) or is_trailer_url(href)
                    self._add_seed(href, "<a href>", 60, trailer=trailer)
        elif tag == "script":
            self._collect_brightcove(a)
            script_type = (a.get("type") or "").lower()
            ident = (a.get("id") or "").strip()
            if "ld+json" in script_type:
                kind = "ld"
            elif a.get("src"):
                kind = "ignore"
            elif "json" in script_type or ident in ("__NEXT_DATA__", "__NUXT_DATA__", "__INITIAL_STATE__"):
                kind = "json"
            else:
                kind = "js"
            self._script = {"kind": kind, "id": ident, "buf": []}
        else:
            self._handle_generic_attrs(tag, a)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag in ("video", "video-js", "brightcove-player"):
            if self.video_stack:
                frame = self.video_stack.pop()
                if not frame.get("has_src"):
                    self.empty_videos += 1
        elif tag == "audio":
            self.audio_depth = max(0, self.audio_depth - 1)
        elif tag == "picture":
            self.picture_depth = max(0, self.picture_depth - 1)
        elif tag == "script" and self._script is not None:
            info = self._script
            self._script = None
            text = "".join(info.get("buf") or [])
            kind = info.get("kind")
            if kind == "ld":
                self.jsonld_blocks.append(text)
            elif kind == "json":
                self.json_blocks.append((info.get("id") or "json-config", text))
            elif kind == "js" and text.strip():
                self.inline_scripts.append(text)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._script is not None:
            self._script["buf"].append(data)


# --------------------------------------------------------------------------
# Candidate classification, ranking and extraction
# --------------------------------------------------------------------------

def _classify_media(
    url: str,
    mime: Optional[str] = None,
    kind_hint: Optional[str] = None,
    allow_extensionless: bool = False,
) -> Optional[tuple[str, Optional[str]]]:
    path = _url_path_lower(url)
    for ext in DIRECT_EXTS:
        if path.endswith(ext):
            return "direct", ext
    for ext in STREAM_EXTS:
        if path.endswith(ext):
            return "stream", ext
    mime_norm = (mime or "").split(";")[0].strip().lower()
    if mime_norm:
        if mime_norm.startswith(("audio/", "image/", "text/")):
            return None
        if mime_norm in _MIME_IGNORE:
            return None
        if mime_norm in _MIME_STREAM:
            return "stream", _MIME_STREAM[mime_norm]
        if mime_norm in _MIME_DIRECT:
            return "direct", _MIME_DIRECT[mime_norm]
    if _path_ignored(url):
        return None
    if kind_hint in ("direct", "stream") and allow_extensionless:
        hint_ext = _MIME_DIRECT.get(mime_norm) or _MIME_STREAM.get(mime_norm)
        return kind_hint, hint_ext
    if kind_hint == "iframe":
        return "iframe", None
    # Back-compatible default: any resolved URL without a media extension is a
    # potential player/iframe URL and is ranked as such.
    return "iframe", None


def finalize_candidates(seeds: list[dict], base_url: str, limit: int = 40) -> list[dict]:
    """Resolve, filter, dedupe and rank candidate seeds into public candidates.

    Each returned candidate has the stable shape
    ``{"url", "kind", "source", "priority", "extension"}`` where ``kind`` is
    ``direct``, ``stream`` or ``iframe``. Seeds may carry ``mime``,
    ``kind_hint``, ``allow_extensionless`` and ``trailer`` hints; seeds produced
    by a previous finalize pass can set ``finalized: True``.
    """
    resolved_entries: list[dict] = []
    for order, seed in enumerate(seeds or []):
        if not isinstance(seed, dict):
            continue
        raw = seed.get("url")
        if raw is None:
            continue
        raw_str = str(raw).strip()
        if not raw_str or _is_blob_url(raw_str):
            continue
        resolved = _resolve_url(raw_str, base_url)
        if not resolved:
            continue
        if is_tracker_url(resolved):
            continue
        label = str(seed.get("source") or "media")
        base_priority = int(seed.get("priority", 50))

        if seed.get("finalized") and seed.get("kind") in ("direct", "stream", "iframe"):
            kind = str(seed["kind"])
            extension = seed.get("extension")
            priority = base_priority
        else:
            classification = _classify_media(
                resolved,
                seed.get("mime"),
                seed.get("kind_hint"),
                bool(seed.get("allow_extensionless")),
            )
            if not classification:
                continue
            kind, extension = classification
            if kind == "iframe":
                priority = base_priority if is_known_player(resolved) else 80 + min(base_priority, 10)
            elif kind == "stream":
                priority = base_priority + (5 if base_priority < 40 else 3)
            elif label.lower() == "inline script/url":
                # Weak evidence: always after explicit media tags and player embeds.
                priority = base_priority + 10
            else:
                priority = base_priority

        if _path_ignored(resolved):
            continue
        if kind in ("direct", "stream"):
            if is_thumbnail_url(resolved) or _is_suspicious_inline(resolved):
                continue
        trailer = bool(seed.get("trailer")) or is_trailer_url(resolved)
        resolved_entries.append(
            {
                "url": resolved,
                "kind": kind,
                "source": label,
                "priority": int(priority),
                "extension": extension,
                "trailer": trailer,
                "_order": order,
            }
        )

    # Collapse duplicate URLs, keeping the best (lowest) priority seed. The URL
    # is only considered a trailer if every seed that referenced it was one.
    groups: dict[str, dict] = {}
    for entry in resolved_entries:
        url = entry["url"]
        existing = groups.get(url)
        if existing is None:
            groups[url] = dict(entry, _all_trailer=entry["trailer"])
            continue
        all_trailer = existing["_all_trailer"] and entry["trailer"]
        if (entry["priority"], entry["_order"]) < (existing["priority"], existing["_order"]):
            groups[url] = dict(entry, _all_trailer=all_trailer)
        else:
            existing["_all_trailer"] = all_trailer
    entries = list(groups.values())

    # Quality heuristic: when a strong non-trailer direct candidate exists,
    # push detectable trailers/teasers/previews behind it instead of dropping them.
    strong_non_trailer = [
        entry["priority"]
        for entry in entries
        if entry["kind"] == "direct" and not entry["_all_trailer"] and entry["priority"] <= 45
    ]
    if strong_non_trailer:
        strongest = max(strong_non_trailer)
        for entry in entries:
            if entry["kind"] == "direct" and entry["_all_trailer"]:
                entry["priority"] = max(entry["priority"], strongest) + 15

    entries.sort(key=lambda entry: (entry["priority"], entry["_order"]))

    candidates: list[dict] = []
    unknown_iframes = 0
    max_candidates = max(1, int(limit or 40))
    for entry in entries:
        url = entry["url"]
        if entry["kind"] == "iframe" and not is_known_player(url):
            unknown_iframes += 1
            if unknown_iframes > 3:
                continue
        candidates.append(
            {
                "url": url,
                "kind": entry["kind"],
                "source": entry["source"],
                "priority": entry["priority"],
                "extension": entry["extension"],
            }
        )
        if len(candidates) >= max_candidates:
            break
    return candidates


def _detect_mse_reasons(script_text: str) -> list[str]:
    reasons: list[str] = []
    if not script_text:
        return reasons
    checks = (
        (r"\bMediaSource\b", "MediaSource (MSE) player"),
        (r"\bSourceBuffer\b", "MediaSource SourceBuffer"),
        (r"\bHls\s*\.\s*isSupported\b|\bnew\s+Hls\s*\(|\bhls\.loadSource\b", "hls.js MSE player"),
        (r"\bdashjs\b|\bMediaPlayer\s*\(\s*\)\s*\.\s*initialize\s*\(", "dash.js MSE player"),
        (r"\bshaka\s*\.\s*(?:Player|net|media)\b", "shaka-player MSE player"),
        (r"createObjectURL\s*\(\s*(?:new\s+)?MediaSource", "MediaSource object URL"),
    )
    for pattern, label in checks:
        if re.search(pattern, script_text):
            reasons.append(label)
    return reasons


def seeds_from_jsonld(data: Any) -> list[dict]:
    """Public helper: media seeds from a parsed JSON-LD document."""
    return _walk_jsonld(data)


def analyze_inline_scripts(scripts: list[str]) -> tuple[list[dict], list[str]]:
    """Public helper: media seeds and blob:/MSE render reasons from inline JS."""
    seeds: list[dict] = []
    reasons: list[str] = []
    for script in scripts or []:
        text = _unescape_js_urls(str(script or ""))
        if not text.strip():
            continue
        seeds.extend(_extract_inline_script_seeds(text))
        if _BLOB_LITERAL_RE.search(text) and "blob: URL in page script" not in reasons:
            reasons.append("blob: URL in page script")
        for reason in _detect_mse_reasons(text):
            if reason not in reasons:
                reasons.append(reason)
    return seeds, reasons


def _looks_like_player_url(raw: Any) -> bool:
    text = str(raw or "").strip()
    if text.startswith(("http://", "https://", "//")):
        return is_known_player(text)
    return False


def extract_embedded(html_text: str, base_url: str) -> dict:
    """Extract prioritized media candidates from an HTML page.

    Returns ``{"title", "license_url", "needs_render", "render_reasons", "candidates"}``.
    Each candidate is ``{"url", "kind", "source", "priority", "extension"}`` with
    ``kind`` one of ``direct``, ``stream``, ``iframe`` or ``render``. A
    ``render`` candidate means the player only exposed ``blob:``/MediaSource
    playback and an optional browser render (``browser_fetch.py``, ``--render``)
    is needed to observe the real media URLs.
    """
    parser = _PageParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield what was parsed
        pass

    base = urllib.parse.urljoin(base_url, parser.base_href) if parser.base_href else base_url
    seeds: list[dict] = list(parser.raw)

    for block in parser.jsonld_blocks:
        block = block.strip()
        if not block:
            continue
        try:
            data = json.loads(block)
        except (ValueError, TypeError):
            continue
        seeds.extend(_walk_jsonld(data))

    for ident, block in parser.json_blocks:
        text = html.unescape(block).strip()
        if not text:
            continue
        ident_low = ident.lower()
        player_context = any(token in ident_low for token in ("player", "jw", "brightcove", "video"))
        data = _parse_config_text(text)
        if data is not None:
            seeds.extend(
                _walk_config_json(
                    data,
                    ident,
                    36,
                    player_context=player_context,
                    blocked_audio=parser.audio_only,
                )
            )
        else:
            seeds.extend(_seeds_from_js_pairs(text, ident, 40, player_context=player_context))

    for script in parser.inline_scripts:
        seeds.extend(_extract_inline_script_seeds(script, blocked_audio=parser.audio_only))

    audio_blocked = {
        resolved
        for resolved in (_resolve_url(raw, base) for raw in parser.audio_only)
        if resolved
    }

    for account, player, embed_kind, video_id in parser.brightcove:
        player_url = (
            f"https://players.brightcove.net/{urllib.parse.quote(account, safe='')}/"
            f"{urllib.parse.quote(player, safe='')}_{urllib.parse.quote(embed_kind, safe='')}/"
            f"index.html?videoId={urllib.parse.quote(video_id, safe='')}"
        )
        seeds.append(
            _prefixed_seed(player_url, "brightcove metadata", 24, kind_hint="iframe")
        )

    # Media URLs sitting in inline scripts / raw HTML attributes.
    unescaped = _unescape_js_urls(html.unescape(html_text or ""))
    seen_inline: set[str] = set()
    for match in _ABS_MEDIA_RE.finditer(unescaped):
        found = match.group(0).rstrip(".,;")
        if found not in seen_inline:
            seen_inline.add(found)
            if _resolve_url(found, base) in audio_blocked:
                continue
            seeds.append(_prefixed_seed(found, "inline script/url", 40))
    for match in _REL_MEDIA_RE.finditer(unescaped):
        found = match.group(1)
        if found not in seen_inline:
            seen_inline.add(found)
            if _resolve_url(found, base) in audio_blocked:
                continue
            seeds.append(_prefixed_seed(found, "inline script/url", 40))

    for iframe in parser.iframes:
        seeds.append(
            _prefixed_seed(iframe["url"], "<iframe>", 46, trailer=iframe.get("trailer", False), kind_hint="iframe")
        )

    # Players that only expose blob:/MSE need an optional browser render.
    render_reasons: list[str] = []

    def add_reason(reason: str) -> None:
        if reason and reason not in render_reasons:
            render_reasons.append(reason)

    playable_seeds: list[dict] = []
    for seed in seeds:
        if _is_blob_url(seed.get("url")):
            add_reason(f"blob: media URL from {seed.get('source') or 'player'}")
            continue
        playable_seeds.append(seed)

    script_text = "\n".join(_unescape_js_urls(script) for script in parser.inline_scripts)
    if script_text:
        if _BLOB_LITERAL_RE.search(script_text):
            add_reason("blob: URL in page script")
        for reason in _detect_mse_reasons(script_text):
            add_reason(reason)

    candidates = finalize_candidates(playable_seeds, base, limit=40)
    has_direct_or_stream = any(item["kind"] in ("direct", "stream") for item in candidates)
    has_known_iframe = any(
        item["kind"] == "iframe" and is_known_player(item["url"]) for item in candidates
    )
    if parser.empty_videos and not has_direct_or_stream and not has_known_iframe:
        add_reason("empty <video> element filled by JavaScript")

    needs_render = bool(render_reasons)
    if needs_render and not has_direct_or_stream:
        reason_text = "; ".join(render_reasons[:2])[:160]
        candidates.insert(
            0,
            {
                "url": base_url,
                "kind": "render",
                "source": f"render-needed: {reason_text}",
                "priority": 5,
                "extension": None,
            },
        )

    title_source = parser.og_title or "".join(parser.title_parts)
    title = re.sub(r"\s+", " ", title_source).strip()
    if len(title) > 180:
        title = title[:179].rstrip() + "…"
    oembed_urls: list[str] = []
    for _priority, href in sorted(parser.oembed_links, key=lambda item: item[0]):
        resolved_oembed = _resolve_url(href, base)
        if resolved_oembed and resolved_oembed not in oembed_urls:
            oembed_urls.append(resolved_oembed)
    has_external_player = any(
        item["kind"] == "iframe" and is_known_player(item["url"]) for item in candidates
    )
    license_info = licensing.analyze_html(
        html_text or "", base, embedded_player=has_external_player
    )
    return {
        "title": title or None,
        "license_url": license_info["license_url"],
        "license": license_info["license"],
        "license_signals": license_info["signals"],
        "needs_render": needs_render,
        "render_reasons": render_reasons,
        "candidates": candidates,
        "oembed_urls": oembed_urls[:3],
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

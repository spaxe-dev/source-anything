#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""research.py - entity-first source discovery for Source Anything.

Given a subject, resolve the entity through keyless Wikipedia/Wikidata APIs,
then probe the entity's official website(s) for useful media sources:
newsroom, press and media pages, sitemaps, RSS/Atom feeds, same-site links
whose URL or anchor text suggests press/media/video/gallery, one-hop
inspection of the best pages for embedded media, and official social/video
profiles. An optional, env-configured web search provider (SearXNG, Brave or
Tavily) can add leads; everything works with zero API keys.

Standard library only. Python 3.9+.

Design rules:
- Bounded: per-request timeouts, response size caps, request budgets, a small
  worker pool and a descriptive User-Agent.
- Polite: robots.txt is fetched first and respected for HTML/feed/sitemap
  fetches; sitemaps listed in robots.txt are used.
- No bypassing: login redirects, 401/403/429/451 and bot-challenge pages are
  reported as errors and skipped, never worked around.
- Errors are reported in ``payload["errors"]``; nothing is silently hidden.
- Licence signals are not clearance. Nothing here grants a licence or blocks a
  search because rights are unclear; the user decides.

Public API:
    research(subject, limit=12, timeout=10, inspect_pages=3, env=None)
    resolve_entity(subject, fetcher) -> (entity, sources)
    probe_site(site_url, fetcher, ...) -> {"site", "candidates", "errors"}
    parse_html(html_text, base_url) -> {"title", "links", "feeds", "sitemaps"}
    classify_link(url, text="", same_site=True) -> dict | None
    parse_sitemap(text) -> dict
    parse_feed(text) -> dict
    rank_candidates(candidates, limit) -> list[dict]
    detect_provider(env=None) -> dict | None
    render_markdown(payload, heading_level=2, include_errors=True)
"""
from __future__ import annotations

import argparse
import codecs
import concurrent.futures
import html
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Optional

SCRIPT_DIR = __file__.rsplit(os.sep, 1)[0]
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import embed  # noqa: E402  (local module next to this script)

__version__ = "0.2.1"

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
DEFAULT_UA = (
    f"source-anything/{__version__} "
    "(open-source sourcing skill; official-source research; https://github.com/spaxe-dev/source-anything)"
)

# --------------------------------------------------------------------------
# Limits and budgets
# --------------------------------------------------------------------------

DEFAULT_LIMIT = 12
MAX_LIMIT = 50
DEFAULT_TIMEOUT = 10
DEFAULT_INSPECT_PAGES = 3

HTML_MAX_BYTES = 2_500_000
XML_MAX_BYTES = 2_000_000
ROBOTS_MAX_BYTES = 262_144
JSON_MAX_BYTES = 4_000_000
PROVIDER_MAX_BYTES = 1_500_000

MAX_SITES = 3
MAX_INSPECT_TOTAL = 3
MAX_SITEMAP_DOCS_PER_SITE = 4
MAX_CHILD_SITEMAPS = 3
MAX_SITEMAP_URLS = 5_000
MAX_SITEMAP_INDEX_ENTRIES = 1_000
MAX_FEEDS_PER_SITE = 3
MAX_FEED_ITEMS = 40
MAX_FEED_PAGES = 8
MAX_LINKS_PER_PAGE = 600
MAX_EMBEDDED_PER_PAGE = 10
MAX_CANDIDATES_PER_SITE = 60
MAX_PROVIDER_RESULTS = 5
MAX_PROFILES_PER_SITE = 12
MAX_TEXT_FIELD = 240

HTML_ACCEPT = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"
XML_ACCEPT = "application/xml,text/xml,application/rss+xml,application/atom+xml;q=0.9,*/*;q=0.5"
FEED_ACCEPT = "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.5"

# --------------------------------------------------------------------------
# Keywords for link classification
# --------------------------------------------------------------------------

_KINDS = ("page", "media", "stream", "embed", "document")
_KIND_ORDER = {"media": 0, "stream": 1, "embed": 2, "page": 3, "document": 4}

# phrase -> (weight, category). Phrases are normalised (lowercase, single spaces).
_KEYWORD_TABLE: list[tuple[str, float, str]] = [
    ("press kit", 5.0, "press_kit"),
    ("presskit", 5.0, "press_kit"),
    ("press room", 5.0, "press_kit"),
    ("pressroom", 5.0, "press_kit"),
    ("press office", 5.0, "press_kit"),
    ("media kit", 5.0, "press_kit"),
    ("mediakit", 5.0, "press_kit"),
    ("media center", 5.0, "press_kit"),
    ("media centre", 5.0, "press_kit"),
    ("media room", 5.0, "press_kit"),
    ("newsroom", 5.0, "press_kit"),
    ("news room", 5.0, "press_kit"),
    ("media library", 5.0, "press_kit"),
    ("image library", 5.0, "press_kit"),
    ("asset library", 5.0, "press_kit"),
    ("brand kit", 5.0, "press_kit"),
    ("brand assets", 5.0, "press_kit"),
    ("brand guidelines", 5.0, "press_kit"),
    ("for journalists", 5.0, "press_kit"),
    ("journalist resources", 5.0, "press_kit"),
    ("press", 3.2, "press"),
    ("media", 3.2, "press"),
    ("journalist", 3.2, "press"),
    ("journalists", 3.2, "press"),
    ("communications", 3.0, "press"),
    ("prensa", 3.0, "press"),
    ("presse", 3.0, "press"),
    ("salapresse", 3.0, "press"),
    ("noticias", 2.4, "press"),
    ("video", 3.0, "video"),
    ("videos", 3.0, "video"),
    ("b roll", 3.2, "video"),
    ("broll", 3.2, "video"),
    ("multimedia", 3.0, "video"),
    ("showreel", 3.0, "video"),
    ("keynote", 3.0, "video"),
    ("keynotes", 3.0, "video"),
    ("livestream", 3.0, "video"),
    ("films", 2.8, "video"),
    ("webcast", 2.8, "video"),
    ("webcasts", 2.8, "video"),
    ("youtube", 2.8, "video"),
    ("vimeo", 2.8, "video"),
    ("watch", 2.6, "video"),
    ("film", 2.6, "video"),
    ("reel", 2.6, "video"),
    ("highlights", 2.6, "video"),
    ("clips", 2.6, "video"),
    ("gallery", 3.0, "gallery"),
    ("galleries", 3.0, "gallery"),
    ("photography", 2.8, "gallery"),
    ("photos", 2.8, "gallery"),
    ("photo", 2.8, "gallery"),
    ("imagery", 2.8, "gallery"),
    ("images", 2.8, "gallery"),
    ("image", 2.4, "gallery"),
    ("press photos", 3.0, "gallery"),
    ("downloads", 2.6, "assets"),
    ("download", 2.4, "assets"),
    ("assets", 2.4, "assets"),
    ("logos", 2.4, "assets"),
    ("brand", 2.2, "assets"),
    ("resources", 2.2, "assets"),
    ("toolkit", 2.2, "assets"),
    ("resource", 2.0, "assets"),
    ("logo", 2.0, "assets"),
    ("news", 2.4, "news"),
    ("blog", 2.2, "news"),
    ("announcements", 2.0, "news"),
    ("announcement", 1.8, "news"),
    ("updates", 1.8, "news"),
    ("stories", 1.8, "news"),
    ("insights", 1.6, "news"),
    ("update", 1.6, "news"),
    ("story", 1.6, "news"),
    ("magazine", 1.4, "news"),
    ("latest", 1.2, "news"),
    ("investors", 1.0, "about"),
    ("investor", 1.0, "about"),
    ("company", 1.0, "about"),
    ("events", 1.0, "about"),
    ("about", 0.8, "about"),
    ("event", 0.8, "about"),
]

_NOISE_TABLE: list[tuple[str, float]] = [
    ("wp admin", 6.0),
    ("wp login", 6.0),
    ("log in", 4.0),
    ("login", 4.0),
    ("sign in", 4.0),
    ("signin", 4.0),
    ("sign up", 3.5),
    ("signup", 3.5),
    ("my account", 4.0),
    ("account", 2.5),
    ("register", 3.0),
    ("cart", 4.5),
    ("basket", 4.0),
    ("checkout", 4.5),
    ("privacy policy", 4.5),
    ("privacypolicy", 4.5),
    ("privacy", 4.0),
    ("cookie policy", 4.0),
    ("cookiepolicy", 4.0),
    ("terms of use", 4.5),
    ("terms and conditions", 4.5),
    ("terms", 4.0),
    ("imprint", 4.0),
    ("cookies", 3.5),
    ("cookie", 3.5),
    ("legal", 3.5),
    ("subscribe", 3.0),
    ("subscription", 3.0),
    ("newsletter", 3.0),
    ("search", 2.5),
    ("buy", 2.5),
    ("shop", 2.0),
    ("store", 2.0),
    ("share", 1.5),
    ("contact", 1.8),
    ("admin", 2.0),
]

MIN_LINK_SCORE = 2.0
MAX_LINK_SCORE = 7.0


def _normalize_phrases(text: str) -> str:
    value = urllib.parse.unquote(str(text or "")).lower()
    value = re.sub(r"[\-_/\.]+", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " " + re.sub(r"\s+", " ", value).strip() + " "


def _build_table(rows: list[tuple[str, float, str]]) -> dict[str, tuple[float, str]]:
    table: dict[str, tuple[float, str]] = {}
    for phrase, weight, category in rows:
        norm = _normalize_phrases(phrase).strip()
        if norm and norm not in table:
            table[norm] = (weight, category)
    return table


_KEYWORDS = _build_table(_KEYWORD_TABLE)
_NOISE = {_normalize_phrases(p).strip(): w for p, w in _NOISE_TABLE}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _one_line(text: Any, max_len: int = 0) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def _user_agent() -> str:
    return os.environ.get("SOURCE_ANYTHING_UA") or DEFAULT_UA


_URL_SAFE = ":/?&=#%+;,@[]!$'()*~-._"


def _encode_url(url: str) -> str:
    return urllib.parse.quote((url or "").strip(), safe=_URL_SAFE)


def _is_http_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _extension(path: str) -> str:
    base = (path or "").lower().rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return "." + base.rsplit(".", 1)[-1]


def _is_html_type(content_type: str) -> bool:
    ctype = (content_type or "").lower().split(";")[0].strip()
    return ctype in ("text/html", "application/xhtml+xml")


def _is_textual_type(content_type: str) -> bool:
    ctype = (content_type or "").lower().split(";")[0].strip()
    return ctype.startswith("text/") or ctype in (
        "application/xml",
        "application/json",
        "application/rss+xml",
        "application/atom+xml",
        "application/xhtml+xml",
    ) or ctype.endswith("+xml") or ctype.endswith("+json")


def _truncate(text: str, limit: int = MAX_TEXT_FIELD) -> str:
    value = _one_line(text)
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value


_PLATFORM_LABELS = {
    "youtube": "YouTube", "vimeo": "Vimeo", "dailymotion": "Dailymotion", "twitch": "Twitch",
    "x": "X", "instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok",
    "linkedin": "LinkedIn", "threads": "Threads",
}


def _platform_label(platform: str) -> str:
    return _PLATFORM_LABELS.get(str(platform or "").lower(), str(platform or "profile"))


def _title_from_url(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    path = urllib.parse.unquote(parts.path or "").strip("/")
    if path:
        last = path.rsplit("/", 1)[-1]
        last = re.sub(
            r"\.(?:html?|php|aspx?|mp4|webm|mov|m4v|ogv|m3u8|mpd|mp3|m4a|wav|jpe?g|png|webp|gif|pdf|zip|docx?|pptx?|xlsx?)$",
            "", last, flags=re.I,
        )
        last = re.sub(r"[-_]+", " ", last).strip()
        if last:
            return _one_line(last, 140)
    return (parts.hostname or url)[:140]


# --------------------------------------------------------------------------
# URL canonicalisation and site matching
# --------------------------------------------------------------------------

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "utm_name", "utm_reader", "utm_social", "gclid", "fbclid", "igshid", "mc_cid",
    "mc_eid", "msclkid", "yclid", "ref_src", "ref_url", "_ga", "_gl", "spm",
}

_MULTI_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk",
    "co.jp", "ne.jp", "or.jp", "go.jp", "ac.jp",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.nz", "net.nz", "org.nz", "govt.nz",
    "co.in", "net.in", "org.in", "gov.in", "ac.in", "nic.in",
    "com.br", "net.br", "org.br", "gov.br",
    "com.mx", "org.mx", "gob.mx",
    "com.ar", "com.sg", "com.tr", "gov.tr", "com.hk", "com.tw", "co.za",
    "co.kr", "or.kr", "go.kr", "com.cn", "gov.cn", "com.my", "co.id", "go.id",
    "com.ph", "com.vn", "com.pk", "co.il", "com.ua", "com.pl", "co.th",
    "gc.ca", "gov.ca", "europa.eu", "ac.nz",
}


def canonical_url(url: str, base: Optional[str] = None) -> Optional[str]:
    """Resolve and normalise an http(s) URL; drop fragments and tracking params."""
    raw = html.unescape(str(url or "")).strip()
    if not raw:
        return None
    if base:
        try:
            raw = urllib.parse.urljoin(base, raw)
        except ValueError:
            return None
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if parts.username or parts.password:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if ":" in host:  # IPv6 literal
        netloc = f"[{host}]"
    else:
        netloc = host
    if port and not ((parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443)):
        netloc += f":{port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    try:
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        query_pairs = []
    kept = [(k, v) for k, v in query_pairs if k.lower() not in _TRACKING_PARAMS]
    query = urllib.parse.urlencode(kept, doseq=True)
    url = urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))
    return _encode_url(url)


def _dedupe_key(url: str) -> str:
    """Key that merges http/https, www/non-www and trailing-slash variants."""
    canon = canonical_url(url) or str(url or "")
    try:
        parts = urllib.parse.urlsplit(canon)
    except ValueError:
        return canon
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parts.path or "/").rstrip("/") or "/"
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


def site_key(host: str) -> str:
    """Return the registrable site key for a hostname (best effort, no PSL)."""
    value = (host or "").lower().strip().strip(".")
    if value.startswith("www."):
        value = value[4:]
    if not value:
        return ""
    parts = [part for part in value.split(".") if part]
    if len(parts) >= 3 and ".".join(parts[-2:]) in _MULTI_PART_TLDS:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return value


def _same_site(url: str, domain_key: str) -> bool:
    if not domain_key:
        return False
    return site_key(_host(url)) == domain_key


# --------------------------------------------------------------------------
# HTTP transport
# --------------------------------------------------------------------------

class FetchError(RuntimeError):
    """A failed or refused HTTP request (status carries the HTTP code if any)."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


_CHALLENGE_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "cf-browser-verification",
    "challenge-platform",
    "cf-chl-",
    "ddos-guard",
    "captcha-delivery.com",
    "verify you are human",
)

_LOGIN_PATH_RE = re.compile(
    r"/(?:login|log-in|signin|sign-in|signon|sso|wp-login\.php|auth)(?:[/?.]|$)", re.I
)


def _looks_like_challenge(final_url: str, text: str) -> bool:
    sample = (text or "")[:30000].lower()
    return any(marker in sample for marker in _CHALLENGE_MARKERS)


def _looks_like_login_url(final_url: str) -> bool:
    try:
        path = urllib.parse.urlsplit(final_url or "").path or ""
    except ValueError:
        return False
    return bool(_LOGIN_PATH_RE.search(path))


def _http_request(
    url: str,
    *,
    method: str = "GET",
    data: Any = None,
    headers: Optional[dict] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = HTML_MAX_BYTES,
    truncate: bool = False,
) -> dict:
    """Perform one bounded HTTP request and return a normalised dict.

    Returns ``{"status", "final_url", "content_type", "text", "bytes", "truncated"}``.
    Raises :class:`FetchError` on HTTP, network, timeout, size or decompression
    errors. Never retries blocked requests and never attempts to solve a
    challenge.
    """
    url = _encode_url(url)
    if not _is_http_url(url):
        raise FetchError(f"not an http(s) URL: {url!r}")
    hdrs = {
        "User-Agent": _user_agent(),
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.8",
    }
    if headers:
        for key, value in headers.items():
            if value is not None:
                hdrs[str(key)] = str(value)
    body: Optional[bytes] = None
    if data is not None:
        if isinstance(data, (dict, list)):
            body = json.dumps(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = data
    request = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()
            status = getattr(response, "status", 200) or 200
            ctype = (response.headers.get_content_type() or "").lower()
            charset = response.headers.get_content_charset()
            encoding = (response.headers.get("Content-Encoding") or "").lower()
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
        raise FetchError(f"{detail} ({url})", status=code) from None
    except (socket.timeout, TimeoutError) as exc:
        raise FetchError(f"request timed out after {timeout}s ({url})") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise FetchError(f"request timed out after {timeout}s ({url})") from exc
        raise FetchError(f"network error ({url}): {reason}") from exc
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"request failed ({url}): {type(exc).__name__}: {exc}") from exc

    wire_truncated = len(raw) > max_bytes
    if raw[:2] == b"\x1f\x8b" or encoding == "gzip":
        try:
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = decompressor.decompress(raw, max_bytes + 1)
        except zlib.error as exc:
            raise FetchError(f"could not decompress gzip response ({url}): {exc}") from exc
    truncated = wire_truncated or len(raw) > max_bytes
    if truncated:
        if not truncate:
            raise FetchError(f"response is larger than {max_bytes} bytes ({url})")
        raw = raw[:max_bytes]
    try:
        if charset:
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
        "content_type": ctype,
        "text": text,
        "bytes": len(raw),
        "truncated": truncated,
    }


class Fetcher:
    """Bounded HTTP client with request/byte accounting and challenge checks."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT, transport: Optional[Callable[..., dict]] = None):
        self.timeout = timeout
        self._transport = transport or _http_request
        self._lock = threading.Lock()
        self.http_requests = 0
        self.bytes_read = 0

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: Any = None,
        headers: Optional[dict] = None,
        timeout: Optional[float] = None,
        max_bytes: int = HTML_MAX_BYTES,
        truncate: bool = False,
        accept: Optional[str] = None,
    ) -> dict:
        if not _is_http_url(url):
            raise FetchError(f"not an http(s) URL: {url!r}")
        hdrs = dict(headers or {})
        if accept:
            hdrs.setdefault("Accept", accept)
        with self._lock:
            self.http_requests += 1
        try:
            response = self._transport(
                url,
                method=method,
                data=data,
                headers=hdrs,
                timeout=timeout or self.timeout,
                max_bytes=max_bytes,
                truncate=truncate,
            )
        except FetchError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise FetchError(f"request failed ({url}): {type(exc).__name__}: {exc}") from exc
        if not isinstance(response, dict):
            raise FetchError(f"invalid response object for {url}")
        response = dict(response)
        response.setdefault("status", 200)
        response.setdefault("final_url", url)
        response.setdefault("content_type", "")
        response.setdefault("text", "")
        response.setdefault("truncated", False)
        response.setdefault("bytes", len(str(response.get("text") or "").encode("utf-8", errors="replace")))
        with self._lock:
            self.bytes_read += int(response.get("bytes") or 0)
        final_url = response.get("final_url") or url
        ctype = str(response.get("content_type") or "").lower()
        text = str(response.get("text") or "")
        if _is_html_type(ctype):
            if _looks_like_challenge(final_url, text):
                raise FetchError(
                    f"bot challenge page at {final_url}; skipped (Source Anything never bypasses challenges)"
                )
            if _looks_like_login_url(final_url):
                raise FetchError(f"redirected to a login page ({final_url}); skipped (never bypassed)")
        return response

    def get_json(
        self,
        url: str,
        *,
        headers: Optional[dict] = None,
        timeout: Optional[float] = None,
        max_bytes: int = JSON_MAX_BYTES,
    ) -> Any:
        response = self.request(
            url, headers=headers, timeout=timeout, max_bytes=max_bytes, accept="application/json"
        )
        try:
            return json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"invalid JSON from {_host(url)}: {str(exc)[:120]}") from exc


# --------------------------------------------------------------------------
# HTML link extraction
# --------------------------------------------------------------------------

class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self._in_title = False
        self.og_title: Optional[str] = None
        self.base_href: Optional[str] = None
        self.links: list[dict] = []
        self.feed_links: list[str] = []
        self.sitemap_links: list[str] = []
        self._anchor: Optional[dict] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        a = {key.lower(): (value or "") for key, value in attrs}
        if tag == "base":
            if not self.base_href and a.get("href"):
                self.base_href = a["href"].strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key == "og:title" and not self.og_title and a.get("content"):
                self.og_title = a["content"].strip()
        elif tag == "link":
            href = (a.get("href") or "").strip()
            if not href:
                return
            rel = (a.get("rel") or "").lower().split()
            typ = (a.get("type") or "").lower()
            if ("alternate" in rel and any(k in typ for k in ("rss", "atom", "feed"))) or "feed" in rel or "rss" in typ or "atom" in typ:
                self.feed_links.append(href)
            elif "sitemap" in rel:
                self.sitemap_links.append(href)
        elif tag == "a":
            if self._anchor is not None:
                self._flush_anchor()
            self._anchor = {
                "href": (a.get("href") or "").strip(),
                "title": (a.get("title") or "").strip(),
                "type": (a.get("type") or "").strip().lower(),
                "rel": (a.get("rel") or "").lower(),
                "text_parts": [],
            }
        elif tag == "img" and self._anchor is not None:
            alt = (a.get("alt") or a.get("title") or "").strip()
            if alt and len(self._anchor["text_parts"]) < 12:
                self._anchor["text_parts"].append(alt)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag == "a" and self._anchor is not None:
            self._flush_anchor()

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._anchor is not None and len(self._anchor["text_parts"]) < 20:
            self._anchor["text_parts"].append(data)

    def flush(self) -> None:
        if self._anchor is not None:
            self._flush_anchor()

    def _flush_anchor(self) -> None:
        anchor = self._anchor
        self._anchor = None
        if not anchor or not anchor.get("href"):
            return
        text = _one_line(" ".join(anchor.get("text_parts") or []) or anchor.get("title") or "", 200)
        href = anchor["href"]
        if href.startswith("#"):
            return
        entry = {"href": href, "text": text, "type": anchor.get("type") or "", "rel": anchor.get("rel") or ""}
        self.links.append(entry)
        if anchor.get("type") in ("application/rss+xml", "application/atom+xml", "application/feed+json") or "feed" in (
            anchor.get("rel") or ""
        ).split() or "rss" in (anchor.get("type") or "") or "atom" in (anchor.get("type") or ""):
            self.feed_links.append(href)


_FEED_LEAF_NAMES = {
    "feed", "feeds", "rss", "rss2", "atom", "rss.xml", "atom.xml", "feed.xml",
    "rss2.xml", "index.xml", "comments/feed",
}


def _looks_like_feed_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    path = (parts.path or "").lower()
    query = (parts.query or "").lower()
    if "feed=" in query or "format=rss" in query or "format=atom" in query:
        return True
    if path.endswith((".rss", ".atom")):
        return True
    stripped = path.rstrip("/")
    last = stripped.rsplit("/", 1)[-1] if stripped else ""
    if last in _FEED_LEAF_NAMES:
        return True
    if stripped.endswith("/feed") or stripped.endswith("/feeds"):
        return True
    return False


def _looks_like_sitemap_url(url: str) -> bool:
    try:
        path = (urllib.parse.urlsplit(url or "").path or "").lower()
    except ValueError:
        return False
    return "sitemap" in path and (path.endswith(".xml") or path.endswith(".xml.gz"))


def parse_html(html_text: str, base_url: str, max_links: int = MAX_LINKS_PER_PAGE) -> dict:
    """Extract title, resolved links, feed links and sitemap links from HTML."""
    parser = _LinkParser()
    try:
        parser.feed(html_text or "")
        parser.close()
        parser.flush()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield what was parsed
        pass
    base = base_url
    if parser.base_href:
        candidate = canonical_url(parser.base_href, base_url)
        if candidate:
            base = candidate
    title = _one_line("".join(parser.title_parts) or parser.og_title or "", 200)
    links: list[dict] = []
    seen: set[str] = set()
    for raw in parser.links:
        resolved = canonical_url(raw["href"], base)
        if not resolved or resolved in seen:
            continue
        seen.add(resolved)
        links.append({"url": resolved, "text": raw["text"], "type": raw["type"], "rel": raw["rel"]})
        if len(links) >= max_links:
            break
    feeds: list[str] = []
    for href in parser.feed_links:
        resolved = canonical_url(href, base)
        if resolved and resolved not in feeds:
            feeds.append(resolved)
    for link in parser.links:
        if _looks_like_feed_url(link["href"]):
            resolved = canonical_url(link["href"], base)
            if resolved and resolved not in feeds and _looks_like_feed_url(resolved):
                feeds.append(resolved)
    sitemaps: list[str] = []
    for href in parser.sitemap_links:
        resolved = canonical_url(href, base)
        if resolved and resolved not in sitemaps:
            sitemaps.append(resolved)
    return {"title": title or None, "base": base, "links": links, "feeds": feeds[:10], "sitemaps": sitemaps[:5]}


# --------------------------------------------------------------------------
# Link classification and scoring
# --------------------------------------------------------------------------

_VIDEO_EXTS = (".mp4", ".webm", ".mov", ".m4v", ".ogv", ".mkv", ".avi")
_STREAM_EXTS = (".m3u8", ".mpd")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".tif", ".tiff", ".bmp")
_AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".oga")
_DOC_EXTS = (".pdf", ".zip", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".key", ".rar")
_SKIP_EXTS = (
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".atom", ".ico", ".svg", ".woff",
    ".woff2", ".ttf", ".eot", ".map", ".txt", ".php", ".asp", ".aspx", ".jsp", ".gz",
)

_ICON_LIKE_PARTS = (
    "favicon", "sprite", "spacer", "placeholder", "pixel", "tracking", "avatar",
    "1x1", "blank", "loader", "spinner", "badge", "icon", "logo",
)
_RESIZED_IMAGE_RE = re.compile(r"-\d{2,4}x\d{2,4}$")

_MEDIA_URL_RE = re.compile(
    r"""https?://[^\s"'<>\\]+?\.(?:mp4|webm|mov|m4v|ogv|m3u8|mpd|mp3|m4a|wav)(?:\?[^\s"'<>\\]*)?
        (?=$|["'\s<>\\,;)])""",
    re.IGNORECASE | re.VERBOSE,
)


def _keyword_score(url: str, text: str = "") -> dict:
    """Score a URL/anchor pair against the press/media/video keyword table."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        parts = None
    url_text = ""
    if parts is not None:
        url_text = urllib.parse.unquote(parts.path or "")
        url_text = url_text.replace("/", " ")
    slug_norm = _normalize_phrases(url_text)
    text_norm = _normalize_phrases(text)
    matched: list[dict] = []
    for phrase, (weight, category) in _KEYWORDS.items():
        in_url = f" {phrase} " in slug_norm
        in_text = f" {phrase} " in text_norm
        if in_url or in_text:
            bonus = 0.3 if (in_url and in_text) else 0.0
            matched.append({"phrase": phrase, "weight": weight, "category": category, "score": weight + bonus})
    score = sum(item["score"] for item in matched)
    noise = 0.0
    for phrase, weight in _NOISE.items():
        if f" {phrase} " in slug_norm or f" {phrase} " in text_norm:
            noise += weight
    matched.sort(key=lambda item: item["score"], reverse=True)
    category = matched[0]["category"] if matched else None
    score = round(max(0.0, min(MAX_LINK_SCORE, score - noise)), 2)
    return {"score": score, "category": category, "keywords": [item["phrase"] for item in matched[:4]]}


def _is_video_platform_host(host: str) -> bool:
    host = (host or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host in (
        "youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com",
        "vimeo.com", "player.vimeo.com", "dailymotion.com", "dai.ly", "twitch.tv",
    ) or host.endswith((".youtube.com", ".vimeo.com", ".dailymotion.com"))


def _is_icon_like(filename: str) -> bool:
    lower = (filename or "").lower()
    stem = lower.rsplit(".", 1)[0] if "." in lower else lower
    if any(part in stem for part in _ICON_LIKE_PARTS):
        return True
    return bool(_RESIZED_IMAGE_RE.search(stem))


def _video_platform_platform(host: str) -> str:
    host = (host or "").lower()
    if "youtu" in host:
        return "youtube"
    if "vimeo" in host:
        return "vimeo"
    if "dailymotion" in host or host == "dai.ly":
        return "dailymotion"
    if "twitch" in host:
        return "twitch"
    return "video"


def _classify_video_platform(url: str, text: str) -> Optional[dict]:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    query = urllib.parse.parse_qs(parts.query)
    platform = _video_platform_platform(host)
    kw = _keyword_score(url, text)
    single = False
    is_channel = False
    playlist = False

    if platform == "youtube":
        stripped = path.strip("/")
        segments = [seg for seg in stripped.split("/") if seg]
        if host.endswith("youtu.be"):
            single = bool(segments)
        elif path == "/watch":
            single = bool(query.get("v"))
        elif segments and segments[0] in ("shorts", "embed", "live", "v") and len(segments) >= 2:
            single = True
        elif segments and segments[0] == "playlist":
            playlist = True
        elif segments and segments[0] in ("@", "channel", "user", "c", "results", "feed", "hashtag"):
            is_channel = True
        else:
            is_channel = not segments or segments[0].startswith("@") or len(segments) == 1
        note_channel = "YouTube channel/profile link (open in browser; not auto-downloaded)"
        note_playlist = "YouTube playlist link (open in browser, or pass one video URL; not auto-downloaded)"
    elif platform == "vimeo":
        segments = [seg for seg in path.strip("/").split("/") if seg]
        if segments and segments[0].isdigit():
            single = True
        elif segments and segments[0] in ("channels", "groups", "showcase", "ondemand") and len(segments) >= 3 and segments[2].isdigit():
            single = True
        else:
            is_channel = True
        note_channel = "Vimeo channel/profile link (open in browser; not auto-downloaded)"
        note_playlist = note_channel
    elif platform == "dailymotion":
        segments = [seg for seg in path.strip("/").split("/") if seg]
        if host == "dai.ly" and segments:
            single = True
        elif "video" in segments and len(segments) >= 2:
            single = True
        else:
            is_channel = True
        note_channel = "Dailymotion channel link (open in browser; not auto-downloaded)"
        note_playlist = note_channel
    else:  # twitch
        segments = [seg for seg in path.strip("/").split("/") if seg]
        if segments and segments[0] in ("videos", "clip") and len(segments) >= 2:
            single = True
        else:
            is_channel = True
        note_channel = "Twitch channel link (open in browser; not auto-downloaded)"
        note_playlist = note_channel

    if single:
        score = round(min(MAX_LINK_SCORE, 4.4 + min(kw["score"], 2.0)), 2)
        return {
            "kind": "embed", "category": "video", "score": score, "keywords": kw["keywords"],
            "downloadable": True, "download_mode": "auto", "media_kind": "video", "note": None,
        }
    if playlist:
        return {
            "kind": "embed", "category": "video", "score": 3.4, "keywords": kw["keywords"],
            "downloadable": False, "download_mode": None, "media_kind": "video", "note": note_playlist,
        }
    if is_channel:
        return {
            "kind": "embed", "category": "video", "score": 3.0, "keywords": kw["keywords"],
            "downloadable": False, "download_mode": None, "media_kind": "video", "note": note_channel,
        }
    return None


def _classify_media_extension(url: str, text: str, ext: str, kw: dict) -> dict:
    parts = urllib.parse.urlsplit(url)
    filename = (parts.path or "").rsplit("/", 1)[-1]
    keywords = kw["keywords"]
    if ext in _STREAM_EXTS:
        base_score = 4.6
        return {
            "kind": "stream", "category": "video", "score": round(min(MAX_LINK_SCORE, base_score + kw["score"]), 2),
            "keywords": keywords, "downloadable": True, "download_mode": "auto", "media_kind": "video", "note": None,
        }
    if ext in _VIDEO_EXTS:
        base_score = 4.6
        return {
            "kind": "media", "category": "video", "score": round(min(MAX_LINK_SCORE, base_score + kw["score"]), 2),
            "keywords": keywords, "downloadable": True, "download_mode": "auto", "media_kind": "video", "note": None,
        }
    if ext in _IMAGE_EXTS:
        base_score = 3.6
        return {
            "kind": "media", "category": kw["category"] if kw["category"] in ("press", "press_kit", "gallery") else "image",
            "score": round(min(MAX_LINK_SCORE, base_score + kw["score"]), 2), "keywords": keywords,
            "downloadable": True, "download_mode": "auto", "media_kind": "image", "note": None,
        }
    if ext in _AUDIO_EXTS:
        base_score = 3.2
        return {
            "kind": "media", "category": "audio", "score": round(min(MAX_LINK_SCORE, base_score + kw["score"]), 2),
            "keywords": keywords, "downloadable": True, "download_mode": "auto", "media_kind": "audio", "note": None,
        }
    # documents (PDF press kits, zip asset packs)
    base_score = 4.2
    return {
        "kind": "document", "category": "document", "score": round(min(MAX_LINK_SCORE, base_score + kw["score"]), 2),
        "keywords": keywords, "downloadable": False, "download_mode": None, "media_kind": "document",
        "note": "document/archive file — open or download manually; not fetched by find --download",
    }


def classify_link(url: str, text: str = "", *, same_site: bool = True) -> Optional[dict]:
    """Classify a discovered link as a media source candidate.

    Returns ``None`` when the link is not useful (navigation noise, low
    keyword score, external non-video page, icon-sized image, ...). The result
    contains ``kind`` (page/media/stream/embed/document), ``category``,
    ``score``, ``keywords``, ``downloadable``, ``download_mode``,
    ``media_kind`` and ``note``.
    """
    canon = canonical_url(url)
    if not canon:
        return None
    parts = urllib.parse.urlsplit(canon)
    host = (parts.hostname or "").lower()
    path = (parts.path or "").lower()
    if _is_video_platform_host(host):
        return _classify_video_platform(canon, text)
    if not same_site:
        return None
    ext = _extension(path)
    if ext in _SKIP_EXTS:
        return None
    filename = path.rsplit("/", 1)[-1]
    kw = _keyword_score(canon, text)
    if ext in _VIDEO_EXTS or ext in _STREAM_EXTS or ext in _AUDIO_EXTS:
        return _classify_media_extension(canon, text, ext, kw)
    if ext in _DOC_EXTS:
        if kw["score"] <= 0:
            return None
        return _classify_media_extension(canon, text, ext, kw)
    if ext in _IMAGE_EXTS:
        if _is_icon_like(filename):
            return None
        return _classify_media_extension(canon, text, ext, kw)
    if kw["score"] < MIN_LINK_SCORE:
        return None
    return {
        "kind": "page", "category": kw["category"] or "page", "score": kw["score"], "keywords": kw["keywords"],
        "downloadable": True, "download_mode": "embedded", "media_kind": None, "note": None,
    }


def _fallback_title(url: str, kind: str = "page") -> str:
    host = _host(url)
    if _is_video_platform_host(host):
        platform = _video_platform_platform(host)
        pretty = _platform_label(platform)
        parts = urllib.parse.urlsplit(url)
        segments = [seg for seg in (parts.path or "").strip("/").split("/") if seg]
        if platform == "youtube":
            if len(segments) >= 2 and segments[0] in ("channel", "user", "c"):
                return f"{pretty} channel ({urllib.parse.unquote(segments[1])})"
            if segments and segments[0].startswith("@"):
                return f"{pretty} channel ({urllib.parse.unquote(segments[0])})"
            if segments and segments[0] == "playlist":
                return f"{pretty} playlist"
            return f"{pretty} video"
        if platform == "vimeo" and segments and segments[0].isdigit():
            return f"{pretty} video"
        if platform == "dailymotion" and "video" in segments:
            return f"{pretty} video"
        return f"{pretty} channel/profile"
    return _title_from_url(url)


def _confidence(base: float, score: float) -> float:
    return round(max(0.05, min(0.95, base + 0.06 * min(max(float(score or 0.0), 0.0), 5.0))), 2)


def _make_candidate(
    url: str,
    cls: dict,
    *,
    title: str,
    confidence: float,
    reason: str,
    found_on: Optional[str],
    source_type: str,
    official: bool,
    license_url: Optional[str] = None,
) -> dict:
    item = {
        "kind": cls.get("kind") or "page",
        "category": cls.get("category") or "page",
        "title": _truncate(title or _fallback_title(url, str(cls.get("kind") or "page")), 160),
        "url": url,
        "confidence": round(float(confidence), 2),
        "score": round(float(cls.get("score") or 0.0), 2),
        "reason": _truncate(reason, 240),
        "found_on": found_on,
        "source_type": source_type,
        "official": bool(official),
        "downloadable": bool(cls.get("downloadable", True)),
        "download_mode": cls.get("download_mode"),
        "media_kind": cls.get("media_kind"),
        "license_url": license_url,
        "note": cls.get("note"),
    }
    if cls.get("keywords"):
        item["keywords"] = list(cls["keywords"])[:4]
    return item


# --------------------------------------------------------------------------
# Social/video profile recognition (for official sources)
# --------------------------------------------------------------------------

_PROFILE_SKIP = {
    "instagram": {"p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct", "developer", "about"},
    "x": {"intent", "share", "home", "search", "hashtag", "i", "explore", "settings", "login", "signup", "tos", "privacy"},
    "facebook": {"sharer", "sharer.php", "dialog", "plugins", "tr", "share", "login", "help", "policies", "policy.php", "watch", "videos", "reel", "groups", "events", "pages", "marketplace", "gaming"},
    "tiktok": {"video", "discover", "foryou", "tag", "music", "live"},
    "linkedin": {"shareArticle", "sharing", "feed", "jobs", "login", "signup"},
    "threads": {"t", "post"},
    "vimeo": {"channels", "groups", "showcase", "ondemand", "watch", "search", "features"},
    "twitch": {"videos", "directory", "search", "settings", "login", "signup"},
    "youtube": {"watch", "embed", "shorts", "results", "feed", "playlist", "hashtag", "about", "t", "redirect"},
}


def profile_from_url(url: str) -> Optional[dict]:
    """Recognise an official social/video profile URL; return platform+handle."""
    canon = canonical_url(url)
    if not canon:
        return None
    parts = urllib.parse.urlsplit(canon)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    segments = [seg for seg in (parts.path or "").strip("/").split("/") if seg]
    if not segments:
        return None
    first = urllib.parse.unquote(segments[0])
    first_lower = first.lower()

    if host == "youtube.com" or host.endswith(".youtube.com"):
        if first_lower in ("channel", "user", "c") and len(segments) >= 2:
            return {"platform": "youtube", "handle": segments[1], "url": f"https://www.youtube.com/{first_lower}/{segments[1]}"}
        if first.startswith("@") and len(first) > 1:
            return {"platform": "youtube", "handle": first, "url": f"https://www.youtube.com/{first}"}
        return None
    if host in ("youtu.be", "youtube-nocookie.com"):
        return None
    if host == "instagram.com" or host.endswith(".instagram.com"):
        if first_lower in _PROFILE_SKIP["instagram"]:
            return None
        return {"platform": "instagram", "handle": first, "url": f"https://www.instagram.com/{first}/"}
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        if first_lower in _PROFILE_SKIP["x"]:
            return None
        return {"platform": "x", "handle": first, "url": f"https://x.com/{first}"}
    if host in ("facebook.com", "fb.com", "m.facebook.com"):
        if first_lower in _PROFILE_SKIP["facebook"] or first_lower.endswith(".php"):
            return None
        if first_lower == "profile.php":
            return None
        return {"platform": "facebook", "handle": first, "url": f"https://www.facebook.com/{first}/"}
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        if first_lower in _PROFILE_SKIP["tiktok"]:
            return None
        handle = first if first.startswith("@") else "@" + first
        return {"platform": "tiktok", "handle": handle, "url": f"https://www.tiktok.com/{handle}"}
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if first_lower in ("in", "company", "school", "showcase") and len(segments) >= 2:
            slug = urllib.parse.unquote(segments[1])
            return {"platform": "linkedin", "handle": f"{first_lower}/{slug}", "url": f"https://www.linkedin.com/{first_lower}/{slug}"}
        return None
    if host in ("threads.com", "threads.net") or host.endswith(".threads.com"):
        if first.startswith("@") and len(first) > 1 and first_lower not in _PROFILE_SKIP["threads"]:
            return {"platform": "threads", "handle": first, "url": f"https://www.threads.com/{first}"}
        return None
    if host == "vimeo.com" or host.endswith(".vimeo.com"):
        if host == "vimeo.com" and first_lower not in _PROFILE_SKIP["vimeo"] and not first.isdigit():
            return {"platform": "vimeo", "handle": first, "url": f"https://vimeo.com/{first}"}
        return None
    if host == "twitch.tv" or host.endswith(".twitch.tv"):
        if first_lower in _PROFILE_SKIP["twitch"]:
            return None
        return {"platform": "twitch", "handle": first, "url": f"https://www.twitch.tv/{first}"}
    if host == "dailymotion.com" or host.endswith(".dailymotion.com"):
        if first_lower not in ("video", "playlist", "search", "channel") and len(segments) == 1:
            return {"platform": "dailymotion", "handle": first, "url": f"https://www.dailymotion.com/{first}"}
        return None
    return None


# --------------------------------------------------------------------------
# Sitemaps and feeds
# --------------------------------------------------------------------------

def _localname(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _xml_root(text: str) -> ET.Element:
    if not text or not text.strip():
        raise ValueError("empty XML document")
    cleaned = text.lstrip("\ufeff \t\r\n")
    start = cleaned.find("<")
    if start > 0:
        cleaned = cleaned[start:]
    if re.search(r"<!ENTITY", cleaned[:100000], re.IGNORECASE):
        raise ValueError("XML entity declarations are not supported")
    # ElementTree rejects str input with an encoding declaration; normalise to UTF-8 bytes.
    cleaned = re.sub(r"""(<\?xml[^>]*?)\s+encoding\s*=\s*["'][^"']+["']""", r"\1", cleaned, count=1)
    try:
        return ET.fromstring(cleaned.encode("utf-8"))
    except ET.ParseError as exc:
        raise ValueError(f"invalid XML: {exc}") from exc


def _child_text(element: ET.Element, *names: str) -> Optional[str]:
    wanted = {name.lower() for name in names}
    for child in list(element):
        if _localname(child.tag) in wanted:
            text = _one_line(child.text or "")
            if text:
                return text
    return None


def _attr(element: ET.Element, name: str) -> str:
    for key, value in element.attrib.items():
        if _localname(key) == name.lower():
            return str(value or "").strip()
    return ""


def _parse_urlset_entries(root: ET.Element) -> list[dict]:
    entries: list[dict] = []
    for child in list(root):
        if _localname(child.tag) != "url":
            continue
        loc = _child_text(child, "loc")
        if not loc:
            continue
        title = _child_text(child, "title")
        for sub in list(child):
            local = _localname(sub.tag)
            if local in ("news", "video", "image"):
                for inner in sub.iter():
                    if _localname(inner.tag) == "title" and _one_line(inner.text or ""):
                        title = _one_line(inner.text)
                        break
            if title:
                break
        entries.append({"loc": loc, "lastmod": _child_text(child, "lastmod"), "title": title})
        if len(entries) >= MAX_SITEMAP_URLS:
            break
    return entries


def parse_sitemap(text: str) -> dict:
    """Parse an XML sitemap (urlset or sitemapindex) or a plain-text URL list.

    Returns ``{"type": "urlset" | "sitemapindex", "urls": [...], "sitemaps": [...]}``.
    Raises ``ValueError`` when the document is not a sitemap.
    """
    if not text or not text.strip():
        raise ValueError("empty sitemap document")
    try:
        root = _xml_root(text)
    except ValueError as exc:
        lines = [
            line.strip() for line in text.splitlines()
            if line.strip().lower().startswith(("http://", "https://"))
        ]
        if lines and "<!ENTITY" not in text[:100000]:
            return {
                "type": "urlset",
                "urls": [{"loc": line, "lastmod": None, "title": None} for line in lines[:MAX_SITEMAP_URLS]],
                "sitemaps": [],
            }
        raise ValueError(f"not a sitemap: {exc}") from None
    name = _localname(root.tag)
    if name == "sitemapindex":
        sitemaps: list[dict] = []
        for child in list(root):
            if _localname(child.tag) != "sitemap":
                continue
            loc = _child_text(child, "loc")
            if not loc:
                continue
            sitemaps.append({"loc": loc, "lastmod": _child_text(child, "lastmod")})
            if len(sitemaps) >= MAX_SITEMAP_INDEX_ENTRIES:
                break
        return {"type": "sitemapindex", "urls": [], "sitemaps": sitemaps}
    if name == "urlset":
        return {"type": "urlset", "urls": _parse_urlset_entries(root), "sitemaps": []}
    raise ValueError(f"not a sitemap (root element <{name}>)")


def _feed_media(element: ET.Element) -> list[dict]:
    media: list[dict] = []
    seen: set[str] = set()
    for node in element.iter():
        local = _localname(node.tag)
        url = ""
        mtype = ""
        if local == "enclosure":
            url = _attr(node, "url")
            mtype = _attr(node, "type")
        elif local == "link" and _attr(node, "rel").lower() == "enclosure":
            url = _attr(node, "href")
            mtype = _attr(node, "type")
        elif local == "content":
            url = _attr(node, "url")
            mtype = _attr(node, "type")
        elif local == "thumbnail":
            continue
        if not url or url in seen:
            continue
        seen.add(url)
        media.append({"url": url, "type": mtype})
        if len(media) >= 4:
            break
    return media


def _feed_items(root: ET.Element) -> list[ET.Element]:
    items = [node for node in root.iter() if _localname(node.tag) in ("item", "entry")]
    return items[:MAX_FEED_ITEMS]


def parse_feed(text: str) -> dict:
    """Parse an RSS 2.0/1.0 or Atom feed.

    Returns ``{"type": "rss" | "atom", "title": str | None, "items": [...]}``
    where each item has ``title``, ``url``, ``date``, ``media`` (enclosures)
    and ``content`` (plain text/HTML snippet, bounded).
    """
    root = _xml_root(text)
    name = _localname(root.tag)
    if name == "rss":
        kind = "rss"
    elif name == "rdf":
        kind = "rss"
    elif name == "feed":
        kind = "atom"
    elif name in ("html", "urlset", "sitemapindex"):
        raise ValueError(f"not an RSS/Atom feed (root element <{name}>)")
    else:
        raise ValueError(f"not an RSS/Atom feed (root element <{name}>)")

    feed_title = None
    if kind == "atom":
        for child in list(root):
            if _localname(child.tag) == "title":
                feed_title = _one_line(child.text or "")
                break
    else:
        for channel in root.iter():
            if _localname(channel.tag) == "channel":
                for child in list(channel):
                    if _localname(child.tag) == "title":
                        feed_title = _one_line(child.text or "")
                        break
                break

    items: list[dict] = []
    for node in _feed_items(root):
        title = _child_text(node, "title") or ""
        link = ""
        for child in list(node):
            if _localname(child.tag) != "link":
                continue
            rel = _attr(child, "rel").lower()
            href = _attr(child, "href")
            text_value = _one_line(child.text or "")
            if href and (rel in ("", "alternate")):
                link = href
                break
            if text_value and not href:
                link = text_value
        if not link:
            guid = _child_text(node, "guid", "id")
            if guid and guid.lower().startswith(("http://", "https://")):
                link = guid
        media = _feed_media(node)
        content_parts: list[str] = []
        for child in list(node):
            local = _localname(child.tag)
            if local in ("encoded", "description", "summary", "content"):
                if local == "content" and _attr(child, "url"):
                    continue
                if child.text:
                    content_parts.append(child.text)
        content = " ".join(content_parts)
        content = html.unescape(re.sub(r"\s+", " ", content)).strip()[:20000]
        date = _child_text(node, "pubdate", "published", "updated", "date", "modified")
        items.append({"title": title[:300], "url": link[:1000], "date": date, "media": media, "content": content})
        if len(items) >= MAX_FEED_ITEMS:
            break
    return {"type": kind, "title": feed_title, "items": items}


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------

def parse_robots(text: str) -> dict:
    """Parse Sitemap lines and the ``User-agent: *``/source-anything rule group."""
    sitemaps: list[str] = []
    rules: list[tuple[str, str]] = []
    agents: list[str] = []
    in_rules = False
    for raw_line in (text or "").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "sitemap":
            if value and value not in sitemaps:
                sitemaps.append(value)
            continue
        if key == "user-agent":
            if in_rules:
                agents = []
                in_rules = False
            agents.append(value.lower())
            continue
        if key in ("allow", "disallow"):
            in_rules = True
            relevant = any(agent == "*" or "source-anything" in agent for agent in agents)
            if relevant and value:
                rules.append((key, value))
    return {"sitemaps": sitemaps, "rules": rules}


def _robots_pattern_regex(pattern: str) -> re.Pattern:
    escaped = re.escape(pattern)
    escaped = escaped.replace(r"\*", ".*")
    if escaped.endswith(r"\$"):
        escaped = escaped[:-2] + "$"
    return re.compile("^" + escaped)


def robots_allows(path: str, rules: list[tuple[str, str]]) -> bool:
    """Longest-match robots rule check (Allow wins ties, empty rules allow all)."""
    best_len = -1
    best_allow = True
    for kind, pattern in rules:
        if not _robots_pattern_regex(pattern).match(path):
            continue
        length = len(pattern)
        allow = kind == "allow"
        if length > best_len or (length == best_len and allow and not best_allow):
            best_len = length
            best_allow = allow
    return True if best_len < 0 else best_allow


# --------------------------------------------------------------------------
# Search provider (optional, env-configured)
# --------------------------------------------------------------------------

def detect_provider(env: Optional[dict] = None) -> Optional[dict]:
    """Read optional search-provider configuration from the environment.

    Env vars:
      SOURCE_ANYTHING_SEARXNG_URL        SearXNG base URL (JSON API enabled)
      SOURCE_ANYTHING_BRAVE_API_KEY      Brave Search API key (or BRAVE_API_KEY)
      SOURCE_ANYTHING_TAVILY_API_KEY     Tavily API key (or TAVILY_API_KEY)
      SOURCE_ANYTHING_SEARCH_PROVIDER    auto (default), searxng, brave, tavily, or none
    """
    env = os.environ if env is None else env
    choice = str(env.get("SOURCE_ANYTHING_SEARCH_PROVIDER") or "").strip().lower()
    if choice in ("none", "off", "disabled", "0", "false", "no"):
        return None
    configs: list[dict] = []
    searx_url = str(env.get("SOURCE_ANYTHING_SEARXNG_URL") or "").strip()
    if searx_url:
        configs.append({"name": "searxng", "base_url": searx_url})
    brave_key = str(env.get("SOURCE_ANYTHING_BRAVE_API_KEY") or env.get("BRAVE_API_KEY") or "").strip()
    if brave_key:
        configs.append({"name": "brave", "api_key": brave_key})
    tavily_key = str(env.get("SOURCE_ANYTHING_TAVILY_API_KEY") or env.get("TAVILY_API_KEY") or "").strip()
    if tavily_key:
        configs.append({"name": "tavily", "api_key": tavily_key})
    if choice and choice != "auto":
        for config in configs:
            if config["name"] == choice:
                return config
        if choice in ("searxng", "brave", "tavily"):
            env_name = {
                "searxng": "SOURCE_ANYTHING_SEARXNG_URL",
                "brave": "SOURCE_ANYTHING_BRAVE_API_KEY",
                "tavily": "SOURCE_ANYTHING_TAVILY_API_KEY",
            }[choice]
            return {"name": choice, "error": f"provider '{choice}' selected but {env_name} is not set"}
        return {"name": choice, "error": f"unsupported search provider '{choice}' (use searxng, brave, tavily or none)"}
    return configs[0] if configs else None


def _provider_search(config: dict, query: str, limit: int, timeout: float) -> list[dict]:
    name = config["name"]
    count = max(1, min(limit, MAX_PROVIDER_RESULTS))
    if name == "searxng":
        base = str(config.get("base_url") or "").rstrip("/")
        if not _is_http_url(base):
            raise FetchError(f"invalid SOURCE_ANYTHING_SEARXNG_URL: {base!r}")
        url = base + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
        response = _http_request(
            url, headers={"Accept": "application/json"}, timeout=timeout, max_bytes=PROVIDER_MAX_BYTES
        )
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"SearXNG returned invalid JSON: {str(exc)[:120]}") from exc
        rows = data.get("results") if isinstance(data, dict) else None
        results: list[dict] = []
        for row in (rows or [])[:count]:
            if not isinstance(row, dict) or not row.get("url"):
                continue
            results.append({
                "title": _one_line(row.get("title")),
                "url": str(row.get("url")),
                "snippet": _one_line(row.get("content") or row.get("snippet"), 240),
                "engine": _one_line(row.get("engine") or row.get("searxng_engine")),
            })
        return results
    if name == "brave":
        key = str(config.get("api_key") or "").strip()
        if not key:
            raise FetchError("Brave Search API key is empty")
        url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": query, "count": count})
        response = _http_request(
            url,
            headers={"Accept": "application/json", "X-Subscription-Token": key},
            timeout=timeout,
            max_bytes=PROVIDER_MAX_BYTES,
        )
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Brave Search returned invalid JSON: {str(exc)[:120]}") from exc
        rows = ((data.get("web") or {}).get("results")) if isinstance(data, dict) else None
        results = []
        for row in (rows or [])[:count]:
            if not isinstance(row, dict) or not row.get("url"):
                continue
            results.append({
                "title": _one_line(row.get("title")),
                "url": str(row.get("url")),
                "snippet": _one_line(row.get("description"), 240),
                "engine": "brave",
            })
        return results
    if name == "tavily":
        key = str(config.get("api_key") or "").strip()
        if not key:
            raise FetchError("Tavily API key is empty")
        payload = {"api_key": key, "query": query, "max_results": count, "search_depth": "basic"}
        response = _http_request(
            "https://api.tavily.com/search",
            method="POST",
            data=payload,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
            timeout=timeout,
            max_bytes=PROVIDER_MAX_BYTES,
        )
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Tavily returned invalid JSON: {str(exc)[:120]}") from exc
        rows = data.get("results") if isinstance(data, dict) else None
        results = []
        for row in (rows or [])[:count]:
            if not isinstance(row, dict) or not row.get("url"):
                continue
            results.append({
                "title": _one_line(row.get("title")),
                "url": str(row.get("url")),
                "snippet": _one_line(row.get("content"), 240),
                "engine": "tavily",
            })
        return results
    raise FetchError(f"unsupported search provider '{name}'")


def run_search_provider(config: Optional[dict], query: str, limit: int, timeout: float) -> dict:
    """Call the configured provider and return a normalised result block."""
    if not config:
        return {
            "name": None,
            "enabled": False,
            "query": query,
            "results": [],
            "error": None,
            "note": "No optional search provider configured; running keyless Wikipedia/Wikidata and official-site probing only.",
        }
    name = str(config.get("name") or "provider")
    if config.get("error"):
        return {"name": name, "enabled": True, "query": query, "results": [], "error": str(config["error"])}
    try:
        rows = _provider_search(config, query, limit, timeout)
    except Exception as exc:  # noqa: BLE001 - provider failure must not sink research
        return {"name": name, "enabled": True, "query": query, "results": [], "error": str(exc)[:300]}
    return {"name": name, "enabled": True, "query": query, "results": rows, "error": None}


# --------------------------------------------------------------------------
# Entity resolution: Wikipedia + Wikidata
# --------------------------------------------------------------------------

_WIKI_DETAIL_PROPS = "pageprops|info|extracts|pageimages|extlinks"


def _wiki_pages(data: dict) -> list[dict]:
    pages = ((data.get("query") or {}).get("pages")) or []
    if isinstance(pages, dict):
        pages = list(pages.values())
    return [page for page in pages if isinstance(page, dict)]


def _wiki_fetch_page(fetcher: Fetcher, title: str) -> Optional[dict]:
    params = {
        "action": "query", "format": "json", "formatversion": "2", "redirects": "1",
        "titles": title, "prop": _WIKI_DETAIL_PROPS, "inprop": "url",
        "exintro": "1", "explaintext": "1", "exsentences": "2",
        "piprop": "thumbnail", "pithumbsize": "640", "ellimit": "max",
    }
    data = fetcher.get_json(WIKIPEDIA_API + "?" + urllib.parse.urlencode(params))
    for page in _wiki_pages(data):
        if page.get("missing") or page.get("invalid"):
            return None
        if int(page.get("ns", 0) or 0) != 0:
            return None
        return page
    return None


def _wiki_search(fetcher: Fetcher, subject: str, limit: int = 5) -> list[dict]:
    params = {
        "action": "query", "format": "json", "formatversion": "2", "list": "search",
        "srsearch": subject, "srlimit": str(limit), "srprop": "snippet|wordcount",
    }
    data = fetcher.get_json(WIKIPEDIA_API + "?" + urllib.parse.urlencode(params))
    return [row for row in ((data.get("query") or {}).get("search") or []) if isinstance(row, dict)]


def _norm_title(text: str) -> str:
    value = re.sub(r"\s*\([^)]*\)\s*$", "", str(text or "")).strip().lower()
    value = re.sub(r"[_']", " ", value)
    return re.sub(r"\s+", " ", value)


def _score_wiki_result(subject: str, title: str, index: int) -> float:
    subj = _norm_title(subject)
    cand = _norm_title(title)
    score = max(0.0, 4.0 - index) * 0.4
    if cand == subj:
        score += 10.0
    elif cand.startswith(subj) or subj.startswith(cand):
        score += 4.0
    elif subj and subj in cand:
        score += 2.0
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", subj) if len(tok) > 1]
    if tokens:
        hits = sum(1 for tok in tokens if tok in cand)
        score += 4.0 * hits / len(tokens)
    if "disambiguation" in str(title or "").lower():
        score -= 8.0
    return score


def _claim_values(wikidata_entity: dict, prop: str) -> list[Any]:
    values: list[tuple[int, Any]] = []
    for position, claim in enumerate((wikidata_entity.get("claims") or {}).get(prop) or []):
        if not isinstance(claim, dict):
            continue
        main = claim.get("mainsnak") or {}
        if main.get("snaktype") != "value":
            continue
        value = (main.get("datavalue") or {}).get("value")
        if value is None:
            continue
        rank = str(claim.get("rank") or "normal")
        if rank == "deprecated":
            continue
        values.append((0 if rank == "preferred" else 1, value))
    values.sort(key=lambda item: item[0])
    return [value for _, value in values]


def _wikidata_lang_value(mapping: Any, lang: str, key: str = "value") -> Optional[str]:
    if not isinstance(mapping, dict):
        return None
    entry = mapping.get(lang)
    if isinstance(entry, dict) and entry.get(key):
        return str(entry[key])
    return None


def _claim_url(value: Any) -> Optional[str]:
    raw = str(value or "").strip()
    if not raw:
        return None
    if not re.match(r"^https?://", raw, re.I):
        if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/|$)", raw, re.I):
            raw = "https://" + raw
        else:
            return None
    return canonical_url(raw)


def _wikidata_social_url(prop: str, value: Any) -> Optional[dict]:
    handle = str(value or "").strip()
    if not handle:
        return None
    handle = handle.lstrip("@").strip("/")
    if not handle:
        return None
    quoted = urllib.parse.quote(handle, safe="-._~")
    if prop == "P2002":
        return {"platform": "x", "handle": handle, "url": f"https://x.com/{quoted}"}
    if prop == "P2003":
        return {"platform": "instagram", "handle": handle, "url": f"https://www.instagram.com/{quoted}/"}
    if prop == "P2013":
        return {"platform": "facebook", "handle": handle, "url": f"https://www.facebook.com/{quoted}/"}
    if prop == "P7085":
        return {"platform": "tiktok", "handle": "@" + handle.lstrip("@"), "url": f"https://www.tiktok.com/@{quoted}"}
    return None


def _fetch_wikidata(fetcher: Fetcher, qid: str) -> Optional[dict]:
    params = {
        "action": "wbgetentities", "format": "json", "formatversion": "2", "ids": qid,
        "props": "labels|descriptions|aliases|claims", "languages": "en|mul",
    }
    data = fetcher.get_json(WIKIDATA_API + "?" + urllib.parse.urlencode(params))
    entity = ((data.get("entities") or {}).get(qid)) if isinstance(data, dict) else None
    if not isinstance(entity, dict) or entity.get("missing"):
        return None
    return entity


def _extlinks_from_page(page: dict) -> list[str]:
    links: list[str] = []
    for row in page.get("extlinks") or []:
        if isinstance(row, dict):
            url = row.get("*") or row.get("url") or ""
        else:
            url = str(row or "")
        if url:
            links.append(url)
    return links


def _candidate_domains_from_extlinks(extlinks: list[str], subject: str) -> list[dict]:
    """Fallback when Wikidata has no P856: dominant credible external-link domains."""
    blocked_sites = {
        "web.archive.org", "archive.org", "archive.ph", "worldcat.org", "doi.org", "dx.doi.org",
        "jstor.org", "books.google.com", "google.com", "youtube.com", "youtu.be", "vimeo.com",
        "facebook.com", "twitter.com", "x.com", "instagram.com", "tiktok.com", "linkedin.com",
        "wikipedia.org", "wikidata.org", "wikimedia.org", "commons.wikimedia.org",
        "nytimes.com", "washingtonpost.com", "bbc.co.uk", "bbc.com", "theguardian.com", "cnn.com",
        "reuters.com", "apnews.com", "britannica.com", "snopes.com", "imdb.com", "amazon.com",
        "amzn.to", "loc.gov", "worldcat.org", "openlibrary.org", "goodreads.com", "medium.com",
        "reddit.com", "pinterest.com", "tumblr.com", "spotify.com", "apple.com", "music.apple.com",
        "theverge.com", "techcrunch.com", "engadget.com", "wired.com", "forbes.com", "bloomberg.com",
        "cnbc.com", "npr.org", "usatoday.com", "nature.com", "science.org", "sciencemag.org",
        "sciencedirect.com", "springer.com", "researchgate.net", "academia.edu", "britishpathe.com",
        "gettyimages.com", "shutterstock.com", "alamy.com", "fandom.com", "wikiwand.com",
        "gutenberg.org", "loc.gov",
    }
    counts: dict[str, dict] = {}
    for raw in extlinks:
        url = canonical_url(raw)
        if not url:
            continue
        host = _host(url)
        key = site_key(host)
        if not key or key in blocked_sites or host in blocked_sites:
            continue
        entry = counts.setdefault(key, {"key": key, "count": 0, "hosts": {}, "sample": url})
        entry["count"] += 1
        entry["hosts"][host] = entry["hosts"].get(host, 0) + 1
    subject_tokens = {tok for tok in re.findall(r"[a-z0-9]+", subject.lower()) if len(tok) >= 4}
    ranked: list[dict] = []
    for entry in counts.values():
        key = entry["key"]
        hosts = entry["hosts"]
        is_gov_edu = bool(re.search(r"(?:^|\.)(?:gov|mil|edu|int)(?:\.[a-z]{2})?$", key)) or key.endswith(("europa.eu", "gov.uk", "ac.uk", "gouv.fr", "go.jp", "gov.au", "gc.ca"))
        token_match = any(tok in key.replace("-", "") or tok in key for tok in subject_tokens)
        if not (is_gov_edu or token_match or (entry["count"] >= 5 and "." in key)):
            continue
        if entry["count"] < 2 and not is_gov_edu and not token_match:
            continue
        # Prefer the canonical www host when the article links to it, else the most linked host.
        if f"www.{key}" in hosts:
            host = f"www.{key}"
        elif key in hosts:
            host = key
        else:
            host = sorted(hosts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
        boost = 1.0 if is_gov_edu else 0.0
        ranked.append({
            "site_url": f"https://{host}/",
            "domain": key,
            "count": entry["count"],
            "priority": entry["count"] + 6.0 * boost + (3.0 if token_match else 0.0),
            "reason": "most-linked government/education/external domain in the Wikipedia article (no Wikidata P856); probed as a likely official site",
        })
    ranked.sort(key=lambda item: (-item["priority"], item["domain"]))
    return ranked[:2]


def resolve_entity(
    subject: str,
    fetcher: Fetcher,
    *,
    errors: Optional[list[dict]] = None,
) -> tuple[dict, list[dict], list[dict]]:
    """Resolve a subject via Wikipedia + Wikidata.

    Returns ``(entity, sources, site_inputs)``. ``site_inputs`` are official
    websites from Wikidata P856 (or fallback domains from Wikipedia external
    links) to probe. Errors are appended to ``errors``.
    """
    errors = errors if errors is not None else []
    subject = _one_line(subject)
    entity: dict = {
        "subject": subject,
        "name": subject,
        "description": None,
        "summary": None,
        "aliases": [],
        "resolved": False,
        "official_website": None,
        "official_domains": [],
        "candidate_domains": [],
        "wikipedia": None,
        "wikidata": None,
        "youtube": None,
        "social": [],
        "alternatives": [],
        "sources": [],
    }
    sources: list[dict] = []
    site_inputs: list[dict] = []

    if _is_http_url(subject):
        url = canonical_url(subject)
        if url:
            entity["resolved"] = True
            entity["name"] = _host(url)
            entity["official_website"] = url
            entity["official_domains"] = [site_key(_host(url))]
            entity["sources"] = ["subject-url"]
            sources.append({
                "type": "official_website", "url": url, "title": entity["name"], "confidence": 0.95,
                "reason": "subject was given as a URL; probed directly", "official": True,
            })
            site_inputs.append({"url": url, "source": "subject_url", "reason": "subject given as URL"})
        return entity, sources, site_inputs

    page: Optional[dict] = None
    search_results: list[dict] = []
    try:
        page = _wiki_fetch_page(fetcher, subject)
    except Exception as exc:  # noqa: BLE001
        errors.append({"source": "wikipedia", "message": f"lookup failed: {str(exc)[:240]}"})
    if page is not None and "disambiguation" in (page.get("pageprops") or {}):
        page = None
    if page is None:
        try:
            search_results = _wiki_search(fetcher, subject)
        except Exception as exc:  # noqa: BLE001
            errors.append({"source": "wikipedia", "message": f"search failed: {str(exc)[:240]}"})
        if search_results:
            ranked = sorted(
                enumerate(search_results),
                key=lambda pair: (-_score_wiki_result(subject, str(pair[1].get("title") or ""), pair[0]), pair[0]),
            )
            chosen = ranked[0][1] if ranked else None
            if chosen and not ("disambiguation" in str(chosen.get("title") or "").lower()):
                try:
                    page = _wiki_fetch_page(fetcher, str(chosen.get("title") or ""))
                except Exception as exc:  # noqa: BLE001
                    errors.append({"source": "wikipedia", "message": f"page lookup failed: {str(exc)[:240]}"})
            elif chosen:
                errors.append({"source": "wikipedia", "message": f"only disambiguation pages matched '{subject}'"})
        elif not any(err.get("source") == "wikipedia" for err in errors):
            errors.append({"source": "wikipedia", "message": f"no Wikipedia article matched '{subject}'"})
    if page is not None:
        pageprops = page.get("pageprops") or {}
        page_title = str(page.get("title") or subject)
        page_url = page.get("fullurl") or ("https://en.wikipedia.org/wiki/" + urllib.parse.quote(page_title.replace(" ", "_"), safe="()_,!$&'()*+,;=:@"))
        entity["wikipedia"] = {
            "language": "en", "title": page_title, "url": page_url, "pageid": page.get("pageid"),
        }
        entity["name"] = page_title
        entity["summary"] = _one_line(page.get("extract") or "", 480) or None
        entity["description"] = _one_line(pageprops.get("wikibase-shortdesc") or "", 200) or None
        entity["resolved"] = True
        entity["sources"].append("wikipedia")
        sources.append({
            "type": "wikipedia", "url": page_url, "title": page_title, "confidence": 0.92,
            "reason": "Wikipedia article (entity resolution)", "official": False,
        })
        qid = pageprops.get("wikibase_item")
        extlinks = _extlinks_from_page(page)
    else:
        qid = None
        extlinks = []
        page_title = subject
        if not any(err.get("source") == "wikipedia" for err in errors):
            errors.append({"source": "wikipedia", "message": f"no Wikipedia article matched '{subject}'"})

    if page is not None and search_results:
        alternatives: list[dict] = []
        for row in search_results:
            title = str(row.get("title") or "")
            if not title or title == page_title:
                continue
            snippet = _one_line(re.sub(r"<[^>]+>", " ", str(row.get("snippet") or "")), 160)
            alternatives.append({
                "title": title,
                "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"), safe="()_,!$&'()*+,;=:@"),
                "description": snippet or None,
            })
            if len(alternatives) >= 3:
                break
        entity["alternatives"] = alternatives

    label = entity["name"]
    aliases: list[str] = []
    if qid:
        try:
            wd = _fetch_wikidata(fetcher, str(qid))
        except Exception as exc:  # noqa: BLE001
            wd = None
            errors.append({"source": "wikidata", "message": f"lookup for {qid} failed: {str(exc)[:240]}"})
        if wd is not None:
            labels = wd.get("labels") or {}
            descriptions = wd.get("descriptions") or {}
            wd_label = _wikidata_lang_value(labels, "en") or _wikidata_lang_value(labels, "mul")
            if not wd_label and isinstance(labels, dict) and labels:
                first = next(iter(labels.values()))
                wd_label = first.get("value") if isinstance(first, dict) else None
            wd_desc = _wikidata_lang_value(descriptions, "en") or _wikidata_lang_value(descriptions, "mul")
            entity["wikidata"] = {
                "id": qid,
                "url": f"https://www.wikidata.org/wiki/{qid}",
                "label": wd_label,
                "description": wd_desc,
            }
            if wd_label:
                label = wd_label
                entity["name"] = label
            if wd_desc and not entity["description"]:
                entity["description"] = _one_line(wd_desc, 200)
            raw_aliases: list[str] = []
            wd_aliases = wd.get("aliases") or {}
            for lang in ("en", "mul"):
                for row in wd_aliases.get(lang) or []:
                    value = row.get("value") if isinstance(row, dict) else None
                    if value:
                        raw_aliases.append(_one_line(value, 120))
            for value in raw_aliases:
                lower = value.lower()
                if "," in value:  # skip library-style "Last, First" sort aliases
                    continue
                if lower == label.lower() or any(existing.lower() == lower for existing in aliases):
                    continue
                aliases.append(value)
                if len(aliases) >= 12:
                    break
            entity["aliases"] = aliases
            entity["sources"].append("wikidata")
            sources.append({
                "type": "wikidata", "url": entity["wikidata"]["url"],
                "title": f"{qid} — {label}", "confidence": 0.92,
                "reason": "Wikidata item (entity resolution)", "official": False,
            })

            websites: list[str] = []
            for value in _claim_values(wd, "P856"):
                url = _claim_url(value)
                if url and url not in websites:
                    websites.append(url)
            if websites:
                entity["official_website"] = websites[0]
                entity["official_domains"] = []
                for url in websites[:MAX_SITES]:
                    dom = site_key(_host(url))
                    if dom and dom not in entity["official_domains"]:
                        entity["official_domains"].append(dom)
                    sources.append({
                        "type": "official_website", "url": url,
                        "title": label or _host(url), "confidence": 0.97,
                        "reason": "Wikidata P856 (official website)", "official": True,
                    })
                    site_inputs.append({"url": url, "source": "wikidata_p856", "reason": "Wikidata P856 (official website)"})

            youtube_ids: list[str] = []
            for value in _claim_values(wd, "P2397"):
                handle = str(value or "").strip()
                if handle and handle not in youtube_ids:
                    youtube_ids.append(handle)
            if youtube_ids:
                channel_url = f"https://www.youtube.com/channel/{urllib.parse.quote(youtube_ids[0], safe='-_')}"
                entity["youtube"] = {"channel_id": youtube_ids[0], "url": channel_url}
                sources.append({
                    "type": "youtube", "url": channel_url, "title": f"{label} on YouTube",
                    "confidence": 0.88, "reason": "Wikidata P2397 (YouTube channel ID)", "official": True,
                    "handle": youtube_ids[0],
                })

            for prop, platform in (("P2002", "x"), ("P2003", "instagram"), ("P2013", "facebook"), ("P7085", "tiktok")):
                for value in _claim_values(wd, prop):
                    social = _wikidata_social_url(prop, value)
                    if not social:
                        continue
                    if any(item["platform"] == social["platform"] and item["handle"].lower() == social["handle"].lower() for item in entity["social"]):
                        continue
                    entity["social"].append(social)
                    pretty = _platform_label(social["platform"])
                    sources.append({
                        "type": social["platform"], "url": social["url"],
                        "title": f"{label} on {pretty}", "confidence": 0.85,
                        "reason": f"Wikidata {prop} ({pretty} handle)", "official": True,
                        "handle": social["handle"],
                    })

    if not site_inputs and extlinks:
        fallback = _candidate_domains_from_extlinks(extlinks, subject)
        for rank, item in enumerate(fallback[:1]):
            entity["candidate_domains"].append(item["domain"])
            sources.append({
                "type": "probable_official_website", "url": item["site_url"],
                "title": item["domain"], "confidence": 0.6,
                "reason": item["reason"], "official": False,
            })
            site_inputs.append({
                "url": item["site_url"], "source": "wikipedia_external_links",
                "reason": item["reason"],
            })
            site_inputs[-1]["domain"] = item["domain"]

    return entity, sources, site_inputs


# --------------------------------------------------------------------------
# Site probing
# --------------------------------------------------------------------------

def _robots_sitemap_rank(url: str) -> int:
    path = (urllib.parse.urlsplit(url).path or "").lower()
    if any(k in path for k in ("news", "press", "media", "video", "gallery", "post", "page", "article")):
        return 0
    if any(k in path for k in ("author", "tag", "category", "taxonomy", "forum", "user", "profile", "archive")):
        return 8
    return 4


def _looks_like_probe_via(found_via: str) -> bool:
    return found_via.startswith("probe")


def probe_site(
    site_url: str,
    fetcher: Fetcher,
    *,
    inspect_quota: int = 2,
    source: str = "wikidata_p856",
) -> dict:
    """Probe one official site. Returns ``{"site", "candidates", "errors"}``."""
    started = time.time()
    official = source != "wikipedia_external_links"
    base_conf = 0.60 if official else 0.52
    parsed_input = urllib.parse.urlsplit(site_url)
    site_host = parsed_input.hostname or ""
    domain_key = site_key(site_host)
    origin = f"{parsed_input.scheme}://{parsed_input.netloc}"
    site: dict = {
        "url": site_url, "final_url": None, "domain": domain_key, "title": None, "source": source,
        "sitemaps": [], "feeds": [], "pages_inspected": [], "profiles": [], "skipped": [],
        "error": None, "elapsed_ms": 0,
    }
    candidates: list[dict] = []
    errors: list[dict] = []

    def add_error(stage: str, message: str) -> None:
        errors.append({"source": f"research:{stage}:{domain_key or site_host or 'site'}", "message": _truncate(message, 300)})

    # 1. robots.txt
    rules: list[tuple[str, str]] = []
    robots_sitemaps: list[tuple[str, str]] = []
    try:
        robots_resp = fetcher.request(
            origin + "/robots.txt", accept="text/plain,*/*;q=0.5", max_bytes=ROBOTS_MAX_BYTES, truncate=True
        )
        if _is_textual_type(robots_resp.get("content_type")):
            robots = parse_robots(robots_resp.get("text") or "")
            rules = robots["rules"]
            for sm_url in robots["sitemaps"]:
                canon = canonical_url(sm_url, origin)
                if canon:
                    robots_sitemaps.append((canon, "robots.txt"))
    except FetchError as exc:
        if exc.status not in (404, 410):
            add_error("robots", f"{origin}/robots.txt: {exc}")

    skipped_seen: set[str] = set()

    def allowed(url: str) -> bool:
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return False
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        if robots_allows(path, rules):
            return True
        if url not in skipped_seen:
            skipped_seen.add(url)
            site["skipped"].append({"url": url, "reason": "disallowed by robots.txt"})
        return False

    # 2. homepage
    try:
        if not allowed(site_url):
            raise FetchError("disallowed by robots.txt; skipped")
        home_resp = fetcher.request(site_url, accept=HTML_ACCEPT, max_bytes=HTML_MAX_BYTES, truncate=True)
        ctype = str(home_resp.get("content_type") or "")
        if not _is_html_type(ctype):
            raise FetchError(f"returned {ctype or 'unknown content type'}, not HTML")
        final_url = home_resp.get("final_url") or site_url
        site["final_url"] = final_url
        home_html = str(home_resp.get("text") or "")
        parsed_home = parse_html(home_html, final_url)
        final_parts = urllib.parse.urlsplit(final_url)
        final_origin = f"{final_parts.scheme}://{final_parts.netloc}"
        new_domain = site_key(final_parts.hostname or site_host)
        if new_domain:
            domain_key = new_domain
            site["domain"] = domain_key
        site["title"] = parsed_home.get("title")
    except FetchError as exc:
        site["error"] = str(exc)
        add_error("site", f"{site_url}: {exc}")
        site["elapsed_ms"] = int((time.time() - started) * 1000)
        return {"site": site, "candidates": candidates, "errors": errors}

    profiles: list[dict] = []
    seen_profiles: set[tuple[str, str]] = set()

    def note_profile(url: str) -> Optional[dict]:
        profile = profile_from_url(url)
        if not profile:
            return None
        key = (profile["platform"], profile["handle"].lower())
        if key in seen_profiles or len(profiles) >= MAX_PROFILES_PER_SITE:
            return profile
        seen_profiles.add(key)
        profiles.append(profile)
        return profile

    def process_links(parsed: dict, page_url: str, page_conf: float, source_type: str, reason_label: str, max_added: int) -> int:
        added = 0
        for link in parsed.get("links") or []:
            if added >= max_added:
                break
            url = link["url"]
            text = link["text"]
            if url == page_url or url == final_url:
                continue
            same = _same_site(url, domain_key)
            if same and not allowed(url):
                continue
            cls = classify_link(url, text, same_site=same)
            if cls is None:
                if not same:
                    note_profile(url)
                continue
            if not same:
                note_profile(url)
            if cls["kind"] == "document" or cls["kind"] == "embed":
                note_profile(url)
            conf = _confidence(page_conf, cls["score"])
            kw = ", ".join(cls.get("keywords") or []) or cls["category"]
            reason = f"{reason_label}: matched {kw}"
            if cls.get("note"):
                reason += f" ({cls['note']})"
            candidates.append(_make_candidate(
                url, cls, title=text or "", confidence=conf, reason=reason,
                found_on=page_url, source_type=source_type, official=official,
            ))
            added += 1
        return added

    # Embedded media on the homepage itself.
    try:
        home_extracted = embed.extract_embedded(home_html, final_url) or {}
    except Exception:  # noqa: BLE001 - embedded extraction is best-effort
        home_extracted = {}
    home_license = home_extracted.get("license_url")
    for emb in (home_extracted.get("candidates") or [])[:8]:
        eurl = canonical_url(str(emb.get("url") or ""))
        if not eurl:
            continue
        ekind = str(emb.get("kind") or "iframe")
        mapped = {"direct": "media", "stream": "stream"}.get(ekind, "embed")
        cls = {
            "kind": mapped, "category": "video" if mapped != "embed" else "embed",
            "score": 4.2 if mapped == "media" else 3.8 if mapped == "stream" else 3.2,
            "downloadable": True, "download_mode": "auto",
            "media_kind": "video" if mapped in ("media", "stream") else None, "keywords": [], "note": None,
        }
        conf = _confidence(base_conf + 0.05, cls["score"])
        reason = f"embedded media on {'official ' if official else ''}homepage ({emb.get('source') or 'embedded'})"
        candidates.append(_make_candidate(
            eurl, cls, title="", confidence=conf, reason=reason,
            found_on=final_url, source_type="homepage_embed", official=official, license_url=home_license,
        ))

    # Homepage links.
    process_links(parsed_home, final_url, base_conf, "official_site", "homepage link", MAX_LINKS_PER_PAGE)

    # 3. Sitemaps
    sitemap_entries: list[dict] = []
    seen_sm_init: set[str] = set()
    for sm_url, via in robots_sitemaps:
        if sm_url not in seen_sm_init:
            seen_sm_init.add(sm_url)
            sitemap_entries.append({"url": sm_url, "found_via": "robots.txt"})
    for sm_url in parsed_home.get("sitemaps") or []:
        if sm_url not in seen_sm_init:
            seen_sm_init.add(sm_url)
            sitemap_entries.append({"url": sm_url, "found_via": "homepage <link rel=sitemap>"})
    for link in parsed_home.get("links") or []:
        if _looks_like_sitemap_url(link["url"]):
            sm_url = canonical_url(link["url"])
            if sm_url and _same_site(sm_url, domain_key) and sm_url not in seen_sm_init:
                seen_sm_init.add(sm_url)
                sitemap_entries.append({"url": sm_url, "found_via": "homepage sitemap link"})
    sitemap_entries = sitemap_entries[:MAX_SITEMAP_DOCS_PER_SITE]
    if not sitemap_entries:
        for path in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
            sitemap_entries.append({"url": canonical_url(final_origin + path) or (final_origin + path), "found_via": "probe (/sitemap.xml, /sitemap_index.xml, /wp-sitemap.xml)"})

    sm_queue: list[dict] = list(sitemap_entries)
    sm_seen: set[str] = set()
    docs_used = 0
    children_queued = 0
    while sm_queue and docs_used < MAX_SITEMAP_DOCS_PER_SITE:
        item = sm_queue.pop(0)
        sm_url = item["url"]
        via = item["found_via"]
        if sm_url in sm_seen or not _is_http_url(sm_url):
            continue
        sm_seen.add(sm_url)
        is_probe = _looks_like_probe_via(via)
        if not allowed(sm_url):
            continue
        docs_used += 1
        entry = {"url": sm_url, "found_via": via, "type": None, "urls": 0, "error": None}
        try:
            resp = fetcher.request(sm_url, accept=XML_ACCEPT, max_bytes=XML_MAX_BYTES, truncate=False)
            parsed_sm = parse_sitemap(resp.get("text") or "")
        except (FetchError, ValueError) as exc:
            status = getattr(exc, "status", None)
            normal_probe_miss = status in (404, 410) or (isinstance(exc, ValueError) and "not a sitemap" in str(exc))
            if is_probe and normal_probe_miss:
                continue  # a missing or HTML-instead-of-XML standard sitemap path is normal
            entry["error"] = _truncate(str(exc), 200)
            site["sitemaps"].append(entry)
            add_error("sitemap", f"{sm_url}: {exc}")
            continue
        entry["type"] = parsed_sm["type"]
        if parsed_sm["type"] == "sitemapindex":
            children = parsed_sm["sitemaps"]
            entry["children"] = len(children)
            site["sitemaps"].append(entry)
            if is_probe:
                sm_queue = [q for q in sm_queue if not _looks_like_probe_via(q["found_via"])]
            ranked_children = sorted(children, key=lambda row: (_robots_sitemap_rank(str(row.get("loc") or "")), str(row.get("loc") or "")))
            for child in ranked_children:
                if children_queued >= MAX_CHILD_SITEMAPS:
                    break
                cu = canonical_url(str(child.get("loc") or ""))
                if not cu or cu in sm_seen or cu in {q["url"] for q in sm_queue}:
                    continue
                sm_queue.append({"url": cu, "found_via": f"sitemap index {sm_url}"})
                children_queued += 1
        else:
            entry["urls"] = len(parsed_sm["urls"])
            site["sitemaps"].append(entry)
            scored_rows: list[tuple[float, int, str, dict, str]] = []
            for idx, row in enumerate(parsed_sm["urls"]):
                loc = canonical_url(str(row.get("loc") or ""))
                if not loc or not _same_site(loc, domain_key):
                    continue
                if not allowed(loc):
                    continue
                title = str(row.get("title") or "")
                cls = classify_link(loc, title, same_site=True)
                if not cls:
                    continue
                conf = _confidence(base_conf - 0.10, cls["score"])
                scored_rows.append((conf, -idx, loc, cls, title))
            scored_rows.sort(key=lambda row: (-row[0], -row[1], row[2]))
            for conf, _, loc, cls, title in scored_rows[:10]:
                kw = ", ".join(cls.get("keywords") or []) or cls["category"]
                reason = f"sitemap {sm_url}: matched {kw}"
                if cls.get("note"):
                    reason += f" ({cls['note']})"
                candidates.append(_make_candidate(
                    loc, cls, title=title or "", confidence=conf, reason=reason,
                    found_on=sm_url, source_type="sitemap", official=official,
                ))
            if is_probe:
                # A successful standard-path probe (e.g. /sitemap.xml) ends probing.
                break

    # 4. Feeds
    feed_entries: list[dict] = []
    seen_feed_init: set[str] = set()
    for feed_url in parsed_home.get("feeds") or []:
        if feed_url not in seen_feed_init and _same_site(feed_url, domain_key):
            seen_feed_init.add(feed_url)
            feed_entries.append({"url": feed_url, "found_via": "homepage feed link"})
    for link in parsed_home.get("links") or []:
        if _looks_like_feed_url(link["url"]):
            feed_url = canonical_url(link["url"])
            if feed_url and _same_site(feed_url, domain_key) and feed_url not in seen_feed_init:
                seen_feed_init.add(feed_url)
                feed_entries.append({"url": feed_url, "found_via": "homepage <a> feed link"})
    if not feed_entries:
        for path in ("/feed", "/feed/", "/rss.xml"):
            feed_url = canonical_url(final_origin + path) or (final_origin + path)
            if feed_url not in seen_feed_init:
                seen_feed_init.add(feed_url)
                feed_entries.append({"url": feed_url, "found_via": "probe (/feed, /feed/, /rss.xml)"})
    feeds_used = 0
    feed_probe_hit = False
    for fitem in feed_entries[:MAX_FEEDS_PER_SITE]:
        feed_url = fitem["url"]
        via = fitem["found_via"]
        is_probe = _looks_like_probe_via(via)
        if feeds_used >= MAX_FEEDS_PER_SITE:
            break
        if is_probe and feed_probe_hit:
            continue
        if not allowed(feed_url):
            continue
        feeds_used += 1
        entry = {"url": feed_url, "found_via": via, "type": None, "title": None, "items": 0, "error": None}
        try:
            resp = fetcher.request(feed_url, accept=FEED_ACCEPT, max_bytes=XML_MAX_BYTES, truncate=False)
            parsed_feed = parse_feed(resp.get("text") or "")
        except (FetchError, ValueError) as exc:
            if isinstance(exc, FetchError) and exc.status in (404, 410) and is_probe:
                continue
            if is_probe and isinstance(exc, ValueError):
                continue  # HTML page instead of a feed at /feed: not an error
            entry["error"] = _truncate(str(exc), 200)
            site["feeds"].append(entry)
            add_error("feed", f"{feed_url}: {exc}")
            continue
        entry["type"] = parsed_feed["type"]
        entry["title"] = parsed_feed.get("title")
        entry["items"] = len(parsed_feed["items"])
        site["feeds"].append(entry)
        if is_probe:
            feed_probe_hit = True
        feed_norm = _normalize_phrases(feed_url + " " + (parsed_feed.get("title") or ""))
        is_news_feed = any(f" {phrase} " in feed_norm for phrase in ("news", "press", "media", "blog", "updates", "stories", "newsroom"))
        scored_items: list[tuple[float, int, str, dict, str, str]] = []
        for idx, feed_item in enumerate(parsed_feed["items"][:MAX_FEED_ITEMS]):
            item_title = str(feed_item.get("title") or "")
            item_url = canonical_url(str(feed_item.get("url") or "")) if feed_item.get("url") else None
            for media in feed_item.get("media") or []:
                murl = canonical_url(str(media.get("url") or ""))
                if not murl:
                    continue
                if _same_site(murl, domain_key) and not allowed(murl):
                    continue
                mtype = str(media.get("type") or "").lower()
                ext = _extension(urllib.parse.urlsplit(murl).path.lower())
                cls = None
                if ext in _VIDEO_EXTS or ext in _STREAM_EXTS or ext in _IMAGE_EXTS or ext in _AUDIO_EXTS or ext in _DOC_EXTS:
                    cls = classify_link(murl, item_title, same_site=True)
                elif mtype.startswith(("video/", "audio/", "image/")) or mtype in ("application/octet-stream", "application/pdf") and ext:
                    cls = classify_link(murl, item_title, same_site=True)
                if not cls:
                    continue
                conf = _confidence(base_conf - 0.02, cls["score"])
                reason = f"feed enclosure in {feed_url} ({mtype or cls.get('media_kind') or 'media'})"
                candidates.append(_make_candidate(
                    murl, cls, title=item_title or "", confidence=conf, reason=reason,
                    found_on=item_url or feed_url, source_type="feed", official=official,
                ))
            content = str(feed_item.get("content") or "")
            if content and "http" in content:
                for match in _MEDIA_URL_RE.findall(content)[:3]:
                    murl = canonical_url(match)
                    if not murl:
                        continue
                    if _same_site(murl, domain_key) and not allowed(murl):
                        continue
                    cls = classify_link(murl, item_title, same_site=True)
                    if not cls or cls["kind"] not in ("media", "stream"):
                        continue
                    conf = _confidence(base_conf - 0.05, cls["score"])
                    candidates.append(_make_candidate(
                        murl, cls, title=item_title or "", confidence=conf,
                        reason=f"media URL in feed item content ({feed_url})",
                        found_on=item_url or feed_url, source_type="feed", official=official,
                    ))
            if not item_url:
                continue
            same = _same_site(item_url, domain_key)
            if same and not allowed(item_url):
                continue
            cls = classify_link(item_url, item_title, same_site=same)
            if cls is None:
                if same and is_news_feed:
                    cls = {
                        "kind": "page", "category": "news", "score": 1.6, "keywords": [],
                        "downloadable": True, "download_mode": "embedded", "media_kind": None, "note": None,
                    }
                elif not same:
                    note_profile(item_url)
                    continue
                else:
                    continue
            elif cls.get("kind") not in ("page",):
                # Feed entries that are direct media/platform links are fine as-is.
                pass
            conf = _confidence(base_conf - 0.17, cls["score"])
            keywords = cls.get("keywords") or []
            reason = f"feed item in {feed_url}" + (f": matched {', '.join(keywords)}" if keywords else " (news item)")
            if cls.get("note"):
                reason += f" ({cls['note']})"
            scored_items.append((conf, -idx, item_url, cls, item_title, reason))
        scored_items.sort(key=lambda row: (-row[0], -row[1], row[2]))
        for conf, _, item_url, cls, item_title, reason in scored_items[:MAX_FEED_PAGES]:
            candidates.append(_make_candidate(
                item_url, cls, title=item_title or "", confidence=conf, reason=reason,
                found_on=feed_url, source_type="feed", official=official,
            ))

    # 5. One-hop inspection of the best page candidates.
    page_pool_map: dict[str, dict] = {}
    for cand in candidates:
        if cand["kind"] != "page" or not cand["downloadable"]:
            continue
        if not _same_site(cand["url"], domain_key):
            continue
        key = _dedupe_key(cand["url"])
        current = page_pool_map.get(key)
        if current is None or (cand["confidence"], cand["score"]) > (current["confidence"], current["score"]):
            page_pool_map[key] = cand
    page_pool = sorted(page_pool_map.values(), key=lambda c: (-c["confidence"], -c["score"], c["url"]))
    inspected = 0
    for page_cand in page_pool:
        if inspected >= max(0, int(inspect_quota)):
            break
        page_url = page_cand["url"]
        if not allowed(page_url):
            continue
        inspected += 1
        info: dict = {
            "url": page_url, "final_url": page_url, "title": None, "confidence": page_cand["confidence"],
            "embedded_found": 0, "license_url": None, "error": None,
        }
        try:
            resp = fetcher.request(page_url, accept=HTML_ACCEPT, max_bytes=HTML_MAX_BYTES, truncate=True)
            ctype = str(resp.get("content_type") or "")
            if not _is_html_type(ctype):
                raise FetchError(f"returned {ctype or 'unknown content type'}, not HTML")
            page_final = resp.get("final_url") or page_url
            info["final_url"] = page_final
            page_html = str(resp.get("text") or "")
            page_parsed = parse_html(page_html, page_final)
            info["title"] = page_parsed.get("title")
            try:
                extracted = embed.extract_embedded(page_html, page_final) or {}
            except Exception:  # noqa: BLE001
                extracted = {}
            license_url = extracted.get("license_url")
            info["license_url"] = license_url
            embedded_list = (extracted.get("candidates") or [])[:MAX_EMBEDDED_PER_PAGE]
            info["embedded_found"] = len(embedded_list)
            page_conf = float(page_cand["confidence"])
            for emb in embedded_list:
                eurl = canonical_url(str(emb.get("url") or ""))
                if not eurl:
                    continue
                ekind = str(emb.get("kind") or "iframe")
                mapped = {"direct": "media", "stream": "stream"}.get(ekind, "embed")
                delta = {"media": 0.05, "stream": 0.0, "embed": -0.05}[mapped]
                econf = round(max(0.05, min(0.95, page_conf + delta)), 2)
                cls = {
                    "kind": mapped, "category": "video" if mapped != "embed" else "embed",
                    "score": 4.2 if mapped == "media" else 3.8 if mapped == "stream" else 3.2,
                    "downloadable": True, "download_mode": "auto",
                    "media_kind": "video" if mapped in ("media", "stream") else None, "keywords": [], "note": None,
                }
                reason = f"embedded on inspected page {page_final} ({emb.get('source') or 'embedded'})"
                candidates.append(_make_candidate(
                    eurl, cls, title=info["title"] or "", confidence=econf,
                    reason=reason, found_on=page_final, source_type="inspect", official=official,
                    license_url=license_url,
                ))
            before_links = len(candidates)
            process_links(
                page_parsed, page_final, 0.56, "inspect", "link on inspected page", 15
            )
            # One-hop links must never outrank the inspected page that revealed them.
            child_cap = round(max(0.05, page_conf - 0.03), 2)
            for child in candidates[before_links:]:
                if child["source_type"] == "inspect" and child["confidence"] > child_cap:
                    child["confidence"] = child_cap
        except FetchError as exc:
            info["error"] = _truncate(str(exc), 200)
            add_error("inspect", f"{page_url}: {exc}")
        site["pages_inspected"].append(info)

    site["profiles"] = profiles
    if len(candidates) > MAX_CANDIDATES_PER_SITE:
        candidates.sort(key=lambda c: (-c["confidence"], -c["score"], _KIND_ORDER.get(c["kind"], 9), c["url"]))
        candidates = candidates[:MAX_CANDIDATES_PER_SITE]
    site["elapsed_ms"] = int((time.time() - started) * 1000)
    return {"site": site, "candidates": candidates, "errors": errors}


# --------------------------------------------------------------------------
# Ranking, merging and limits
# --------------------------------------------------------------------------

def rank_candidates(candidates: list[dict], limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Deduplicate, merge, sort and limit discovery candidates.

    Order: confidence desc, score desc, kind (media/stream/embed/page/document),
    URL. Duplicate URLs (ignoring tracking params/fragments) keep the strongest
    record and note the other discovery reason in ``also_found_via``. Document
    candidates are capped at ``max(1, limit // 4)`` so PDF/zip press kits do not
    crowd out media pages.
    """
    limit = max(1, min(MAX_LIMIT, int(limit)))
    by_key: dict[str, dict] = {}
    for raw in candidates or []:
        if not isinstance(raw, dict):
            continue
        url = canonical_url(str(raw.get("url") or ""))
        if not url:
            continue
        item = dict(raw)
        item["url"] = url
        item["kind"] = item.get("kind") if item.get("kind") in _KINDS else "page"
        item["confidence"] = round(float(item.get("confidence") or 0.0), 2)
        item["score"] = round(float(item.get("score") or 0.0), 2)
        key = _dedupe_key(url)
        current = by_key.get(key)
        if current is None:
            by_key[key] = item
            continue
        keep, other = (item, current) if (item["confidence"], item["score"]) > (current["confidence"], current["score"]) else (current, item)
        also = list(keep.get("also_found_via") or [])
        for reason in list(other.get("also_found_via") or []) + [other.get("reason")]:
            if reason and reason != keep.get("reason") and reason not in also and len(also) < 3:
                also.append(reason)
        if also:
            keep["also_found_via"] = also
        if not keep.get("license_url") and other.get("license_url"):
            keep["license_url"] = other["license_url"]
        if len(str(other.get("title") or "")) > len(str(keep.get("title") or "")) and other.get("title"):
            if keep.get("title") in (None, "", _title_from_url(keep["url"])):
                keep["title"] = other["title"]
        by_key[key] = keep
    ordered = sorted(
        by_key.values(),
        key=lambda c: (-float(c.get("confidence") or 0.0), -float(c.get("score") or 0.0), _KIND_ORDER.get(c.get("kind", "page"), 9), c["url"]),
    )
    doc_cap = max(1, limit // 4)
    selected: list[dict] = []
    docs = 0
    for item in ordered:
        if len(selected) >= limit:
            break
        if item.get("kind") == "document":
            if docs >= doc_cap:
                continue
            docs += 1
        selected.append(item)
    return selected


# --------------------------------------------------------------------------
# Main orchestration
# --------------------------------------------------------------------------

def _provider_candidates(
    provider_result: dict,
    official_domains: list[str],
    *,
    limit: int,
) -> tuple[list[dict], list[dict]]:
    sources: list[dict] = []
    candidates: list[dict] = []
    name = str(provider_result.get("name") or "provider")
    rows = (provider_result.get("results") or [])[: min(MAX_PROVIDER_RESULTS, max(1, limit))]
    for rank, row in enumerate(rows):
        url = canonical_url(str(row.get("url") or ""))
        if not url:
            continue
        title = _one_line(row.get("title"), 180)
        snippet = _one_line(row.get("snippet"), 240)
        domain = site_key(_host(url))
        on_official = bool(domain and domain in official_domains)
        cls = classify_link(url, title, same_site=True)
        kw = _keyword_score(url, title)
        if cls is None:
            cls = {
                "kind": "page", "category": kw["category"] or "web", "score": max(kw["score"], 0.5),
                "keywords": kw["keywords"], "downloadable": True, "download_mode": "embedded",
                "media_kind": None, "note": None,
            }
        if on_official:
            conf = round(min(0.92, 0.72 + 0.05 * min(float(cls.get("score") or 0.0), 4.0)), 2)
        else:
            conf = round(max(0.3, min(0.7, 0.45 - 0.02 * rank + 0.03 * min(float(cls.get("score") or 0.0), 4.0))), 2)
        kw_text = ", ".join(cls.get("keywords") or kw["keywords"] or []) or cls.get("category") or "web"
        reason = f"{name} search result #{rank + 1}"
        if on_official:
            reason += " · official domain match"
        reason += f": matched {kw_text}"
        cand = _make_candidate(
            url, cls, title=title or "", confidence=conf, reason=reason,
            found_on=f"{name} search provider", source_type="search", official=on_official,
        )
        if snippet:
            cand["snippet"] = snippet
        candidates.append(cand)
        source = {
            "type": "web_result", "url": url, "title": title or _title_from_url(url),
            "confidence": round(conf, 2),
            "reason": f"{name} search result #{rank + 1}" + (" (official domain match)" if on_official else ""),
            "official": on_official,
        }
        if snippet:
            source["snippet"] = snippet
        sources.append(source)
    return sources, candidates


def research(
    subject: str,
    *,
    limit: int = DEFAULT_LIMIT,
    timeout: float = DEFAULT_TIMEOUT,
    inspect_pages: int = DEFAULT_INSPECT_PAGES,
    env: Optional[dict] = None,
    fetcher: Optional[Fetcher] = None,
) -> dict:
    """Resolve an entity and discover official sources and page/media candidates.

    Never raises for network/API failures: every failure is recorded in
    ``payload["errors"]`` and the remaining stages continue.
    """
    started = time.time()
    subject = _one_line(subject)
    if not subject:
        raise ValueError("research subject must not be empty")
    limit = max(1, min(MAX_LIMIT, int(limit)))
    try:
        timeout = max(1.0, min(60.0, float(timeout)))
    except (TypeError, ValueError):
        timeout = float(DEFAULT_TIMEOUT)
    try:
        inspect_total = max(0, min(MAX_INSPECT_TOTAL, int(inspect_pages)))
    except (TypeError, ValueError):
        inspect_total = DEFAULT_INSPECT_PAGES
    env_map = os.environ if env is None else env
    fetcher = fetcher or Fetcher(timeout=timeout)
    errors: list[dict] = []
    provider_config = detect_provider(env_map)

    # Entity resolution and the optional provider run concurrently.
    entity: dict = {"subject": subject, "name": subject, "resolved": False}
    entity_sources: list[dict] = []
    site_inputs: list[dict] = []
    provider_result: dict
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        entity_future = pool.submit(resolve_entity, subject, fetcher, errors=errors)
        provider_future = pool.submit(run_search_provider, provider_config, subject, limit, timeout)
        try:
            entity, entity_sources, site_inputs = entity_future.result()
        except Exception as exc:  # noqa: BLE001 - defensive: resolve_entity catches its own errors
            errors.append({"source": "entity", "message": str(exc)[:300]})
        try:
            provider_result = provider_future.result()
        except Exception as exc:  # noqa: BLE001
            provider_result = {
                "name": (provider_config or {}).get("name"), "enabled": bool(provider_config),
                "query": subject, "results": [], "error": str(exc)[:300],
            }
    if provider_result.get("error"):
        errors.append({"source": f"provider:{provider_result.get('name') or 'search'}", "message": str(provider_result["error"])[:300]})

    label = str(entity.get("name") or subject)
    official_domains = list(entity.get("official_domains") or [])
    sources: list[dict] = list(entity_sources)
    all_candidates: list[dict] = []

    # Probe official sites (bounded concurrency; one-hop inspection split across sites).
    site_inputs = site_inputs[:MAX_SITES]
    sites: list[dict] = []
    if site_inputs:
        count = len(site_inputs)
        base_quota, extra = divmod(inspect_total, count)
        quotas = [base_quota + (1 if idx < extra else 0) for idx in range(count)]

        def run_probe(idx: int) -> dict:
            item = site_inputs[idx]
            return probe_site(
                item["url"], fetcher, inspect_quota=quotas[idx],
                source=str(item.get("source") or "wikidata_p856"),
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, count)) as pool:
            futures = [pool.submit(run_probe, idx) for idx in range(count)]
            for future in futures:
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001 - one site must not sink the rest
                    errors.append({"source": "research:site", "message": f"probe failed: {str(exc)[:240]}"})
                    continue
                sites.append(result["site"])
                all_candidates.extend(result["candidates"])
                errors.extend(result["errors"])

    # Merge official profiles discovered on probed sites into sources.
    known_urls = {_dedupe_key(str(item.get("url") or "")) for item in sources if item.get("url")}
    known_profiles = {
        (str(item.get("type") or "").lower(), str(item.get("handle") or "").lstrip("@").lower())
        for item in sources if item.get("handle")
    }
    for site in sites:
        for profile in site.get("profiles") or []:
            url = canonical_url(str(profile.get("url") or ""))
            if not url or _dedupe_key(url) in known_urls:
                continue
            handle_key = (str(profile.get("platform") or "").lower(), str(profile.get("handle") or "").lstrip("@").lower())
            if handle_key in known_profiles:
                continue
            known_urls.add(_dedupe_key(url))
            known_profiles.add(handle_key)
            pretty = _platform_label(profile["platform"])
            handle_text = str(profile.get("handle") or "").strip()
            source = {
                "type": profile["platform"], "url": url,
                "title": f"{pretty} profile ({handle_text})" if handle_text else f"{pretty} profile",
                "confidence": 0.84,
                "reason": f"{pretty} profile linked from probed site {site.get('domain') or site.get('url')}",
                "official": bool(site.get("source") != "wikipedia_external_links"),
                "handle": profile.get("handle"),
            }
            sources.append(source)

    # Optional search-provider leads.
    if provider_result.get("results"):
        web_sources, web_candidates = _provider_candidates(provider_result, official_domains, limit=limit)
        sources.extend(web_sources)
        all_candidates.extend(web_candidates)

    ranked = rank_candidates(all_candidates, limit)

    type_order = {
        "official_website": 0, "probable_official_website": 1, "wikipedia": 2, "wikidata": 3,
        "youtube": 4, "x": 5, "instagram": 6, "facebook": 7, "tiktok": 8, "linkedin": 9,
        "threads": 10, "vimeo": 11, "twitch": 12, "dailymotion": 13, "web_result": 20,
    }
    sources.sort(key=lambda item: (-float(item.get("confidence") or 0.0), type_order.get(str(item.get("type") or ""), 15), str(item.get("url") or "")))

    pages_inspected = sum(len(site.get("pages_inspected") or []) for site in sites)
    sitemaps_parsed = sum(1 for site in sites for sm in (site.get("sitemaps") or []) if not sm.get("error"))
    feeds_parsed = sum(1 for site in sites for feed in (site.get("feeds") or []) if not feed.get("error"))
    payload = {
        "subject": subject,
        "generated_at": utc_now(),
        "entity": entity,
        "sources": sources,
        "sites": sites,
        "candidates": ranked,
        "provider": {
            "name": provider_result.get("name"),
            "enabled": bool(provider_result.get("enabled")),
            "query": provider_result.get("query"),
            "results_count": len(provider_result.get("results") or []),
            "error": provider_result.get("error"),
            "note": provider_result.get("note"),
        },
        "errors": errors,
        "limits": {
            "candidates": limit,
            "timeout_s": timeout,
            "inspect_pages": inspect_total,
            "max_sites": MAX_SITES,
            "max_sitemap_docs_per_site": MAX_SITEMAP_DOCS_PER_SITE,
            "max_feeds_per_site": MAX_FEEDS_PER_SITE,
            "max_html_bytes": HTML_MAX_BYTES,
            "max_xml_bytes": XML_MAX_BYTES,
        },
        "stats": {
            "http_requests": fetcher.http_requests,
            "bytes_read": fetcher.bytes_read,
            "pages_inspected": pages_inspected,
            "sitemaps_parsed": sitemaps_parsed,
            "feeds_parsed": feeds_parsed,
            "elapsed_ms": int((time.time() - started) * 1000),
        },
    }
    return payload


# --------------------------------------------------------------------------
# Markdown rendering
# --------------------------------------------------------------------------

def _md_heading(level: int, text: str) -> str:
    return "#" * max(1, min(6, level)) + " " + text


def render_markdown(
    payload: dict,
    heading_level: int = 2,
    include_errors: bool = True,
    compact: bool = False,
) -> str:
    """Render a research payload as Markdown."""
    level = max(1, min(5, int(heading_level)))
    subject = payload.get("subject") or "subject"
    entity = payload.get("entity") or {}
    sources = payload.get("sources") or []
    sites = payload.get("sites") or []
    candidates = payload.get("candidates") or []
    errors = payload.get("errors") or []
    provider = payload.get("provider") or {}
    lines: list[str] = []
    lines.append(_md_heading(level, f"Research — {subject}"))
    lines.append("")
    name = entity.get("name") or subject
    bits = []
    if entity.get("description"):
        bits.append(_one_line(entity["description"], 200))
    if not entity.get("resolved", False):
        bits.append("entity not resolved")
    lines.append(f"**Entity:** {name}" + (f" — {' · '.join(bits)}" if bits else ""))
    if entity.get("summary"):
        lines.append("")
        lines.append(_one_line(entity["summary"], 420))
    links: list[str] = []
    wiki = entity.get("wikipedia") or {}
    if wiki.get("url"):
        links.append(f"Wikipedia: {wiki['url']}")
    wd = entity.get("wikidata") or {}
    if wd.get("url"):
        links.append(f"Wikidata: {wd['url']}")
    if entity.get("official_website"):
        links.append(f"Official website: {entity['official_website']}")
    if (entity.get("youtube") or {}).get("url"):
        links.append(f"YouTube: {entity['youtube']['url']}")
    social_bits = [f"{item.get('platform')} ({item.get('handle')})" for item in entity.get("social") or []]
    if social_bits:
        links.append("Social: " + ", ".join(social_bits[:8]))
    if links:
        lines.append("")
        for link in links:
            lines.append(f"- {link}")
    aliases = entity.get("aliases") or []
    if aliases and not compact:
        lines.append(f"- Also known as: {', '.join(aliases[:8])}")
    alternatives = entity.get("alternatives") or []
    if alternatives:
        alt = "; ".join(f"{item.get('title')}" + (f" ({_one_line(item.get('description'), 80)})" if item.get("description") else "") for item in alternatives[:3])
        lines.append(f"- Other Wikipedia matches: {alt}")
    lines.append("")

    lines.append(_md_heading(level + 1, f"Official sources ({len(sources)})"))
    lines.append("")
    if sources:
        for item in sources:
            tag = item.get("type") or "source"
            title = _one_line(item.get("title"), 90)
            title_part = f" — {title}" if title else ""
            lines.append(
                f"- **{tag}** · confidence {float(item.get('confidence') or 0):.2f}{title_part} — {item.get('reason') or 'discovered source'}"
            )
            lines.append(f"  {item.get('url')}")
    else:
        lines.append("_No official sources resolved._")
    lines.append("")

    lines.append(_md_heading(level + 1, f"Page & media candidates ({len(candidates)})"))
    lines.append("")
    if candidates:
        for number, item in enumerate(candidates, 1):
            meta = [str(item.get("kind") or "page"), str(item.get("category") or "")]
            meta = [part for part in meta if part]
            flags = []
            if item.get("official"):
                flags.append("official site")
            if item.get("downloadable"):
                flags.append("downloadable")
            title = _one_line(item.get("title"), 120) or item.get("url")
            lines.append(
                f"{number}. **{title}** — {' · '.join(meta)} · confidence {float(item.get('confidence') or 0):.2f}"
                + (f" · {', '.join(flags)}" if flags else "")
            )
            lines.append(f"   {item.get('url')}")
            lines.append(f"   Why: {item.get('reason') or 'discovered'}" + (f" (found on {item.get('found_on')})" if item.get("found_on") else ""))
            if item.get("note"):
                lines.append(f"   Note: {item['note']}")
            if item.get("license_url"):
                lines.append(f"   Licence link detected: {item['license_url']}")
            if item.get("snippet") and not compact:
                lines.append(f"   Snippet: {_one_line(item['snippet'], 160)}")
            if item.get("also_found_via") and not compact:
                lines.append(f"   Also found via: {'; '.join(item['also_found_via'][:2])}")
    else:
        lines.append("_No page or media candidates discovered._")
    lines.append("")

    if sites:
        lines.append(_md_heading(level + 1, f"Sites probed ({len(sites)})"))
        lines.append("")
        for site in sites:
            status = "error: " + str(site.get("error")) if site.get("error") else (
                f"{len([s for s in site.get('sitemaps') or [] if not s.get('error')])} sitemap(s), "
                f"{len([f for f in site.get('feeds') or [] if not f.get('error')])} feed(s), "
                f"{len(site.get('pages_inspected') or [])} page(s) inspected"
            )
            origin = f" ({site.get('source')})" if site.get("source") else ""
            lines.append(f"- {site.get('final_url') or site.get('url')} — {status}{origin}")
            if not compact:
                for sm in site.get("sitemaps") or []:
                    if sm.get("error"):
                        lines.append(f"  - sitemap {sm.get('url')}: error — {sm.get('error')}")
                    else:
                        lines.append(f"  - sitemap {sm.get('url')}: {sm.get('type')}, {sm.get('urls', 0)} URL(s) — {sm.get('found_via')}")
                for feed in site.get("feeds") or []:
                    if feed.get("error"):
                        lines.append(f"  - feed {feed.get('url')}: error — {feed.get('error')}")
                    else:
                        lines.append(f"  - feed {feed.get('url')}: {feed.get('type')}, {feed.get('items', 0)} item(s) — {feed.get('found_via')}")
                for page in site.get("pages_inspected") or []:
                    if page.get("error"):
                        lines.append(f"  - inspected {page.get('url')}: error — {page.get('error')}")
                    else:
                        lines.append(f"  - inspected {page.get('url')}: {page.get('embedded_found', 0)} embedded candidate(s)" + (f", licence link {page.get('license_url')}" if page.get("license_url") else ""))
                for skipped in site.get("skipped") or []:
                    lines.append(f"  - skipped {skipped.get('url')}: {skipped.get('reason')}")
        lines.append("")

    if provider and (provider.get("enabled") or provider.get("note")):
        if provider.get("error"):
            lines.append(f"Search provider: **{provider.get('name')}** — error: {provider.get('error')}")
        elif provider.get("enabled"):
            lines.append(f"Search provider: **{provider.get('name')}** — {provider.get('results_count', 0)} lead(s) merged")
        elif not compact:
            lines.append(f"Search provider: none configured (keyless mode). {provider.get('note') or ''}".rstrip())
        lines.append("")

    if include_errors and errors:
        lines.append(_md_heading(level + 1, f"Errors ({len(errors)})"))
        lines.append("")
        for error in errors:
            lines.append(f"- {error.get('source') or 'error'}: {error.get('message') or ''}")
        lines.append("")

    lines.append(
        "Confidence and discovery reasons describe how a candidate was found, not who owns it or whether it may be reused. "
        "Source Anything records licence signals only and grants no licence — verify rights and terms at the source; the user is responsible."
    )
    return "\n".join(lines).rstrip()


# --------------------------------------------------------------------------
# CLI (standalone use of research.py)
# --------------------------------------------------------------------------

def cmd_research(args: argparse.Namespace) -> int:
    subject = " ".join(args.subject).strip()
    try:
        payload = research(subject, limit=args.limit)
    except ValueError as exc:
        print(f"[research] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[research] research failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(payload))
    if payload.get("errors") and not payload.get("candidates") and not payload.get("sources"):
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="research.py",
        description="Resolve a subject via Wikipedia/Wikidata and discover official sites, press/media pages and candidates.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_research = sub.add_parser("research", help="resolve an entity and discover official media sources")
    p_research.add_argument("subject", nargs="+", help="subject, e.g. \"Lewis Hamilton\"")
    p_research.add_argument("--limit", type=int, default=DEFAULT_LIMIT, metavar="N", help="max candidates returned, 1-50 (default: 12)")
    p_research.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_research.set_defaults(func=cmd_research)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] not in ("research", "-h", "--help"):
        # Allow `python3 research.py "Subject" [--limit N] [--json]` as a shortcut.
        sys.argv.insert(1, "research")
    sys.exit(main())

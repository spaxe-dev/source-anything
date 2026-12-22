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
    research(subject, limit=12, timeout=10, inspect_pages=3, env=None,
             entity_override=None, probe_probable_official=False)
    resolve_entity(subject, fetcher, errors=None, entity_override=None) -> (entity, sources, site_inputs)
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
import difflib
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

__version__ = "0.3.0"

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
SITEMAP_MAX_BYTES = 1_000_000
ROBOTS_MAX_BYTES = 262_144
JSON_MAX_BYTES = 4_000_000
PROVIDER_MAX_BYTES = 1_500_000

MAX_SITES = 3
MAX_INSPECT_TOTAL = 3
MAX_PROBE_FAILURES = 2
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
MAX_PROVIDER_RESULTS = 20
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

# --------------------------------------------------------------------------
# Query intent, token matching, relevance and auto-download gating
# --------------------------------------------------------------------------

_STOP_WORDS = {
    "the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "but", "with", "from",
    "by", "as", "is", "are", "was", "were", "be", "been", "being", "this", "that", "these",
    "those", "it", "its", "their", "his", "her", "our", "your", "my", "vs", "versus", "v",
    "de", "la", "le", "el", "les", "des", "du", "und", "der", "die", "das", "about", "into",
    "over", "under", "after", "before", "during", "via", "per",
}

_MEDIA_GENERIC_WORDS = {
    "b", "roll", "broll", "footage", "video", "videos", "clip", "clips", "stock", "background",
    "backgrounds", "aesthetic", "ambient", "royalty", "free", "hd", "4k", "uhd", "ultra", "high",
    "resolution", "film", "films", "movie", "movies", "scene", "scenes", "generic", "overlay",
    "intro", "outro", "bumper", "copyright", "green", "screen",
}

_MONTH_WORDS = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec",
}

_EVENT_WORDS = {
    "protest", "protests", "protester", "protesters", "election", "elections", "strike",
    "strikes", "attack", "attacks", "war", "wars", "crisis", "crises", "landing", "landings",
    "launch", "launches", "summit", "summits", "conference", "festival", "festivals",
    "championship", "championships", "final", "finals", "semifinal", "quarterfinal", "match",
    "matches", "game", "games", "olympics", "olympic", "cup", "premiere", "premieres", "release",
    "releases", "rally", "rallies", "riot", "riots", "march", "marches", "demonstration",
    "demonstrations", "explosion", "explosions", "blast", "bombing", "crash", "earthquake",
    "hurricane", "cyclone", "storm", "wildfire", "flood", "floods", "shooting", "trial",
    "hearing", "vote", "votes", "poll", "polls", "debate", "speech", "visit", "tour", "concert",
    "ceremony", "funeral", "parade", "invasion", "ceasefire", "sanctions", "tariff", "tariffs",
    "inflation", "breaking", "news", "latest", "today", "yesterday", "tomorrow", "live",
    "update", "updates",
}

_NEWS_CUE_WORDS = {
    "breaking", "news", "latest", "today", "yesterday", "tomorrow", "live", "update", "updates",
}

# Event words that commonly denote a named historical occurrence (disaster, mission,
# battle, ...), used to tell "1906 San Francisco earthquake"-style historical event
# requests apart from vague breaking-news queries. Ambiguous news words such as
# "protest" or "strike" stay out so live-news requests keep skipping entity resolution.
_HISTORICAL_EVENT_WORDS = {
    "earthquake", "earthquakes", "hurricane", "hurricanes", "cyclone", "cyclones", "typhoon",
    "typhoons", "tsunami", "tsunamis", "wildfire", "wildfires", "flood", "floods", "eruption",
    "eruptions", "disaster", "disasters", "landing", "landings", "moonwalk", "moonwalks",
    "launch", "launches", "mission", "missions", "spaceflight", "spaceflights", "expedition",
    "expeditions", "battle", "battles", "siege", "sieges", "massacre", "massacres", "bombing",
    "bombings", "attack", "attacks", "assassination", "assassinations", "crash", "crashes",
    "shooting", "shootings", "explosion", "explosions", "war", "wars", "revolution",
    "revolutions", "uprising", "uprisings", "coup", "coups", "treaty", "treaties",
    "coronation", "coronations", "pandemic", "pandemics", "epidemic", "epidemics", "famine",
    "famines", "drought", "droughts", "olympics", "championship", "championships", "final",
    "finals", "premiere", "premieres", "release", "releases",
}

_EVENT_SUITABLE_RE = re.compile(
    r"\b(?:earthquakes?|disasters?|hurricanes?|cyclones?|typhoons?|tsunamis?|tornadoes?|wildfires?|"
    r"floods?|eruptions?|famines?|droughts?|pandemics?|epidemics?|storms?|fires?|battles?|wars?|"
    r"sieges?|massacres?|bombings?|attacks?|shootings?|assassinations?|coups?|revolutions?|"
    r"uprisings?|rebellions?|expeditions?|missions?|spaceflights?|landings?|moonwalks?|launches?|"
    r"flights?|voyages?|elections?|referendums?|summits?|conferences?|treaties?|crises?|"
    r"recessions?|crashes?|accidents?|explosions?|derailments?|sinkings?|trials?|hearings?|"
    r"coronations?|funerals?|premieres?|releases?|olympics?|championships?|tournaments?|"
    r"competitions?|films?|movies?|documentaries?|albums?|events?|incidents?|tragedies?)\b",
    re.IGNORECASE,
)

_EVENT_UNSUITABLE_DESC_RE = re.compile(
    r"\b(?:football club|soccer club|sports club|association football|footballer|soccer player|"
    r"rugby club|rugby league club|basketball team|baseball team|ice hockey team|political party|"
    r"company|corporation|organization|organisation|non-profit|university|college|band|"
    r"musical group|record label|newspaper|magazine|website|video game|airline|broadcaster|"
    r"television network|publisher|record producer)\b",
    re.IGNORECASE,
)

_EVENT_PERSON_DESC_RE = re.compile(
    r"\b(?:actor|actress|politician|singer|musician|footballer|soccer player|athlete|astronaut|"
    r"racing driver|businessman|businesswoman|entrepreneur|writer|author|journalist|director|"
    r"producer|rapper|comedian|model|monarch|king|queen|emperor|empress|soldier|scientist)\b",
    re.IGNORECASE,
)

_YEAR_TOKEN_RE = re.compile(r"^(?:1[5-9]\d{2}|20\d{2})$")

_GENERIC_QUERY_PHRASES: list[tuple[str, ...]] = [
    ("b", "roll"), ("broll",), ("footage",), ("stock", "footage"), ("stock", "video"),
    ("video", "clip"), ("clips",), ("clip",), ("background", "video"), ("background", "footage"),
    ("aerial", "footage"), ("generic",), ("no", "copyright"), ("copyright", "free"),
    ("royalty", "free"), ("green", "screen"), ("aesthetic",), ("ambient",), ("overlay",),
]

_SCENE_WORDS = {
    "rainy", "rain", "raining", "snowy", "snow", "snowing", "sunny", "sunset", "sunrise",
    "foggy", "fog", "night", "nighttime", "aerial", "drone", "timelapse", "city", "street",
    "streets", "traffic", "skyline", "crowd", "stadium", "forest", "beach", "mountain",
    "mountains", "ocean", "waves", "clouds", "neon", "lights", "office", "coffee", "typing",
    "walking", "running", "people", "road", "highway", "river", "park", "nature", "urban",
    "downtown",
}

_TYPE_HINTS: list[tuple[str, tuple[str, ...]]] = [
    (r"\b(?:football club|soccer club|club)\b", ("football", "soccer", "club", "association football")),
    (r"\b(?:footballer|soccer player)\b", ("footballer", "football", "soccer", "player")),
    (r"\b(?:film|movie)\b", ("film", "movie", "directed", "starring")),
    (r"\b(?:actor|actress)\b", ("actor", "actress", "film", "television")),
    (r"\b(?:singer|musician|rapper)\b", ("singer", "musician", "rapper", "band")),
    (r"\b(?:band|music group)\b", ("band", "musical", "rock", "pop", "group")),
    (r"\balbum\b", ("album", "studio album", "record")),
    (r"\b(?:song|single)\b", ("song", "single", "track")),
    (r"\bcity\b", ("city", "town", "municipality", "metropolis")),
    (r"\bcountry\b", ("country", "nation", "state", "republic", "kingdom")),
    (r"\b(?:company|corporation|brand)\b", ("company", "corporation", "brand", "firm", "business", "manufacturer")),
    (r"\bteam\b", ("team", "club", "franchise", "squad")),
    (r"\b(?:spacecraft|mission|rover)\b", ("spacecraft", "mission", "rover", "spaceflight", "space probe", "lunar", "satellite")),
    (r"\b(?:robot|robots)\b", ("robot", "robotics", "humanoid", "automaton")),
    (r"\bbridge\b", ("bridge", "crossing", "viaduct")),
    (r"\briver\b", ("river", "stream", "waterway")),
    (r"\b(?:university|college)\b", ("university", "college", "institute", "school")),
    (r"\b(?:tv series|television series|series)\b", ("series", "television", "tv", "program")),
    (r"\b(?:video game|game)\b", ("game", "video game", "developed", "published")),
    (r"\b(?:book|novel)\b", ("book", "novel", "written", "author")),
]

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_DATE_RE = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b")


def _raw_tokens(text: Any) -> list[str]:
    return re.findall(r"[a-z0-9]+", urllib.parse.unquote(str(text or "")).lower())


def _meaningful_tokens(text: Any) -> list[str]:
    return [tok for tok in _raw_tokens(text) if len(tok) > 1 and tok not in _STOP_WORDS]


def _tokens_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a.isdigit() or b.isdigit():
        return a == b
    if min(len(a), len(b)) >= 4 and (a in b or b in a):
        return True
    if min(len(a), len(b)) >= 4:
        return difflib.SequenceMatcher(None, a, b).ratio() >= 0.82
    return False


def _text_matches_token(text: Any, token: str) -> bool:
    if not token:
        return False
    raw = urllib.parse.unquote(str(text or "")).lower()
    if any(_tokens_match(token, tok) for tok in _raw_tokens(raw)):
        return True
    compact = re.sub(r"[^a-z0-9]+", "", raw)
    return len(token) >= 4 and token in compact


def _matches_any_token(texts: list[Any], tokens: set[str]) -> list[str]:
    matched: list[str] = []
    for token in sorted(tokens):
        if any(_text_matches_token(text, token) for text in texts if text):
            matched.append(token)
    return matched


def classify_subject(subject: str) -> dict:
    """Classify a research subject as entity, event, generic media or URL.

    Event subjects are split into ``historical_named`` (an explicit historical
    year or historical event term with a named phrase; resolution is attempted
    with strict exact/near-exact event-type acceptance) and ``vague_news``
    (recent news events/protests/strikes; skipped without entity resolution).
    Generic/b-roll requests are never resolved to a bare Wikipedia entity and
    do not trigger official-site probing; they return provider leads only.
    """
    text = _one_line(subject)
    if _is_http_url(text):
        return {"type": "url", "reasons": ["subject is an HTTP(S) URL"], "tokens": []}
    lower = text.lower()
    tokens = _raw_tokens(lower)
    token_set = set(tokens)
    norm = " " + " ".join(tokens) + " "
    generic_reasons: list[str] = []
    for phrase in _GENERIC_QUERY_PHRASES:
        if (" " + " ".join(phrase) + " ") in norm:
            generic_reasons.append("generic media phrase: " + " ".join(phrase))
            break
    scene_hits = sorted(token_set & _SCENE_WORDS)
    if (
        not generic_reasons
        and len(scene_hits) >= 2
        and not _YEAR_RE.search(lower)
        and not (token_set & _EVENT_WORDS)
    ):
        generic_reasons.append("generic scene description: " + ", ".join(scene_hits[:4]))
    if generic_reasons:
        return {"type": "generic", "reasons": generic_reasons, "tokens": tokens}
    event_reasons: list[str] = []
    year_match = _YEAR_RE.search(lower)
    if year_match:
        event_reasons.append(f"year {year_match.group(0)}")
    months = sorted(token_set & _MONTH_WORDS)
    if months:
        event_reasons.append("month " + months[0])
    if _DATE_RE.search(lower):
        event_reasons.append("calendar date")
    event_hits = sorted(token_set & _EVENT_WORDS)
    if event_hits:
        event_reasons.append("event/news term: " + ", ".join(event_hits[:3]))
    if event_reasons:
        current_year = datetime.now(timezone.utc).year
        year_value = int(year_match.group(0)) if year_match else None
        dated_recent = bool(months or _DATE_RE.search(lower)) and year_value is not None and year_value >= current_year - 1
        news_cues = sorted(token_set & _NEWS_CUE_WORDS)
        historical_terms = sorted(token_set & _HISTORICAL_EVENT_WORDS)
        historical_year = year_value is not None and year_value <= current_year - 1 and not dated_recent
        named_historical = (not dated_recent) and (
            historical_year or (bool(historical_terms) and not news_cues)
        )
        return {
            "type": "event",
            "reasons": event_reasons,
            "tokens": tokens,
            "event_class": "historical_named" if named_historical else "vague_news",
            "resolution_candidate": named_historical,
        }
    return {"type": "entity", "reasons": ["named entity/topic query"], "tokens": tokens}


def _relevance_tokens(subject: str, entity: Optional[dict] = None) -> set[str]:
    texts = [subject]
    if isinstance(entity, dict):
        texts.append(str(entity.get("name") or ""))
        texts.extend(str(alias) for alias in (entity.get("aliases") or []))
    tokens: set[str] = set()
    for text in texts:
        for tok in _meaningful_tokens(text):
            if tok in _MEDIA_GENERIC_WORDS or tok in _EVENT_WORDS or tok in _MONTH_WORDS:
                continue
            if tok.isdigit() and len(tok) < 3:
                continue
            if len(tok) < 2:
                continue
            tokens.add(tok)
    return tokens


def candidate_relevance(candidate: dict, entity: Optional[dict], subject: str) -> dict:
    """Judge whether a candidate's preserved title/origin evidence matches the subject."""
    entity = entity if isinstance(entity, dict) else {}
    if entity.get("query_type") == "url" and entity.get("resolved"):
        subject_host = _host(str(entity.get("official_website") or ""))
        cand_hosts = {_host(str(candidate.get("url") or "")), _host(str(candidate.get("found_on") or ""))}
        if subject_host and subject_host in cand_hosts:
            return {"relevant": True, "matched_tokens": ["subject_url"], "basis": "explicit URL subject"}
        return {"relevant": False, "matched_tokens": [], "basis": "not on the explicit subject URL host"}
    tokens = _relevance_tokens(subject, entity)
    if not tokens:
        return {"relevant": False, "matched_tokens": [], "basis": "no meaningful subject tokens"}
    texts = [
        candidate.get("title") or "",
        candidate.get("page_title") or "",
        candidate.get("url") or "",
        candidate.get("found_on") or "",
    ]
    matched = _matches_any_token(texts, tokens)
    return {
        "relevant": bool(matched),
        "matched_tokens": matched,
        "basis": "title/origin tokens match subject" if matched else "no subject token in title, page title, URL or origin",
    }


_INSTITUTIONAL_SUFFIXES = (
    ".gov", ".gov.uk", ".gov.au", ".gov.ca", ".gov.in", ".gov.br", ".gov.sg", ".gov.cn",
    ".go.jp", ".go.kr", ".gob.mx", ".go.id", ".gouv.fr", ".gv.at", ".admin.ch", ".gc.ca",
    ".edu", ".edu.au", ".ac.uk", ".ac.nz", ".mil", ".int", ".europa.eu",
)


def _is_institutional_host(host: str) -> bool:
    host = (host or "").lower().strip(".")
    return bool(host) and any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _INSTITUTIONAL_SUFFIXES)


def assess_auto_download(
    candidate: dict, entity: Optional[dict], subject: str, *, allow_probable_official_downloads: bool = False
) -> tuple[bool, list[str]]:
    """Automatic research downloads need credible official evidence AND a relevance match.

    With ``allow_probable_official_downloads=True`` subject-relevant media on a
    probed probable-official institutional (.gov/.edu/.mil/.int) host may be a
    download candidate even though ``official`` stays false and clear
    ``download_provenance`` is attached.
    """
    entity = entity if isinstance(entity, dict) else {}
    reasons: list[str] = []
    if not isinstance(candidate, dict):
        return False, ["not a candidate"]
    if not candidate.get("downloadable"):
        reasons.append("candidate is not downloadable")
    if candidate.get("kind") not in ("page", "media", "embed", "stream"):
        reasons.append(f"kind {candidate.get('kind')!r} is not auto-downloaded")
    query_type = entity.get("query_type")
    if query_type == "generic":
        reasons.append("generic query: leads only, no entity resolution")
    elif query_type == "event":
        historical_resolved = bool(entity.get("resolved")) and entity.get("event_class") == "historical_named"
        if not historical_resolved:
            reasons.append("event/news query: leads only, no entity resolution")
    elif entity and not entity.get("resolved", False):
        reasons.append("entity is not resolved")
    site_source = candidate.get("site_source")
    candidate_host = _host(str(candidate.get("url") or "")) or _host(str(candidate.get("found_on") or ""))
    probable_opt_in = bool(
        allow_probable_official_downloads
        and not candidate.get("official")
        and site_source == "wikipedia_external_links"
        and _is_institutional_host(candidate_host)
    )
    if not candidate.get("official") and not probable_opt_in:
        reasons.append("no confirmed official-site evidence")
    if site_source == "wikipedia_external_links" and not probable_opt_in:
        reasons.append("fallback Wikipedia external-link domain is not confirmed official")
    relevance = candidate.get("relevance") or candidate_relevance(candidate, entity, subject)
    if not relevance.get("relevant"):
        reasons.append("subject/relevance match failed")
    return (not reasons), reasons


def _annotate_candidates(
    candidates: list[dict], entity: Optional[dict], subject: str, *,
    allow_probable_official_downloads: bool = False,
) -> None:
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        relevance = candidate_relevance(candidate, entity, subject)
        candidate["relevance"] = relevance
        allowed, reasons = assess_auto_download(
            candidate, entity, subject,
            allow_probable_official_downloads=allow_probable_official_downloads,
        )
        candidate["auto_download"] = bool(allowed)
        candidate["role"] = "download_candidate" if allowed else "lead"
        candidate["auto_download_reason"] = None if allowed else "; ".join(reasons)
        if (
            allowed
            and not candidate.get("official")
            and candidate.get("site_source") == "wikipedia_external_links"
        ):
            host = _host(str(candidate.get("url") or "")) or _host(str(candidate.get("found_on") or ""))
            candidate["probable_official_download_opt_in"] = True
            candidate["download_provenance"] = {
                "official": False,
                "site_source": "wikipedia_external_links",
                "probable_official": True,
                "host": host,
                "opt_in": "--allow-probable-official-downloads",
                "note": (
                    "Subject-relevant media from a probed probable-official institutional host; "
                    "official status is NOT confirmed — verify identity, rights and frames."
                ),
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
        if host == "player.vimeo.com" and segments and segments[0] == "video" and len(segments) >= 2 and segments[1].isdigit():
            single = True
        elif segments and segments[0].isdigit():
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


def _origin(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return ""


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
    site_source: Optional[str] = None,
    page_title: Optional[str] = None,
    page_origin: Optional[str] = None,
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
        "site_source": site_source,
        "page_title": _truncate(page_title, 160) if page_title else None,
        "page_origin": page_origin or (_origin(found_on or "") or None),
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


_SOCIAL_PROFILE_PLATFORMS = (
    "x", "instagram", "facebook", "tiktok", "linkedin", "threads", "vimeo", "twitch", "dailymotion",
)


def _sync_entity_profiles(entity: dict, sources: list[dict]) -> None:
    """Keep entity.youtube / entity.social consistent with resolved sources."""
    yt = entity.get("youtube")
    socials: list[dict] = list(entity.get("social") or [])
    seen_social: set[tuple[str, str]] = set()
    for item in socials:
        if isinstance(item, dict) and item.get("handle"):
            seen_social.add((str(item.get("platform") or "").lower(), str(item["handle"]).lstrip("@").lower()))
    for source in sources or []:
        if not isinstance(source, dict):
            continue
        url = canonical_url(str(source.get("url") or ""))
        if not url:
            continue
        profile = profile_from_url(url)
        stype = str(source.get("type") or "").lower()
        if stype == "youtube" or (profile and profile.get("platform") == "youtube"):
            handle = (profile or {}).get("handle") or source.get("handle")
            if not (isinstance(yt, dict) and (yt.get("url") or yt.get("channel_id"))):
                channel_id = None
                if handle and str(handle).startswith("UC") and "/channel/" in url:
                    channel_id = str(source.get("handle") or handle)
                    handle = None
                yt = {"channel_id": channel_id, "handle": handle, "url": url}
                entity["youtube"] = yt
            elif isinstance(yt, dict) and not yt.get("handle") and handle:
                if "/channel/" not in url:
                    yt["handle"] = handle
            continue
        if profile:
            platform = str(profile.get("platform") or "").lower()
            handle = profile.get("handle")
            if platform in _SOCIAL_PROFILE_PLATFORMS and handle:
                key = (platform, str(handle).lstrip("@").lower())
                if key not in seen_social:
                    seen_social.add(key)
                    socials.append({"platform": platform, "handle": handle, "url": profile.get("url")})
    entity["social"] = socials


def _youtube_fallback_from_extlinks(extlinks: list[str], label: str) -> Optional[tuple[dict, dict]]:
    """Find a YouTube channel/profile in Wikipedia external links (no P2397 needed).

    Only recognises channel/profile URLs (``/channel/``, ``/c/``, ``/user/``,
    ``/@handle``) via :func:`profile_from_url`; single-video links and other
    social platforms are ignored. No YouTube page is fetched.
    """
    ranked: list[tuple[int, int, dict]] = []
    seen: set[str] = set()
    for index, raw in enumerate(extlinks or []):
        url = canonical_url(raw)
        if not url:
            continue
        profile = profile_from_url(url)
        if not profile or profile.get("platform") != "youtube":
            continue
        profile_url = canonical_url(str(profile.get("url") or ""))
        if not profile_url or profile_url in seen:
            continue
        seen.add(profile_url)
        handle = str(profile.get("handle") or "")
        if "/channel/" in profile_url:
            priority = 3
        elif "/@" in profile_url:
            priority = 2
        else:
            priority = 1
        ranked.append((priority, index, {"profile": profile, "url": profile_url, "handle": handle}))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (-item[0], item[1]))
    chosen = ranked[0][2]
    profile_url = chosen["url"]
    handle = chosen["handle"]
    channel_id = None
    entity_handle: Optional[str] = handle or None
    if handle and handle.startswith("UC") and "/channel/" in profile_url:
        channel_id = handle
        entity_handle = None
    youtube = {"channel_id": channel_id, "handle": entity_handle, "url": profile_url}
    source = {
        "type": "youtube",
        "url": profile_url,
        "title": f"{label or 'Entity'} on YouTube",
        "confidence": 0.72,
        "reason": "YouTube channel linked from Wikipedia external links (fallback; no Wikidata P2397)",
        "official": False,
        "handle": handle,
    }
    return youtube, source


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


def _parse_video_sitemap_node(node: ET.Element) -> dict:
    """Extract video metadata from one ``<video:video>`` sitemap entry."""
    player_loc = _child_text(node, "player_loc") or _attr(node, "player_loc") or _attr(node, "url")
    return {
        "title": _one_line(_child_text(node, "title") or "") or None,
        "content_loc": _child_text(node, "content_loc") or None,
        "player_loc": player_loc or None,
        "thumbnail_loc": _child_text(node, "thumbnail_loc") or None,
        "description": _one_line(_child_text(node, "description") or "", 400) or None,
        "duration": _child_text(node, "duration") or None,
        "publication_date": _child_text(node, "publication_date") or None,
    }


def _parse_urlset_entries(root: ET.Element) -> list[dict]:
    entries: list[dict] = []
    for child in list(root):
        if _localname(child.tag) != "url":
            continue
        loc = _child_text(child, "loc")
        if not loc:
            continue
        title = _child_text(child, "title")
        videos: list[dict] = []
        for sub in list(child):
            local = _localname(sub.tag)
            if local == "video":
                # Standard video sitemaps wrap fields in <video:video>; tolerate
                # direct <video:content_loc> etc. as well.
                candidates = [_parse_video_sitemap_node(sub)]
                for inner in list(sub):
                    if _localname(inner.tag) == "video":
                        candidates.append(_parse_video_sitemap_node(inner))
                for video in candidates:
                    if not (video.get("content_loc") or video.get("player_loc")):
                        continue
                    videos.append(video)
                    if not title and video.get("title"):
                        title = video["title"]
                    if len(videos) >= 8:
                        break
            elif local in ("news", "image"):
                for inner in sub.iter():
                    if _localname(inner.tag) == "title" and _one_line(inner.text or ""):
                        title = title or _one_line(inner.text)
                        break
        entries.append(
            {
                "loc": loc,
                "lastmod": _child_text(child, "lastmod"),
                "title": title,
                "videos": videos,
            }
        )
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
                "urls": [
                    {"loc": line, "lastmod": None, "title": None, "videos": []}
                    for line in lines[:MAX_SITEMAP_URLS]
                ],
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

_PROVIDER_NAMES = (
    "searxng", "brave", "tavily", "google_cse", "bing", "mojeek",
    "marginalia", "commoncrawl", "gdelt", "aggressive",
)
_DEFAULT_MARGINALIA_URL = "https://api.marginalia.nu/public/search"
_DEFAULT_MOJEEK_URL = "https://www.mojeek.com/search"
_DEFAULT_COMMONCRAWL_INDEX = "CC-MAIN-2025-30"
_DEFAULT_GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
_DEFAULT_AGGRESSIVE_SEARCH_URL = "https://html.duckduckgo.com/html/"


def _first_env(env: dict, *names: str) -> str:
    for name in names:
        value = str(env.get(name) or "").strip()
        if value:
            return value
    return ""


def detect_provider(env: Optional[dict] = None) -> Optional[dict]:
    """Read optional search-provider configuration from the environment.

    Default order (``auto``): SearXNG → Brave → Tavily → Google Programmable
    Search → Bing → Mojeek → Marginalia → Common Crawl → GDELT. Each backend is
    strictly optional and only enabled when its env vars are present (or it is
    explicitly selected with ``SOURCE_ANYTHING_SEARCH_PROVIDER``). The
    aggressive HTML fallback is never auto-selected; it requires the explicit
    ``--aggressive`` CLI opt-in or ``SOURCE_ANYTHING_SEARCH_PROVIDER=aggressive``.
    """
    env = os.environ if env is None else env
    choice = str(env.get("SOURCE_ANYTHING_SEARCH_PROVIDER") or "").strip().lower()
    if choice in ("none", "off", "disabled", "0", "false", "no"):
        return None
    configs: list[dict] = []
    searx_url = str(env.get("SOURCE_ANYTHING_SEARXNG_URL") or "").strip()
    if searx_url:
        configs.append({"name": "searxng", "base_url": searx_url})
    brave_key = _first_env(env, "SOURCE_ANYTHING_BRAVE_API_KEY", "BRAVE_API_KEY")
    if brave_key:
        configs.append({"name": "brave", "api_key": brave_key})
    tavily_key = _first_env(env, "SOURCE_ANYTHING_TAVILY_API_KEY", "TAVILY_API_KEY")
    if tavily_key:
        configs.append({"name": "tavily", "api_key": tavily_key})
    google_key = _first_env(env, "SOURCE_ANYTHING_GOOGLE_CSE_KEY", "GOOGLE_CSE_KEY", "GOOGLE_API_KEY")
    google_cx = _first_env(env, "SOURCE_ANYTHING_GOOGLE_CSE_CX", "GOOGLE_CSE_CX")
    if google_key or google_cx:
        cfg: dict = {"name": "google_cse", "api_key": google_key, "cx": google_cx}
        if not (google_key and google_cx):
            cfg["error"] = (
                "google_cse requires both SOURCE_ANYTHING_GOOGLE_CSE_KEY and "
                "SOURCE_ANYTHING_GOOGLE_CSE_CX"
            )
        configs.append(cfg)
    bing_key = _first_env(
        env, "SOURCE_ANYTHING_BING_API_KEY", "BING_SEARCH_V7_SUBSCRIPTION_KEY", "BING_API_KEY"
    )
    if bing_key:
        configs.append({"name": "bing", "api_key": bing_key, "base_url": str(env.get("SOURCE_ANYTHING_BING_URL") or "").strip() or None})
    mojeek_key = _first_env(env, "SOURCE_ANYTHING_MOJEEK_API_KEY", "MOJEEK_API_KEY")
    if mojeek_key:
        configs.append({
            "name": "mojeek",
            "api_key": mojeek_key,
            "base_url": str(env.get("SOURCE_ANYTHING_MOJEEK_URL") or "").strip() or _DEFAULT_MOJEEK_URL,
        })
    marginalia_url = str(env.get("SOURCE_ANYTHING_MARGINALIA_URL") or "").strip()
    marginalia_key = _first_env(env, "SOURCE_ANYTHING_MARGINALIA_API_KEY", "MARGINALIA_API_KEY")
    if marginalia_url or marginalia_key:
        configs.append({
            "name": "marginalia",
            "base_url": marginalia_url or _DEFAULT_MARGINALIA_URL,
            "api_key": marginalia_key or "public",
        })
    cc_index = _first_env(env, "SOURCE_ANYTHING_COMMONCRAWL_INDEX", "COMMONCRAWL_INDEX")
    if cc_index:
        configs.append({"name": "commoncrawl", "index": cc_index})
    gdelt_enabled = str(env.get("SOURCE_ANYTHING_GDELT") or "").strip().lower() in ("1", "true", "yes", "on")
    if gdelt_enabled:
        configs.append({"name": "gdelt"})
    if choice and choice != "auto":
        for config in configs:
            if config["name"] == choice:
                return config
        if choice == "gdelt":
            return {"name": "gdelt"}
        if choice == "commoncrawl":
            return {"name": "commoncrawl", "index": cc_index or _DEFAULT_COMMONCRAWL_INDEX}
        if choice == "marginalia":
            return {
                "name": "marginalia",
                "base_url": marginalia_url or _DEFAULT_MARGINALIA_URL,
                "api_key": marginalia_key or "public",
            }
        if choice == "aggressive":
            return {
                "name": "aggressive_html",
                "base_url": str(env.get("SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL") or "").strip()
                or _DEFAULT_AGGRESSIVE_SEARCH_URL,
            }
        env_names = {
            "searxng": "SOURCE_ANYTHING_SEARXNG_URL",
            "brave": "SOURCE_ANYTHING_BRAVE_API_KEY",
            "tavily": "SOURCE_ANYTHING_TAVILY_API_KEY",
            "google_cse": "SOURCE_ANYTHING_GOOGLE_CSE_KEY and SOURCE_ANYTHING_GOOGLE_CSE_CX",
            "bing": "SOURCE_ANYTHING_BING_API_KEY",
            "mojeek": "SOURCE_ANYTHING_MOJEEK_API_KEY",
        }
        if choice in env_names:
            return {"name": choice, "error": f"provider '{choice}' selected but {env_names[choice]} is not set"}
        return {
            "name": choice,
            "error": f"unsupported search provider '{choice}' (use {', '.join(_PROVIDER_NAMES)}, or none)",
        }
    return configs[0] if configs else None


def _parse_result_rows(rows: Any, *, title_keys: tuple[str, ...], url_keys: tuple[str, ...], snippet_keys: tuple[str, ...], engine: str) -> list[dict]:
    results: list[dict] = []
    if not isinstance(rows, list):
        return results
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = ""
        for key in url_keys:
            value = row.get(key)
            if isinstance(value, str) and value.strip().startswith(("http://", "https://")):
                url = value.strip()
                break
        if not url:
            continue
        title = ""
        for key in title_keys:
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                title = _one_line(value, 200)
                break
        snippet = ""
        for key in snippet_keys:
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                snippet = _one_line(value, 240)
                break
        results.append({"title": title, "url": url, "snippet": snippet, "engine": engine})
    return results


class _SearchHtmlParser(HTMLParser):
    """Collect result anchors from an opt-in search-result HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._current: Optional[dict] = None
        self._snippet: Optional[list[str]] = None
        self._snippet_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        a = {str(key).lower(): (value or "") for key, value in attrs}
        classes = (a.get("class") or "").lower()
        if tag == "a":
            href = (a.get("href") or "").strip()
            if href and ("result__a" in classes or "result-link" in classes or "result-title" in classes):
                self._current = {"href": href, "text": []}
        if self._current is not None and tag in ("div", "span", "p") and "result__snippet" in classes:
            self._snippet = []
            self._snippet_depth = 1
        elif self._snippet is not None and self._snippet_depth > 0 and tag in ("div", "span", "p"):
            self._snippet_depth += 1

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._current["text"].append(data)
        if self._snippet is not None:
            self._snippet.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "a" and self._current is not None:
            href = self._current["href"]
            title = _one_line("".join(self._current.get("text") or []), 200)
            self.items.append({"href": href, "title": title, "snippet": ""})
            self._current = None
        if self._snippet is not None and tag in ("div", "span", "p"):
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                snippet = _one_line("".join(self._snippet), 240)
                if self.items:
                    self.items[-1]["snippet"] = snippet
                self._snippet = None
                self._snippet_depth = 0


def _decode_search_result_url(href: str) -> Optional[str]:
    raw = html.unescape(str(href or "").strip())
    if not raw:
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.endswith("duckduckgo.com") and parts.path.rstrip("/") == "/l":
        qs = urllib.parse.parse_qs(parts.query or "")
        target = (qs.get("uddg") or [None])[0]
        if target:
            raw = urllib.parse.unquote(target)
            try:
                parts = urllib.parse.urlsplit(raw)
            except ValueError:
                return None
            host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host in (
        "duckduckgo.com", "html.duckduckgo.com", "www.duckduckgo.com",
        "bing.com", "www.bing.com", "google.com", "www.google.com",
        "mojeek.com", "www.mojeek.com",
    ):
        return None
    return raw


def _aggressive_search_rows(text: str, limit: int) -> list[dict]:
    parser = _SearchHtmlParser()
    try:
        parser.feed(text or "")
        parser.close()
    except Exception:  # noqa: BLE001
        pass
    rows: list[dict] = []
    seen: set[str] = set()
    for item in parser.items:
        url = _decode_search_result_url(item.get("href") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        rows.append({"title": item.get("title") or "", "url": url, "snippet": item.get("snippet") or ""})
        if len(rows) >= limit:
            return rows
    if rows:
        return rows
    # Fallback for simple opt-in HTML endpoints: collect external anchors in order.
    for match in re.finditer(r"""<a\b([^>]+)>(.*?)</a>""", text or "", re.I | re.S):
        attrs = dict(
            (m.group(1).lower(), m.group(2) or m.group(3) or m.group(4) or "")
            for m in re.finditer(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", match.group(1))
        )
        url = _decode_search_result_url(attrs.get("href") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        title = _one_line(re.sub(r"<[^>]+>", " ", match.group(2)), 200)
        rows.append({"title": title, "url": url, "snippet": ""})
        if len(rows) >= limit:
            break
    return rows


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
    if name == "google_cse":
        key = str(config.get("api_key") or "").strip()
        cx = str(config.get("cx") or "").strip()
        if not (key and cx):
            raise FetchError("Google Programmable Search requires both an API key and a search engine ID (cx)")
        url = "https://www.googleapis.com/customsearch/v1?" + urllib.parse.urlencode({
            "key": key, "cx": cx, "q": query, "num": count,
        })
        try:
            response = _http_request(
                url, headers={"Accept": "application/json"}, timeout=timeout, max_bytes=PROVIDER_MAX_BYTES
            )
        except Exception as exc:
            raise FetchError(str(exc).replace(key, "[redacted]")[:300]) from exc
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Google Programmable Search returned invalid JSON: {str(exc)[:120]}") from exc
        results = _parse_result_rows(
            data.get("items") if isinstance(data, dict) else None,
            title_keys=("title",), url_keys=("link",), snippet_keys=("snippet",), engine="google_cse",
        )
        return results[:count]
    if name == "bing":
        key = str(config.get("api_key") or "").strip()
        if not key:
            raise FetchError("Bing Search API key is empty")
        base = str(config.get("base_url") or "").strip() or "https://api.bing.microsoft.com/v7.0/search"
        url = base + "?" + urllib.parse.urlencode({"q": query, "count": count, "mkt": "en-US"})
        response = _http_request(
            url,
            headers={"Accept": "application/json", "Ocp-Apim-Subscription-Key": key},
            timeout=timeout,
            max_bytes=PROVIDER_MAX_BYTES,
        )
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Bing Search returned invalid JSON: {str(exc)[:120]}") from exc
        rows = ((data.get("webPages") or {}).get("value")) if isinstance(data, dict) else None
        results = _parse_result_rows(
            rows, title_keys=("name", "title"), url_keys=("url",), snippet_keys=("snippet", "description"), engine="bing",
        )
        return results[:count]
    if name == "mojeek":
        key = str(config.get("api_key") or "").strip()
        base = str(config.get("base_url") or "").strip() or _DEFAULT_MOJEEK_URL
        if not _is_http_url(base):
            raise FetchError(f"invalid Mojeek base URL: {base!r}")
        params = {"q": query, "fmt": "json"}
        if key:
            params["api_key"] = key
        url = base + ("&" if "?" in base else "?") + urllib.parse.urlencode(params)
        try:
            response = _http_request(
                url, headers={"Accept": "application/json"}, timeout=timeout, max_bytes=PROVIDER_MAX_BYTES
            )
        except Exception as exc:
            message = str(exc)
            if key:
                message = message.replace(key, "[redacted]")
            raise FetchError(message[:300]) from exc
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Mojeek returned invalid JSON: {str(exc)[:120]}") from exc
        rows = data.get("results") if isinstance(data, dict) else data
        if not rows and isinstance(data, dict):
            rows = data.get("data")
        results = _parse_result_rows(
            rows, title_keys=("title",), url_keys=("url", "link"), snippet_keys=("desc", "description", "snippet"), engine="mojeek",
        )
        return results[:count]
    if name == "marginalia":
        base = str(config.get("base_url") or "").strip() or _DEFAULT_MARGINALIA_URL
        key = str(config.get("api_key") or "public").strip() or "public"
        if not _is_http_url(base):
            raise FetchError(f"invalid Marginalia base URL: {base!r}")
        url = base.rstrip("/") + "/" + urllib.parse.quote(query, safe="")
        params = {"count": count}
        if key and key != "public":
            params["key"] = key
        url += "?" + urllib.parse.urlencode(params)
        try:
            response = _http_request(
                url,
                headers={"Accept": "application/json", "User-Agent": _user_agent()},
                timeout=timeout,
                max_bytes=PROVIDER_MAX_BYTES,
            )
        except Exception as exc:
            message = str(exc)
            if key and key != "public":
                message = message.replace(key, "[redacted]")
            raise FetchError(message[:300]) from exc
        try:
            data = json.loads(response["text"])
        except ValueError as exc:
            raise FetchError(f"Marginalia returned invalid JSON: {str(exc)[:120]}") from exc
        rows = data.get("results") if isinstance(data, dict) else data
        if not rows and isinstance(data, dict):
            rows = data.get("data")
        results = _parse_result_rows(
            rows,
            title_keys=("title", "title_highlight", "name"),
            url_keys=("url", "url_highlight", "link"),
            snippet_keys=("description", "snippet", "desc"),
            engine="marginalia",
        )
        return results[:count]
    if name == "commoncrawl":
        index_name = str(config.get("index") or "").strip() or _DEFAULT_COMMONCRAWL_INDEX
        index_url = f"https://index.commoncrawl.org/{urllib.parse.quote(index_name, safe='-_.')}-index"
        url = index_url + "?" + urllib.parse.urlencode({
            "url": f"*{query}*", "output": "json", "filter": "status:200", "pageSize": count,
        })
        response = _http_request(
            url, headers={"Accept": "application/json"}, timeout=timeout, max_bytes=PROVIDER_MAX_BYTES
        )
        rows: list[dict] = []
        text = str(response.get("text") or "").strip()
        parsed_items: list[Any] = []
        if text:
            try:
                loaded = json.loads(text)
                if isinstance(loaded, dict):
                    parsed_items = [loaded]
                elif isinstance(loaded, list):
                    parsed_items = loaded
            except ValueError:
                for line in text.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(item, dict):
                        parsed_items.append(item)
        for item in parsed_items:
            if not isinstance(item, dict):
                continue
            target = str(item.get("url") or "").strip()
            if not target.startswith(("http://", "https://")):
                continue
            status = str(item.get("status") or "")
            if status and status != "200":
                continue
            path_name = urllib.parse.unquote(urllib.parse.urlsplit(target).path.rsplit("/", 1)[-1])
            title = re.sub(r"[-_]+", " ", path_name).strip() or target
            rows.append({
                "title": _one_line(title, 200),
                "url": target,
                "snippet": _one_line(
                    f"Common Crawl capture {item.get('timestamp') or '?'} {item.get('mime') or ''}".strip(), 240
                ),
                "engine": "commoncrawl",
            })
        return rows[:count]
    if name == "gdelt":
        url = _DEFAULT_GDELT_URL + "?" + urllib.parse.urlencode({
            "query": query, "mode": "ArtList", "format": "json",
            "maxrecords": count, "sort": "HybridRel",
        })
        response = _http_request(
            url, headers={"Accept": "application/json"}, timeout=timeout, max_bytes=PROVIDER_MAX_BYTES
        )
        text = str(response.get("text") or "").strip()
        try:
            data = json.loads(text) if text else {}
        except ValueError as exc:
            raise FetchError(f"GDELT returned invalid JSON: {str(exc)[:120]}") from exc
        rows = data.get("articles") if isinstance(data, dict) else None
        results = []
        for row in (rows or [])[:count]:
            if not isinstance(row, dict):
                continue
            target = str(row.get("url") or "").strip()
            if not target.startswith(("http://", "https://")):
                continue
            meta_bits = [
                str(row.get(key) or "").strip()
                for key in ("seendate", "domain", "language", "sourcecountry")
                if str(row.get(key) or "").strip()
            ]
            results.append({
                "title": _one_line(row.get("title"), 200),
                "url": target,
                "snippet": _one_line(" · ".join(meta_bits), 240),
                "engine": "gdelt",
            })
        return results[:count]
    if name in ("aggressive", "aggressive_html", "html_search"):
        base = str(config.get("base_url") or "").strip() or _DEFAULT_AGGRESSIVE_SEARCH_URL
        if not _is_http_url(base):
            raise FetchError(f"invalid aggressive search URL: {base!r}")
        url = base + ("&" if "?" in base else "?") + urllib.parse.urlencode({"q": query})
        response = _http_request(
            url,
            headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5", "User-Agent": _user_agent()},
            timeout=timeout,
            max_bytes=PROVIDER_MAX_BYTES,
        )
        raw_text = str(response.get("text") or "")
        results = _aggressive_search_rows(raw_text, count)
        if not results and (
            int(response.get("status") or 0) == 202 or "anomaly" in raw_text[:5000].lower()
        ):
            raise FetchError(
                "HTML search fallback returned an anti-bot/empty page; skipped, not bypassed"
            )
        for row in results:
            row.setdefault("engine", "aggressive_html")
        return results[:count]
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


def _title_token_coverage(subject: str, title: str) -> float:
    query_tokens = _meaningful_tokens(_norm_title(subject))
    if not query_tokens:
        return 0.0
    cand_tokens = _raw_tokens(_norm_title(title))
    if not cand_tokens:
        return 0.0
    matched = sum(1 for tok in query_tokens if any(_tokens_match(tok, ct) for ct in cand_tokens))
    return matched / len(query_tokens)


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
    subj_tokens = _meaningful_tokens(subj)
    cand_tokens = _raw_tokens(cand)
    if subj_tokens and cand_tokens:
        matched = sum(1 for tok in subj_tokens if any(_tokens_match(tok, ct) for ct in cand_tokens))
        score += 4.0 * matched / len(subj_tokens)
        matched_cand = sum(1 for ct in cand_tokens if any(_tokens_match(tok, ct) for tok in subj_tokens))
        extra_ratio = max(0.0, 1.0 - matched_cand / len(cand_tokens))
        score -= 1.8 * extra_ratio
    if subj:
        ratio = difflib.SequenceMatcher(None, cand, subj).ratio()
        if ratio >= 0.75:
            score += 4.0 * ratio
    if "disambiguation" in str(title or "").lower():
        score -= 8.0
    return score


def _type_corroboration(subject: str, page: dict) -> tuple[bool, str]:
    lower = str(subject or "").lower()
    pageprops = page.get("pageprops") or {}
    text = " ".join(
        str(part or "")
        for part in (pageprops.get("wikibase-shortdesc"), page.get("extract"))
    ).lower()
    for pattern, synonyms in _TYPE_HINTS:
        if re.search(pattern, lower):
            if any(synonym in text for synonym in synonyms):
                return True, f"type matched ({synonyms[0]})"
            return False, "query type qualifier is not corroborated by the page description"
    return True, "no explicit type qualifier"


def _assess_search_page(subject: str, page: dict) -> tuple[bool, str, dict]:
    title = str(page.get("title") or "")
    norm_subj = _norm_title(subject)
    norm_title = _norm_title(title)
    checks: dict = {}
    if norm_title and norm_title == norm_subj:
        coverage = 1.0
        checks["entity_match"] = "exact title"
    else:
        coverage = _title_token_coverage(subject, title)
        checks["entity_match"] = "title token coverage"
    checks["entity_coverage"] = round(coverage, 2)
    if not _meaningful_tokens(subject):
        return False, "subject has no meaningful tokens", checks
    if norm_title.startswith("list of") and not norm_subj.startswith("list of"):
        return False, "list article is not an entity match", checks
    if coverage < 0.75:
        return False, f"title covers only {int(round(coverage * 100))}% of subject tokens", checks
    type_ok, type_note = _type_corroboration(subject, page)
    checks["type"] = type_note
    if not type_ok:
        return False, type_note, checks
    checks["context"] = "entity title and page type corroborated; no date qualifier on an entity query"
    return True, "entity title, context and type corroborated", checks


def _simple_stem(token: str) -> str:
    tok = str(token or "").lower()
    if len(tok) > 6 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) > 5 and tok.endswith("ied"):
        return tok[:-3] + "y"
    if len(tok) > 5 and tok.endswith("ed"):
        return tok[:-2]
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith("es"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _event_token_match(a: str, b: str) -> bool:
    if _tokens_match(a, b):
        return True
    stem_a, stem_b = _simple_stem(a), _simple_stem(b)
    if stem_a == stem_b:
        return True
    return min(len(stem_a), len(stem_b)) >= 4 and (stem_a in stem_b or stem_b in stem_a)


def _event_page_suitable(page: dict) -> tuple[bool, str]:
    pageprops = page.get("pageprops") or {}
    title = str(page.get("title") or "")
    desc = str(pageprops.get("wikibase-shortdesc") or "").strip()
    extract = str(page.get("extract") or "")
    text = " ".join(part for part in (title, desc, extract) if part)
    desc_lower = desc.lower()
    if desc_lower and _EVENT_UNSUITABLE_DESC_RE.search(desc_lower):
        return False, "page description is a sports club/organisation, not a historical event"
    if desc_lower and _EVENT_PERSON_DESC_RE.search(desc_lower):
        return False, "page description is a person, not a historical event"
    if not desc_lower and extract:
        first = extract.split(".", 1)[0].lower()
        if re.search(
            r"\b(?:is|was) an? [^.]*\b(?:actor|actress|politician|singer|musician|footballer|"
            r"soccer player|athlete|businessman|businesswoman|entrepreneur|writer|author|journalist|"
            r"director|producer|rapper|comedian|model|monarch|president|prime minister|king|queen)\b",
            first,
        ):
            return False, "page extract describes a person, not a historical event"
        if re.search(
            r"\b(?:is|was) an? [^.]*\b(?:football club|soccer club|company|corporation|organization|"
            r"organisation|political party|band|website|video game|newspaper|magazine)\b",
            first,
        ):
            return False, "page extract describes an organisation/product, not a historical event"
    if _EVENT_SUITABLE_RE.search(text):
        return True, "event/historical page type corroborated"
    return False, "page type is not a historical event, disaster, mission, film or similar"


def _assess_event_page(subject: str, page: dict) -> tuple[bool, str, dict]:
    title = str(page.get("title") or "")
    subj_tokens = _meaningful_tokens(subject)
    if not subj_tokens:
        return False, "subject has no meaningful tokens", {}
    core_tokens = [
        tok for tok in subj_tokens
        if not _YEAR_TOKEN_RE.match(tok) and tok not in _MONTH_WORDS and tok not in _EVENT_WORDS
    ]
    if not core_tokens:
        core_tokens = subj_tokens
    subj_norm = _norm_title(subject)
    title_norm = _norm_title(title)
    subj_seq = _raw_tokens(subj_norm)
    title_seq = _raw_tokens(title_norm)
    pageprops = page.get("pageprops") or {}
    page_text = " ".join(
        part for part in (
            title, str(pageprops.get("wikibase-shortdesc") or ""), str(page.get("extract") or "")
        ) if part
    )
    page_tokens = _raw_tokens(page_text)
    title_matches = [tok for tok in core_tokens if any(_event_token_match(tok, tt) for tt in title_seq)]
    combined_matches = [tok for tok in core_tokens if any(_event_token_match(tok, tt) for tt in page_tokens)]
    title_coverage = len(title_matches) / len(core_tokens)
    combined_coverage = len(combined_matches) / len(core_tokens)
    title_prefix = bool(title_seq and subj_seq) and (
        subj_seq[: len(title_seq)] == title_seq or title_seq[: len(subj_seq)] == subj_seq
    )
    exact_norm = bool(subj_norm and title_norm) and subj_norm == title_norm
    similar = bool(subj_norm and title_norm) and difflib.SequenceMatcher(None, title_norm, subj_norm).ratio() >= 0.82
    checks: dict = {
        "entity_match": "event title match",
        "entity_coverage": round(combined_coverage, 2),
        "title_coverage": round(title_coverage, 2),
        "title_exact": exact_norm,
        "title_prefix": title_prefix,
    }
    if not title_matches:
        checks["type"] = "not evaluated: title shares no subject tokens"
        return False, "event title shares no subject tokens", checks
    suitable, type_note = _event_page_suitable(page)
    checks["type"] = type_note
    if not suitable:
        return False, type_note, checks
    if not (exact_norm or title_prefix or similar or title_coverage >= 0.75):
        return (
            False,
            f"event title match is not near-exact (title covers {int(round(title_coverage * 100))}% of subject tokens)",
            checks,
        )
    if not (
        exact_norm
        or combined_coverage >= 0.75
        or (title_prefix and title_coverage >= 0.5 and combined_coverage >= 0.5)
    ):
        return (
            False,
            f"event match covers only {int(round(combined_coverage * 100))}% of subject tokens",
            checks,
        )
    checks["event_class"] = "historical/named event"
    return True, "historical/named event title, type and coverage corroborated", checks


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


_FALLBACK_BLOCKED_SITES = {
    # Web archives, caches and mirrors
    "web.archive.org", "archive.org", "archive.ph", "archive.today", "archive.is", "archive.li",
    "archive.md", "megalodon.jp", "cachedview.nl", "webcache.googleusercontent.com",
    "timetravel.mementoweb.org",
    # Reference, directories and scholarly aggregators
    "worldcat.org", "doi.org", "dx.doi.org", "jstor.org", "books.google.com", "google.com",
    "britannica.com", "snopes.com", "wikipedia.org", "wikidata.org", "wikimedia.org",
    "commons.wikimedia.org", "wikiwand.com", "fandom.com", "imdb.com", "amazon.com", "amzn.to",
    "openlibrary.org", "goodreads.com", "gutenberg.org", "researchgate.net", "academia.edu",
    "sciencedirect.com", "springer.com", "nature.com", "science.org", "sciencemag.org",
    "arxiv.org", "semanticscholar.org", "pubmed.gov",
    # News, social, video and stock aggregators
    "youtube.com", "youtu.be", "vimeo.com", "facebook.com", "twitter.com", "x.com",
    "instagram.com", "tiktok.com", "linkedin.com", "threads.com", "threads.net", "reddit.com",
    "pinterest.com", "tumblr.com", "spotify.com", "apple.com", "music.apple.com", "medium.com",
    "substack.com", "nytimes.com", "washingtonpost.com", "bbc.co.uk", "bbc.com",
    "theguardian.com", "cnn.com", "reuters.com", "apnews.com", "npr.org", "usatoday.com",
    "bloomberg.com", "forbes.com", "cnbc.com", "theverge.com", "techcrunch.com", "engadget.com",
    "wired.com", "news.google.com", "news.yahoo.com", "msn.com", "flipboard.com",
    "britishpathe.com", "gettyimages.com", "shutterstock.com", "alamy.com", "loc.gov",
    # Government labs, health/research institutes and unrelated institutions
    "nih.gov", "nlm.nih.gov", "ncbi.nlm.nih.gov", "niehs.nih.gov", "cdc.gov", "nsf.gov",
    "clinicaltrials.gov", "media.mit.edu", "csail.mit.edu", "mit.edu", "harvard.edu",
    "stanford.edu", "berkeley.edu",
}


def _domain_blocked(host: str, key: str) -> bool:
    for candidate in {host, key}:
        if not candidate:
            continue
        if candidate in _FALLBACK_BLOCKED_SITES:
            return True
        if any(candidate.endswith("." + blocked) for blocked in _FALLBACK_BLOCKED_SITES):
            return True
    return False


def _seed_url_priority(url: str, subject: str) -> float:
    """Prefer entity-specific article/mission URLs over broad audience or index paths."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return 0.0
    path = urllib.parse.unquote(parts.path or "").lower()
    if not path:
        return 0.0
    words = [
        word for word in re.findall(r"[a-z0-9]+", str(subject or "").lower())
        if len(word) >= 2 and word not in _MEDIA_GENERIC_WORDS
    ]
    compact_subject = "".join(words)
    compact_path = re.sub(r"[^a-z0-9]+", "", path)
    score = 0.0
    if compact_subject and len(compact_subject) >= 4 and compact_subject in compact_path:
        score += 3.0
    for word in words:
        if word in path or (len(word) >= 4 and word in compact_path):
            score += 1.0 if len(word) >= 4 else 0.5
    segments = [segment for segment in path.split("/") if segment]
    score += min(1.0, 0.15 * len(segments))
    if any(segment in ("index.html", "index.htm", "index.php") for segment in segments):
        score -= 0.4
    if any(part in path for part in ("/audience/", "/forstudents/", "/kids/", "/teachers/", "/education/")):
        score -= 0.5
    if path.endswith((".pdf", ".doc", ".docx", ".ppt", ".pptx", ".zip")):
        score -= 0.8
    if re.search(r"(?:^|[/_.-])(?:audio|anniversary)(?:[/_.-]|$)", path):
        score -= 0.4
    return round(score, 3)


def _candidate_domains_from_extlinks(extlinks: list[str], subject: str, entity_name: str = "") -> list[dict]:
    """Fallback when Wikidata has no P856: a domain clearly linked to the entity.

    Requires an entity-name token in the domain itself or in the linked URL
    path/query (for example ``nasa.gov`` pages under ``/apollo`` for "Apollo
    11"). Archive/news aggregators, government labs and unrelated institutions
    are ignored; a merely "most linked" domain is never promoted.
    """
    subject_text = " ".join(part for part in (subject, entity_name) if part)
    subject_tokens = {
        tok for tok in _meaningful_tokens(subject_text)
        if tok not in _MEDIA_GENERIC_WORDS and not (tok.isdigit() and len(tok) < 3)
    }
    counts: dict[str, dict] = {}
    for raw in extlinks:
        url = canonical_url(raw)
        if not url:
            continue
        host = _host(url)
        key = site_key(host)
        if not key or _domain_blocked(host, key):
            continue
        entry = counts.setdefault(
            key,
            {
                "key": key, "count": 0, "hosts": {}, "domain_match": False, "path_match": False,
                "matched_urls": [],
            },
        )
        entry["count"] += 1
        entry["hosts"][host] = entry["hosts"].get(host, 0) + 1
        parts = urllib.parse.urlsplit(url)
        path_text = urllib.parse.unquote((parts.path or "") + " " + (parts.query or ""))
        compact_domain = re.sub(r"[^a-z0-9]+", "", key)
        url_matches = False
        for tok in subject_tokens:
            if _tokens_match(tok, compact_domain) or (len(tok) >= 4 and tok in compact_domain):
                entry["domain_match"] = True
            if _text_matches_token(path_text, tok):
                entry["path_match"] = True
                url_matches = True
        if url_matches and url not in entry["matched_urls"]:
            entry["matched_urls"].append(url)
    ranked: list[dict] = []
    for entry in counts.values():
        key = entry["key"]
        hosts = entry["hosts"]
        if not subject_tokens:
            continue
        if not (entry["domain_match"] or entry["path_match"]):
            continue
        # A clear link: entity name in the domain, or repeated entity-specific URLs.
        if not entry["domain_match"] and entry["count"] < 2:
            continue
        if f"www.{key}" in hosts:
            host = f"www.{key}"
        elif key in hosts:
            host = key
        else:
            host = sorted(hosts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
        evidence = "domain name" if entry["domain_match"] else "linked URL path"
        seed_urls = sorted(
            entry["matched_urls"],
            key=lambda url: (-_seed_url_priority(url, subject_text), url),
        )[:3]
        if not seed_urls and entry["domain_match"]:
            # Domain-name match: the homepage itself is the likely entity site.
            seed_urls = [f"https://{host}/"]
        ranked.append({
            "site_url": f"https://{host}/",
            "domain": key,
            "count": entry["count"],
            "seed_urls": seed_urls[:3],
            "priority": entry["count"] + (2.5 if entry["domain_match"] else 0.0) + (1.0 if entry["path_match"] else 0.0),
            "reason": f"external domain linked from the Wikipedia article with entity-name match in {evidence} (no Wikidata P856); probed as a likely official site",
        })
    ranked.sort(key=lambda item: (-item["priority"], item["domain"]))
    return ranked[:2]


def resolve_entity(
    subject: str,
    fetcher: Fetcher,
    *,
    errors: Optional[list[dict]] = None,
    entity_override: Optional[str] = None,
) -> tuple[dict, list[dict], list[dict]]:
    """Resolve a subject via Wikipedia + Wikidata.

    Returns ``(entity, sources, site_inputs)``. ``site_inputs`` are official
    websites from Wikidata P856 (or fallback domains from Wikipedia external
    links) to probe. Errors are appended to ``errors``.

    ``entity_override`` (CLI ``--entity`` / ``--as-entity``) forces resolution
    against the supplied phrase even when the subject itself would be skipped
    as an event/generic query. Historical/named event subjects also attempt
    resolution, but only accept near-exact titles whose page type is a
    historical event/disaster/mission/film/etc.; vague news events still skip.
    """
    errors = errors if errors is not None else []
    subject = _one_line(subject)
    query_info = classify_subject(subject)
    forced = bool(_one_line(entity_override))
    lookup_subject = _one_line(entity_override) if forced else subject
    original_query_type = query_info["type"]
    query_type = "entity" if forced else query_info["type"]
    strict_event = (not forced) and query_type == "event" and bool(query_info.get("resolution_candidate"))
    query_type_reasons = (
        [f"entity resolution forced by --entity/--as-entity override: {lookup_subject}"]
        if forced else list(query_info["reasons"])
    )
    entity: dict = {
        "subject": subject,
        "name": subject,
        "description": None,
        "summary": None,
        "aliases": [],
        "resolved": False,
        "query_type": query_type,
        "query_type_reasons": query_type_reasons,
        "resolution": {
            "status": "unresolved",
            "method": None,
            "confidence": 0.0,
            "reason": "not resolved yet",
            "checks": {},
        },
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
    if query_type == "event":
        entity["event_class"] = query_info.get("event_class") or "vague_news"
    if forced and original_query_type != query_type:
        entity["original_query_type"] = original_query_type
    sources: list[dict] = []
    site_inputs: list[dict] = []

    if _is_http_url(subject):
        url = canonical_url(subject)
        if url:
            entity["resolved"] = True
            entity["query_type"] = "url"
            entity["name"] = _host(url)
            entity["official_website"] = url
            entity["official_domains"] = [site_key(_host(url))]
            entity["sources"] = ["subject-url"]
            entity["resolution"] = {
                "status": "url",
                "method": "url",
                "confidence": 1.0,
                "reason": "subject is an HTTP(S) URL; probed directly without Wikipedia resolution",
                "checks": {"query_type": "url"},
            }
            sources.append({
                "type": "official_website", "url": url, "title": entity["name"], "confidence": 0.95,
                "reason": "subject was given as a URL; probed directly", "official": True,
            })
            site_inputs.append({"url": url, "source": "subject_url", "reason": "subject given as URL"})
        return entity, sources, site_inputs

    skip_event = query_type == "event" and not strict_event
    if query_type == "generic" or skip_event:
        kind = query_type
        detail = "; ".join(query_info["reasons"])
        checks: dict = {"query_type": kind, "entity_resolution": "skipped for non-entity request"}
        if kind == "event":
            checks["event_class"] = "vague_news"
            checks["entity_resolution"] = "skipped for vague news/event request"
        entity["resolution"] = {
            "status": "skipped",
            "method": None,
            "confidence": 0.0,
            "reason": (
                f"{kind} request detected ({detail}); Wikipedia/Wikidata entity resolution and "
                "official-site probing skipped — returning honest leads only"
            ),
            "checks": checks,
        }
        errors.append({
            "source": "entity",
            "message": (
                f"{kind} request detected ({detail}); skipped Wikipedia/Wikidata entity resolution "
                "and official-site probing (leads only)"
            ),
        })
        return entity, sources, site_inputs

    page: Optional[dict] = None
    search_results: list[dict] = []
    resolution_method: Optional[str] = None
    resolution_checks: dict = {}
    if forced:
        resolution_checks["entity_override"] = lookup_subject
        resolution_checks["original_query_type"] = original_query_type
    try:
        page = _wiki_fetch_page(fetcher, lookup_subject)
    except Exception as exc:  # noqa: BLE001
        errors.append({"source": "wikipedia", "message": f"lookup failed: {str(exc)[:240]}"})
    if page is not None and "disambiguation" in (page.get("pageprops") or {}):
        page = None
    if page is not None and strict_event:
        ok, why, event_checks = _assess_event_page(subject, page)
        if not ok:
            errors.append({
                "source": "wikipedia",
                "message": f"exact event title '{page.get('title') or lookup_subject}' rejected: {why}",
            })
            page = None
        else:
            resolution_method = "exact_title"
            resolution_checks = event_checks
            resolution_checks["entity_match"] = "exact Wikipedia title / redirect (historical event)"
    elif page is not None:
        resolution_method = "exact_title"
        resolution_checks = {
            "entity_match": "exact Wikipedia title (redirects followed)",
            "type": "exact title accepted",
            "context": "exact title lookup only",
        }

    if page is None:
        try:
            search_results = _wiki_search(fetcher, lookup_subject)
        except Exception as exc:  # noqa: BLE001
            errors.append({"source": "wikipedia", "message": f"search failed: {str(exc)[:240]}"})
        if search_results:
            ranked = sorted(
                enumerate(search_results),
                key=lambda pair: (
                    -_score_wiki_result(lookup_subject, str(pair[1].get("title") or ""), pair[0]),
                    0 if "(" not in str(pair[1].get("title") or "") else 1,
                    pair[0],
                ),
            )
            non_disambig = [
                (pair[0], pair[1]) for pair in ranked
                if not ("disambiguation" in str(pair[1].get("title") or "").lower())
            ]
            rejected_matches: list[dict] = []
            ambiguous_info: Optional[dict] = None
            chosen_page: Optional[dict] = None
            chosen_row: Optional[dict] = None
            chosen_checks: dict = {}
            chosen_reason = ""
            for idx, row in non_disambig[:3]:
                title = str(row.get("title") or "")
                score = _score_wiki_result(lookup_subject, title, idx)
                try:
                    candidate_page = _wiki_fetch_page(fetcher, title)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"source": "wikipedia", "message": f"page lookup failed: {str(exc)[:240]}"})
                    continue
                if candidate_page is None or "disambiguation" in (candidate_page.get("pageprops") or {}):
                    continue
                if strict_event:
                    ok, why, checks = _assess_event_page(subject, candidate_page)
                else:
                    ok, why, checks = _assess_search_page(lookup_subject, candidate_page)
                if not ok:
                    rejected_matches.append({"title": title, "reason": why})
                    continue
                plausible_others: list[tuple[float, str]] = []
                for other_idx, other_row in non_disambig[:5]:
                    other_title = str(other_row.get("title") or "")
                    if not other_title or other_title == title:
                        continue
                    if strict_event:
                        same_norm = _norm_title(other_title) == _norm_title(title)
                        if not same_norm and _title_token_coverage(subject, other_title) < 0.75:
                            continue
                        if same_norm and "(" in title and "(" not in other_title:
                            continue
                    elif _title_token_coverage(lookup_subject, other_title) < 0.75:
                        continue
                    plausible_others.append((_score_wiki_result(lookup_subject, other_title, other_idx), other_title))
                if plausible_others:
                    other_score, other_title = max(plausible_others, key=lambda pair: pair[0])
                    if score - other_score < 0.8:
                        ambiguous_info = {
                            "title": title,
                            "other_title": other_title,
                            "reason": f"ambiguous search match: '{title}' and '{other_title}' score within 0.8",
                        }
                        break
                chosen_page = candidate_page
                chosen_row = row
                chosen_checks = checks
                chosen_reason = why
                break
            if chosen_page is not None and chosen_row is not None:
                page = chosen_page
                resolution_method = "search"
                resolution_checks = chosen_checks
                resolution_checks["accepted_title"] = str(chosen_row.get("title") or "")
                resolution_checks["match_reason"] = chosen_reason
            elif search_results:
                if ambiguous_info is not None:
                    reason = ambiguous_info["reason"]
                elif rejected_matches:
                    reason = (
                        f"weak Wikipedia search match rejected: {rejected_matches[0]['title']} — "
                        f"{rejected_matches[0]['reason']}"
                    )
                elif not non_disambig:
                    reason = f"only disambiguation pages matched '{lookup_subject}'"
                else:
                    reason = "no credible Wikipedia search result could be loaded"
                resolution_meta: dict = {"query_type": query_type, "rejected_matches": rejected_matches[:3]}
                if query_type == "event":
                    resolution_meta["event_class"] = "historical_named"
                if forced:
                    resolution_meta["entity_override"] = lookup_subject
                    resolution_meta["original_query_type"] = original_query_type
                entity["resolution"] = {
                    "status": "ambiguous" if ambiguous_info is not None else "unresolved",
                    "method": "search",
                    "confidence": 0.0,
                    "reason": reason + "; not resolved, no official-site probing",
                    "checks": resolution_meta,
                }
                if ambiguous_info is not None:
                    entity["resolution"]["checks"]["candidates"] = [ambiguous_info["title"], ambiguous_info["other_title"]]
                alternatives: list[dict] = []
                rejected_titles = {item["title"] for item in rejected_matches}
                for row in search_results:
                    title = str(row.get("title") or "")
                    if not title:
                        continue
                    snippet = _one_line(re.sub(r"<[^>]+>", " ", str(row.get("snippet") or "")), 160)
                    if title in rejected_titles or ambiguous_info is not None or not non_disambig:
                        snippet = ("possible match, not accepted — " + (snippet or "weak/ambiguous match")).strip()
                    alternatives.append({
                        "title": title,
                        "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"), safe="()_,!$&'()*+,;=:@"),
                        "description": snippet or None,
                    })
                    if len(alternatives) >= 5:
                        break
                entity["alternatives"] = alternatives
                errors.append({
                    "source": "entity",
                    "message": reason + "; left unresolved instead of forcing a wrong entity",
                })
        elif not any(err.get("source") == "wikipedia" for err in errors):
            errors.append({"source": "wikipedia", "message": f"no Wikipedia article matched '{lookup_subject}'"})

    if page is not None:
        pageprops = page.get("pageprops") or {}
        page_title = str(page.get("title") or lookup_subject)
        page_url = page.get("fullurl") or ("https://en.wikipedia.org/wiki/" + urllib.parse.quote(page_title.replace(" ", "_"), safe="()_,!$&'()*+,;=:@"))
        entity["wikipedia"] = {
            "language": "en", "title": page_title, "url": page_url, "pageid": page.get("pageid"),
        }
        entity["name"] = page_title
        entity["summary"] = _one_line(page.get("extract") or "", 480) or None
        entity["description"] = _one_line(pageprops.get("wikibase-shortdesc") or "", 200) or None
        entity["resolved"] = True
        if strict_event:
            accepted_norm = _norm_title(page_title) == _norm_title(subject)
            resolved_confidence = 0.95 if accepted_norm else 0.8
            resolved_reason = (
                "exact Wikipedia title match (historical/named event)"
                if accepted_norm
                else "Wikipedia title match corroborated by event title coverage and page type"
            )
        else:
            exact_method = (resolution_method or "exact_title") == "exact_title"
            resolved_confidence = 0.95 if exact_method else 0.8
            resolved_reason = (
                "exact Wikipedia title match" if exact_method
                else "Wikipedia search match corroborated by title tokens and page type"
            )
        resolution_checks.setdefault("query_type", query_type)
        if query_type == "event":
            resolution_checks.setdefault("event_class", "historical_named")
        if forced:
            resolution_checks.setdefault("entity_override", lookup_subject)
            resolution_checks.setdefault("original_query_type", original_query_type)
        entity["resolution"] = {
            "status": "resolved",
            "method": resolution_method or "exact_title",
            "confidence": resolved_confidence,
            "reason": resolved_reason,
            "accepted_title": page_title,
            "checks": resolution_checks,
        }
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
        if not any(err.get("source") in ("wikipedia", "entity") for err in errors):
            errors.append({"source": "wikipedia", "message": f"no Wikipedia article matched '{lookup_subject}'"})

    if page is not None and search_results:
        alternatives = []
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
                entity["youtube"] = {"channel_id": youtube_ids[0], "handle": None, "url": channel_url}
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

    if not entity.get("youtube") and extlinks:
        youtube_fallback = _youtube_fallback_from_extlinks(extlinks, label)
        if youtube_fallback is not None:
            youtube, youtube_source = youtube_fallback
            entity["youtube"] = youtube
            entity["sources"].append("wikipedia_youtube")
            sources.append(youtube_source)

    if not site_inputs and extlinks:
        fallback = _candidate_domains_from_extlinks(extlinks, subject, entity_name=label)
        for rank, item in enumerate(fallback[:1]):
            entity["candidate_domains"].append(item["domain"])
            sources.append({
                "type": "probable_official_website", "url": item["site_url"],
                "title": item["domain"], "confidence": 0.6,
                "reason": item["reason"], "official": False,
            })
            site_input = {
                "url": item["site_url"], "source": "wikipedia_external_links",
                "reason": item["reason"],
            }
            if item.get("seed_urls"):
                site_input["seed_urls"] = list(item["seed_urls"])
            if page_url:
                site_input["seed_from"] = page_url
            site_inputs.append(site_input)
            site_inputs[-1]["domain"] = item["domain"]

    if not entity.get("resolution", {}).get("status") or entity["resolution"].get("reason") == "not resolved yet":
        entity["resolution"] = {
            "status": "unresolved",
            "method": resolution_method,
            "confidence": 0.0,
            "reason": "no credible Wikipedia entity match; no official-site probing",
            "checks": resolution_checks,
        }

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


_TLS_MARKERS = (
    "certificate_verify_failed", "certificate verify failed", "certificate has expired",
    "self signed certificate", "self-signed certificate", "hostname mismatch",
    "sslcertverificationerror", "ssl: certificate", "tls certificate",
    "certificate is not yet valid", "unable to get local issuer certificate",
)


def _is_tls_error(exc_or_text: Any) -> bool:
    text = str(exc_or_text or "").lower()
    return any(marker in text for marker in _TLS_MARKERS)


def _clean_fetch_error(exc: Any) -> str:
    text = str(exc)
    if _is_tls_error(text):
        return "TLS certificate verification failed (expired or invalid certificate); not bypassed"
    return text


def _is_access_blocked(exc: Any) -> bool:
    status = getattr(exc, "status", None)
    if status in (401, 403, 407, 429, 451):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in ("not bypassed", "bot challenge", "login page", "disallowed by robots.txt")) or _is_tls_error(text)


def _is_oversize_error(exc: Any) -> bool:
    text = str(exc).lower()
    return "larger than" in text and "bytes" in text


def _failure_category(message: str) -> str:
    text = str(message or "")
    match = re.search(r"HTTP (\d{3})", text)
    if match:
        return "http_" + match.group(1)
    low = text.lower()
    if "tls certificate" in low or "certificate" in low or "ssl" in low:
        return "tls"
    if "larger than" in low:
        return "oversize"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "challenge" in low or "login page" in low or "not bypassed" in low:
        return "blocked"
    if "disallowed by robots" in low:
        return "robots"
    if "empty sitemap" in low or "empty feed" in low or "empty xml" in low:
        return "empty"
    if "not a sitemap" in low or "not an rss" in low or "invalid xml" in low or "invalid json" in low:
        return "parse"
    return "other"


def _group_probe_errors(entries: list[dict]) -> list[dict]:
    """Merge repeated same-source/same-category probe errors to reduce noise."""
    groups: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []
    for entry in entries:
        source = str(entry.get("source") or "")
        category = _failure_category(str(entry.get("message") or ""))
        key = (source, category)
        group = groups.get(key)
        if group is None:
            groups[key] = {"source": source, "message": entry.get("message") or "", "count": 1}
            order.append(key)
        else:
            group["count"] += 1
    result: list[dict] = []
    for key in order:
        group = groups[key]
        if group["count"] > 1:
            result.append({
                "source": group["source"],
                "message": group["message"] + f" (+{group['count'] - 1} more similar probe error(s))",
                "count": group["count"],
            })
        else:
            result.append({"source": group["source"], "message": group["message"]})
    return result


def probe_site(
    site_url: str,
    fetcher: Fetcher,
    *,
    inspect_quota: int = 2,
    source: str = "wikidata_p856",
    subject: Optional[str] = None,
    entity: Optional[dict] = None,
    seed_urls: Optional[list[str]] = None,
    seed_from: Optional[str] = None,
    probe_probable_official: bool = False,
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
        "status": "probed", "skipped_reason": None, "homepage_relevant": None,
        "sitemaps": [], "feeds": [], "pages_inspected": [], "profiles": [], "skipped": [],
        "error": None, "short_circuit": None, "skipped_embedded": 0, "elapsed_ms": 0,
    }
    context_subject = subject or (str((entity or {}).get("subject") or "") if isinstance(entity, dict) else "")
    seed_urls_clean: list[str] = []
    for raw_seed in seed_urls or []:
        seed = canonical_url(str(raw_seed or ""))
        if seed and seed not in seed_urls_clean:
            seed_urls_clean.append(seed)
    seed_urls_clean.sort(key=lambda url: (-_seed_url_priority(url, context_subject), url))
    if seed_urls_clean:
        site["seed_urls"] = seed_urls_clean[:3]
    candidates: list[dict] = []
    error_entries: list[dict] = []
    error_keys: set[tuple[str, str]] = set()
    tokens = _relevance_tokens(context_subject, entity)
    entity_name = str((entity or {}).get("name") or "") if isinstance(entity, dict) else ""
    strict_tokens = _relevance_tokens(context_subject, {"name": entity_name} if entity_name else None) or tokens
    explicit_url = bool(isinstance(entity, dict) and entity.get("query_type") == "url")

    def add_error(stage: str, message: str) -> None:
        source_name = f"research:{stage}:{domain_key or site_host or 'site'}"
        cleaned = _truncate(message, 300)
        key = (source_name, cleaned)
        if key in error_keys:
            return
        error_keys.add(key)
        error_entries.append({"source": source_name, "message": cleaned})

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
            clean = _clean_fetch_error(exc)
            add_error("robots", f"{origin}/robots.txt: {clean}")
            if _is_access_blocked(exc) or _is_tls_error(exc):
                # A blocked or TLS-broken site is not probed further; nothing is bypassed.
                site["error"] = f"robots.txt: {clean}"
                site["status"] = "error"
                site["elapsed_ms"] = int((time.time() - started) * 1000)
                return {"site": site, "candidates": candidates, "errors": _group_probe_errors(error_entries)}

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
        clean = _clean_fetch_error(exc)
        site["error"] = clean
        site["status"] = "error"
        add_error("site", f"{site_url}: {clean}")
        site["elapsed_ms"] = int((time.time() - started) * 1000)
        return {"site": site, "candidates": candidates, "errors": _group_probe_errors(error_entries)}

    def is_relevant_page(page_title: Optional[str], page_url: Optional[str]) -> bool:
        if explicit_url:
            return True
        if not tokens:
            return official
        return bool(_matches_any_token([page_title or "", page_url or "", domain_key], tokens))

    # Fallback domains from Wikipedia external links are only probed when the
    # homepage itself matches the subject; an unrelated organisation/lab homepage
    # is not crawled further. With probe_probable_official=True the fallback is
    # still strict: only subject-relevant seed URLs/links are probed, never the
    # unrelated homepage media, site structure or default probes.
    homepage_relevant = is_relevant_page(site.get("title"), final_url)
    site["homepage_relevant"] = homepage_relevant
    probed_probable = bool(probe_probable_official and not official and not homepage_relevant)
    if not official and not homepage_relevant and not probe_probable_official:
        reason = "homepage is not subject-relevant; fallback Wikipedia external-link site not probed further"
        site["status"] = "skipped"
        site["skipped_reason"] = (
            reason + " (pass --probe-probable-official to probe only subject-relevant seed URLs/links)"
        )
        site["short_circuit"] = reason
        site["elapsed_ms"] = int((time.time() - started) * 1000)
        return {"site": site, "candidates": candidates, "errors": _group_probe_errors(error_entries)}
    if probed_probable:
        site["homepage_relevant"] = False
        site["probable_official_probe"] = True
        site["note"] = (
            "homepage is not subject-relevant; probing only subject-relevant "
            "Wikipedia external-link seed URLs and links on this probable-official site"
        )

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

    def process_links(
        parsed: dict,
        page_url: str,
        page_conf: float,
        source_type: str,
        reason_label: str,
        max_added: int,
        *,
        page_title: Optional[str] = None,
        page_origin: Optional[str] = None,
        page_title_relevant: bool = False,
    ) -> int:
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
            if not official:
                if probed_probable:
                    # Probable-official links must carry a primary subject term in
                    # link text/URL, never merely inherit relevance from the seed
                    # page header/domain (alias words alone are not enough here).
                    if not strict_tokens or not _matches_any_token([text or "", url], strict_tokens):
                        continue
                elif not page_title_relevant and not is_relevant_page(text or page_title, url):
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
                site_source=source, page_title=page_title, page_origin=page_origin or _origin(page_url),
            ))
            added += 1
        return added

    # Embedded media on the homepage itself. Only harvested from subject-relevant
    # pages; preserved title/origin evidence lets later relevance gating judge it.
    try:
        home_extracted = embed.extract_embedded(home_html, final_url) or {}
    except Exception:  # noqa: BLE001 - embedded extraction is best-effort
        home_extracted = {}
    home_license = home_extracted.get("license_url")
    home_embeds = (home_extracted.get("candidates") or [])[:8]
    if home_embeds and not is_relevant_page(site.get("title"), final_url):
        site["skipped_embedded"] = len(home_embeds)
        home_embeds = []
    for emb in home_embeds:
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
            site_source=source, page_title=parsed_home.get("title"), page_origin=final_origin,
        ))

    # Homepage links. On a subject-irrelevant fallback homepage under
    # --probe-probable-official we do not crawl the unrelated homepage nav.
    if not probed_probable:
        process_links(
            parsed_home, final_url, base_conf, "official_site", "homepage link", MAX_LINKS_PER_PAGE,
            page_title=parsed_home.get("title"), page_origin=final_origin,
        )

    # Subject-relevant Wikipedia external-link seed URLs (probable-official
    # fallback only). They are the only pages inspected when the homepage is not
    # subject-relevant, and remain strict: same site, robots-allowed, token match.
    if not official and probe_probable_official and seed_urls_clean:
        seed_added = 0
        for seed in seed_urls_clean[:3]:
            if seed_added >= 2:
                break
            if seed in (final_url, site_url) or not _same_site(seed, domain_key):
                continue
            if not allowed(seed):
                continue
            if not is_relevant_page(None, seed):
                continue
            if any(c.get("url") == seed for c in candidates):
                continue
            seed_score = round(2.0 + min(2.0, _seed_url_priority(seed, context_subject) * 0.25), 2)
            cls = {
                "kind": "page", "category": "web", "score": seed_score, "keywords": [],
                "downloadable": True, "download_mode": "embedded", "media_kind": None, "note": None,
            }
            candidates.append(_make_candidate(
                seed, cls, title=_title_from_url(seed),
                confidence=_confidence(base_conf, seed_score),
                reason="Wikipedia external-link seed page for subject (probable-official site; strict relevance)",
                found_on=seed_from or site_url, source_type="seed", official=False,
                site_source=source, page_title=site.get("title"), page_origin=_origin(seed),
            ))
            seed_added += 1

    # 3. Sitemaps (skipped on a subject-irrelevant probable-official fallback:
    # only subject-relevant seed pages are probed, no site-wide default probes).
    skip_site_structure = bool(probed_probable)
    sitemap_entries: list[dict] = []
    seen_sm_init: set[str] = set()
    if not skip_site_structure:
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
    probe_failures = 0
    stop_sitemaps = False
    while sm_queue and docs_used < MAX_SITEMAP_DOCS_PER_SITE and not stop_sitemaps:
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
            resp = fetcher.request(sm_url, accept=XML_ACCEPT, max_bytes=SITEMAP_MAX_BYTES, truncate=False)
            raw_sitemap = str(resp.get("text") or "")
        except FetchError as exc:
            status = getattr(exc, "status", None)
            if is_probe and status in (404, 410):
                continue  # a missing standard sitemap path is normal
            clean = _clean_fetch_error(exc)
            entry["error"] = _truncate(clean, 200)
            site["sitemaps"].append(entry)
            add_error("sitemap", f"{sm_url}: {clean}")
            if _is_access_blocked(exc) or _is_tls_error(exc) or _is_oversize_error(exc):
                stop_sitemaps = True
            elif is_probe:
                probe_failures += 1
                if probe_failures >= MAX_PROBE_FAILURES:
                    stop_sitemaps = True
            continue
        response_bytes = int(resp.get("bytes") or 0) or len(raw_sitemap.encode("utf-8", errors="replace"))
        if response_bytes > SITEMAP_MAX_BYTES:
            message = f"response is larger than {SITEMAP_MAX_BYTES} bytes ({sm_url}); sitemap cap exceeded, skipped"
            entry["error"] = _truncate(message, 200)
            site["sitemaps"].append(entry)
            add_error("sitemap", message)
            stop_sitemaps = True
            continue
        try:
            parsed_sm = parse_sitemap(raw_sitemap)
        except ValueError as exc:
            message = str(exc)
            lowered = message.lower()
            if "empty sitemap document" in lowered or "empty xml document" in lowered:
                parsed_sm = {"type": "urlset", "urls": [], "sitemaps": []}
            elif is_probe and "not a sitemap" in lowered:
                continue  # HTML instead of XML at a standard probe path is normal
            else:
                entry["error"] = _truncate(message, 200)
                site["sitemaps"].append(entry)
                add_error("sitemap", f"{sm_url}: {message}")
                if is_probe:
                    probe_failures += 1
                    if probe_failures >= MAX_PROBE_FAILURES:
                        stop_sitemaps = True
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
                if not official and not is_relevant_page(title, loc):
                    continue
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
                    site_source=source, page_title=title or site.get("title"), page_origin=final_origin,
                ))
            if is_probe:
                # A successful standard-path probe (e.g. /sitemap.xml) ends probing.
                break

    # 4. Feeds
    feed_entries: list[dict] = []
    seen_feed_init: set[str] = set()
    if not skip_site_structure:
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
    feed_probe_failures = 0
    stop_feeds = False
    for fitem in feed_entries[:MAX_FEEDS_PER_SITE]:
        feed_url = fitem["url"]
        via = fitem["found_via"]
        is_probe = _looks_like_probe_via(via)
        if stop_feeds or feeds_used >= MAX_FEEDS_PER_SITE:
            break
        if is_probe and feed_probe_hit:
            continue
        if not allowed(feed_url):
            continue
        feeds_used += 1
        entry = {"url": feed_url, "found_via": via, "type": None, "title": None, "items": 0, "error": None}
        try:
            resp = fetcher.request(feed_url, accept=FEED_ACCEPT, max_bytes=XML_MAX_BYTES, truncate=False)
            raw_feed = str(resp.get("text") or "")
        except FetchError as exc:
            if is_probe and exc.status in (404, 410):
                continue
            clean = _clean_fetch_error(exc)
            entry["error"] = _truncate(clean, 200)
            site["feeds"].append(entry)
            add_error("feed", f"{feed_url}: {clean}")
            if _is_access_blocked(exc) or _is_tls_error(exc) or _is_oversize_error(exc):
                stop_feeds = True
            elif is_probe:
                feed_probe_failures += 1
                if feed_probe_failures >= MAX_PROBE_FAILURES:
                    stop_feeds = True
            continue
        try:
            parsed_feed = parse_feed(raw_feed)
        except ValueError as exc:
            message = str(exc)
            lowered = message.lower()
            if is_probe or "empty xml" in lowered or "empty feed" in lowered:
                continue  # HTML/invalid/empty at a probe path or empty feed is not an error
            entry["error"] = _truncate(message, 200)
            site["feeds"].append(entry)
            add_error("feed", f"{feed_url}: {message}")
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
                if not official and not is_relevant_page(item_title, murl):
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
                    site_source=source, page_title=item_title or parsed_feed.get("title"), page_origin=final_origin,
                ))
            content = str(feed_item.get("content") or "")
            if content and "http" in content:
                for match in _MEDIA_URL_RE.findall(content)[:3]:
                    murl = canonical_url(match)
                    if not murl:
                        continue
                    if _same_site(murl, domain_key) and not allowed(murl):
                        continue
                    if not official and not is_relevant_page(item_title, murl):
                        continue
                    cls = classify_link(murl, item_title, same_site=True)
                    if not cls or cls["kind"] not in ("media", "stream"):
                        continue
                    conf = _confidence(base_conf - 0.05, cls["score"])
                    candidates.append(_make_candidate(
                        murl, cls, title=item_title or "", confidence=conf,
                        reason=f"media URL in feed item content ({feed_url})",
                        found_on=item_url or feed_url, source_type="feed", official=official,
                        site_source=source, page_title=item_title or parsed_feed.get("title"), page_origin=final_origin,
                    ))
            if not item_url:
                continue
            same = _same_site(item_url, domain_key)
            if same and not allowed(item_url):
                continue
            if not official and not is_relevant_page(item_title, item_url):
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
                site_source=source, page_title=item_title or parsed_feed.get("title"), page_origin=final_origin,
            ))

    # 5. One-hop inspection of the best page candidates (subject-relevant pages only).
    page_pool_map: dict[str, dict] = {}
    for cand in candidates:
        if cand["kind"] != "page" or not cand["downloadable"]:
            continue
        if not _same_site(cand["url"], domain_key):
            continue
        if not official and not is_relevant_page(cand.get("title"), cand["url"]):
            continue
        key = _dedupe_key(cand["url"])
        current = page_pool_map.get(key)
        if current is None or (cand["confidence"], cand["score"]) > (current["confidence"], current["score"]):
            page_pool_map[key] = cand
    page_pool = sorted(page_pool_map.values(), key=lambda c: (-c["confidence"], -c["score"], c["url"]))
    failed_seed_keys: set[str] = set()
    inspected = 0
    for page_cand in page_pool:
        if inspected >= max(0, int(inspect_quota)):
            break
        page_url = page_cand["url"]
        if not allowed(page_url):
            continue
        inspected += 1
        from_seed = page_cand.get("source_type") == "seed"
        info: dict = {
            "url": page_url, "final_url": page_url, "title": None, "confidence": page_cand["confidence"],
            "embedded_found": 0, "license_url": None, "error": None,
        }
        if from_seed:
            info["seed"] = True
        try:
            resp = fetcher.request(page_url, accept=HTML_ACCEPT, max_bytes=HTML_MAX_BYTES, truncate=True)
            ctype = str(resp.get("content_type") or "")
            if not _is_html_type(ctype):
                raise FetchError(f"returned {ctype or 'unknown content type'}, not HTML")
            page_final = resp.get("final_url") or page_url
            info["final_url"] = page_final
            page_origin = _origin(page_final)
            page_html = str(resp.get("text") or "")
            page_parsed = parse_html(page_html, page_final)
            info["title"] = page_parsed.get("title")
            if from_seed and info["title"]:
                page_cand["title"] = _truncate(info["title"], 160)
            try:
                extracted = embed.extract_embedded(page_html, page_final) or {}
            except Exception:  # noqa: BLE001
                extracted = {}
            license_url = extracted.get("license_url")
            info["license_url"] = license_url
            embedded_list = (extracted.get("candidates") or [])[:MAX_EMBEDDED_PER_PAGE]
            info["embedded_found"] = len(embedded_list)
            page_conf = float(page_cand["confidence"])
            if not is_relevant_page(info["title"], page_final):
                site["skipped_embedded"] = int(site.get("skipped_embedded") or 0) + len(embedded_list)
                embedded_list = []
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
                    license_url=license_url, site_source=source,
                    page_title=info["title"], page_origin=page_origin,
                ))
            before_links = len(candidates)
            process_links(
                page_parsed, page_final, 0.56, "inspect", "link on inspected page", 15,
                page_title=info["title"], page_origin=page_origin,
                page_title_relevant=from_seed,
            )
            # One-hop links must never outrank the inspected page that revealed them.
            child_cap = round(max(0.05, page_conf - 0.03), 2)
            for child in candidates[before_links:]:
                if child["source_type"] == "inspect" and child["confidence"] > child_cap:
                    child["confidence"] = child_cap
        except FetchError as exc:
            clean = _clean_fetch_error(exc)
            info["error"] = _truncate(clean, 200)
            if from_seed and (
                getattr(exc, "status", None) in (404, 410)
                or re.search(r"\b(?:404|410)\b", clean)
            ):
                failed_seed_keys.add(_dedupe_key(page_url))
            add_error("inspect", f"{page_url}: {clean}")
        site["pages_inspected"].append(info)
    if failed_seed_keys:
        candidates = [
            cand for cand in candidates
            if not (
                cand.get("source_type") == "seed"
                and _dedupe_key(str(cand.get("url") or "")) in failed_seed_keys
            )
        ]

    site["profiles"] = profiles
    if len(candidates) > MAX_CANDIDATES_PER_SITE:
        candidates.sort(key=lambda c: (-c["confidence"], -c["score"], _KIND_ORDER.get(c["kind"], 9), c["url"]))
        candidates = candidates[:MAX_CANDIDATES_PER_SITE]
    site["elapsed_ms"] = int((time.time() - started) * 1000)
    return {"site": site, "candidates": candidates, "errors": _group_probe_errors(error_entries)}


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
            site_source="official_domain" if on_official else "search",
            page_title=title or None, page_origin=_origin(url) or None,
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
    entity_override: Optional[str] = None,
    probe_probable_official: bool = False,
    allow_probable_official_downloads: bool = False,
) -> dict:
    """Resolve an entity and discover official sources and page/media candidates.

    Never raises for network/API failures: every failure is recorded in
    ``payload["errors"]`` and the remaining stages continue.

    ``entity_override`` forces Wikipedia/Wikidata resolution for a supplied
    phrase (``sa.py research --entity NAME`` / ``--as-entity NAME``).
    ``probe_probable_official`` allows bounded, strict subject-relevance probing
    of Wikipedia-external-link fallback domains (never treating them as
    confirmed official sites).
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
    entity_override = _one_line(entity_override) or None
    env_map = os.environ if env is None else env
    fetcher = fetcher or Fetcher(timeout=timeout)
    errors: list[dict] = []
    provider_config = detect_provider(env_map)

    # Entity resolution and the optional provider run concurrently.
    entity: dict = {
        "subject": subject, "name": subject, "resolved": False, "query_type": "entity",
        "resolution": {"status": "unresolved", "method": None, "confidence": 0.0, "reason": "entity resolution failed", "checks": {}},
    }
    entity_sources: list[dict] = []
    site_inputs: list[dict] = []
    provider_result: dict
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        entity_future = pool.submit(
            resolve_entity, subject, fetcher, errors=errors, entity_override=entity_override
        )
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
    # Event/generic/unresolved queries normally return leads only; a resolved
    # historical/named event may probe its official sites.
    probe_allowed = bool(entity.get("resolved")) and (
        entity.get("query_type") in ("entity", "url", None)
        or (entity.get("query_type") == "event" and entity.get("event_class") == "historical_named")
    )
    raw_site_inputs = list(site_inputs)
    site_inputs = raw_site_inputs[:MAX_SITES] if probe_allowed else []
    dropped_site_inputs = raw_site_inputs[MAX_SITES:] if probe_allowed else raw_site_inputs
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
                subject=subject, entity=entity,
                seed_urls=item.get("seed_urls"),
                seed_from=item.get("seed_from"),
                probe_probable_official=bool(probe_probable_official),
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

    # Keep entity.youtube / entity.social in sync with every resolved source
    # (Wikidata handles and profiles discovered on probed sites or providers).
    _sync_entity_profiles(entity, sources)

    ranked = rank_candidates(all_candidates, limit)
    _annotate_candidates(
        ranked, entity, subject,
        allow_probable_official_downloads=bool(allow_probable_official_downloads),
    )
    download_candidates = [dict(c) for c in ranked if c.get("auto_download")]
    leads = [c["url"] for c in ranked if not c.get("auto_download")]
    skipped_sites: list[dict] = []
    for site in sites:
        status = str(site.get("status") or "")
        if status == "skipped" or (site.get("short_circuit") and not site.get("probable_official_probe")):
            reason = str(site.get("skipped_reason") or site.get("short_circuit") or "skipped")
            skipped_sites.append({
                "url": site.get("url"),
                "domain": site.get("domain"),
                "source": site.get("source"),
                "reason": reason,
                "count": 1,
            })
    for item in dropped_site_inputs:
        url = str(item.get("url") or "")
        if not url:
            continue
        if probe_allowed:
            reason = f"site probe budget (max {MAX_SITES} sites) exceeded"
        else:
            reason = "entity or query type not eligible for official-site probing"
        skipped_sites.append({
            "url": url,
            "domain": site_key(_host(url)),
            "source": str(item.get("source") or "site"),
            "reason": reason,
            "count": 1,
        })

    type_order = {
        "official_website": 0, "probable_official_website": 1, "wikipedia": 2, "wikidata": 3,
        "youtube": 4, "x": 5, "instagram": 6, "facebook": 7, "tiktok": 8, "linkedin": 9,
        "threads": 10, "vimeo": 11, "twitch": 12, "dailymotion": 13, "web_result": 20,
    }
    sources.sort(key=lambda item: (-float(item.get("confidence") or 0.0), type_order.get(str(item.get("type") or ""), 15), str(item.get("url") or "")))

    pages_inspected = sum(len(site.get("pages_inspected") or []) for site in sites)
    sitemaps_parsed = sum(1 for site in sites for sm in (site.get("sitemaps") or []) if not sm.get("error"))
    feeds_parsed = sum(1 for site in sites for feed in (site.get("feeds") or []) if not feed.get("error"))
    site_errors = sum(1 for site in sites if site.get("error"))
    probable_official_probed = sum(
        1 for site in sites
        if site.get("source") == "wikipedia_external_links" and site.get("status") != "skipped"
    )
    payload = {
        "subject": subject,
        "generated_at": utc_now(),
        "entity": entity,
        "sources": sources,
        "sites": sites,
        "skipped_sites": skipped_sites,
        "candidates": ranked,
        "download_candidates": download_candidates,
        "leads": leads,
        "options": {
            "entity_override": entity_override,
            "probe_probable_official": bool(probe_probable_official),
            "allow_probable_official_downloads": bool(allow_probable_official_downloads),
        },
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
            "max_sitemap_bytes": SITEMAP_MAX_BYTES,
        },
        "stats": {
            "http_requests": fetcher.http_requests,
            "bytes_read": fetcher.bytes_read,
            "pages_inspected": pages_inspected,
            "sitemaps_parsed": sitemaps_parsed,
            "feeds_parsed": feeds_parsed,
            "sites_probed": len(sites),
            "sites_skipped": len(skipped_sites),
            "site_errors": site_errors,
            "probable_official_probed": probable_official_probed,
            "probable_official_skipped": sum(
                1 for item in skipped_sites if item.get("source") == "wikipedia_external_links"
            ),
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
    resolution = entity.get("resolution") or {}
    if resolution.get("reason"):
        lines.append(
            f"**Query type:** {entity.get('query_type') or 'entity'} · resolution: {resolution.get('status') or 'unknown'} — "
            f"{_one_line(resolution.get('reason'), 260)}"
        )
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
    auto_count = sum(1 for item in candidates if item.get("auto_download"))
    lead_count = len(candidates) - auto_count
    if candidates and any("auto_download" in item for item in candidates):
        lines.append(f"_{auto_count} auto-download candidate(s); {lead_count} lead(s) — leads are listed for manual inspection only._")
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
            if item.get("auto_download"):
                flags.append("auto-download")
            elif "auto_download" in item:
                flags.append("lead")
            title = _one_line(item.get("title"), 120) or item.get("url")
            lines.append(
                f"{number}. **{title}** — {' · '.join(meta)} · confidence {float(item.get('confidence') or 0):.2f}"
                + (f" · {', '.join(flags)}" if flags else "")
            )
            lines.append(f"   {item.get('url')}")
            origin_bits = []
            if item.get("found_on"):
                origin_bits.append(f"found on {item.get('found_on')}")
            if item.get("page_title"):
                origin_bits.append(f"page title {_one_line(item['page_title'], 90)!r}")
            origin_text = f" ({' · '.join(origin_bits)})" if origin_bits else ""
            lines.append(f"   Why: {item.get('reason') or 'discovered'}{origin_text}")
            if item.get("note"):
                lines.append(f"   Note: {item['note']}")
            if item.get("auto_download_reason") and not compact:
                lines.append(f"   Auto-download: no ({item['auto_download_reason']})")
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
            if site.get("status") == "skipped":
                status = "skipped: " + str(site.get("skipped_reason") or site.get("short_circuit") or "skipped")
            origin = f" ({site.get('source')})" if site.get("source") else ""
            lines.append(f"- {site.get('final_url') or site.get('url')} — {status}{origin}")
            if site.get("note") and site.get("status") != "skipped":
                lines.append(f"  - note: {site['note']}")
            if site.get("short_circuit") and site.get("status") != "skipped":
                lines.append(f"  - short-circuited: {site['short_circuit']}")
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

    skipped_sites = payload.get("skipped_sites") or []
    if skipped_sites:
        lines.append(_md_heading(level + 1, f"Sites skipped ({len(skipped_sites)})"))
        lines.append("")
        for item in skipped_sites:
            source = f" ({item.get('source')})" if item.get("source") else ""
            lines.append(
                f"- {item.get('url') or item.get('domain')}{source} — {item.get('reason') or 'skipped'} "
                f"[count {int(item.get('count') or 1)}]"
            )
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
        payload = research(
            subject,
            limit=args.limit,
            entity_override=getattr(args, "entity_override", None),
            probe_probable_official=bool(getattr(args, "probe_probable_official", False)),
        )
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


class _EntityOverrideAction(argparse.Action):
    """Store --entity/--as-entity under both entity_override and entity."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        setattr(namespace, "entity_override", values)
        setattr(namespace, "entity", values)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="research.py",
        description="Resolve a subject via Wikipedia/Wikidata and discover official sites, press/media pages and candidates.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_research = sub.add_parser("research", help="resolve an entity and discover official media sources")
    p_research.add_argument("subject", nargs="+", help="subject, e.g. \"Lewis Hamilton\"")
    p_research.add_argument("--limit", type=int, default=DEFAULT_LIMIT, metavar="N", help="max candidates returned, 1-50 (default: 12)")
    p_research.add_argument(
        "--entity", "--as-entity", dest="entity_override", action=_EntityOverrideAction, metavar="NAME", default=None,
        help="force entity resolution for NAME (--as-entity)",
    )
    p_research.add_argument(
        "--probe-probable-official", action="store_true",
        help="strictly probe subject-relevant seed URLs on probable-official fallback domains (still official=false)",
    )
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

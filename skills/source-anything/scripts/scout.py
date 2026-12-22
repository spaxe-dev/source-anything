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
import itertools
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

import licensing

__version__ = "0.3.0"

SOURCES = ("wikimedia", "openverse", "archive", "nasa")
STOCK_SOURCES = ("pexels", "pixabay", "unsplash")
ALL_SOURCES = SOURCES + STOCK_SOURCES
ALIASES = {"commons": "wikimedia", "ia": "archive", "internetarchive": "archive"}
PROJECT_URL = "https://github.com/spaxe-dev/source-anything"
DEFAULT_UA = "source-anything/0.3.0 (open-source agent skill; keyless media scout)"
NASA_GUIDELINES = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
MAX_RETRY_WAIT = 10.0
OPENVERSE_LICENSE_TYPES = ("all", "all-cc", "commercial", "modification")
MAX_EXPAND_LANGS = 4
MAX_WIKIMEDIA_BUSY_ATTEMPTS = 5
WIKIMEDIA_BUSY_BACKOFF_BASE = 2.0
WIKIMEDIA_BUSY_BACKOFF_CAP = 30.0
WIKIMEDIA_BUSY_JITTER_FRACTION = 0.25
WIKIMEDIA_CACHE_TTL = 300.0
WIKIMEDIA_CACHE_MAX = 64
SOURCE_PRIOR = {
    "wikimedia": 0.5,
    "nasa": 0.4,
    "openverse": 0.35,
    "pexels": 0.32,
    "pixabay": 0.30,
    "unsplash": 0.28,
    "archive": 0.25,
}

# Optional stock/creator lanes. Pexels, Pixabay and Unsplash expose official
# JSON APIs but require a free key; keyless mode never calls them. Mixkit and
# Coverr have no public search API, so the CLI points agents at their site
# search with an explicit citation/licence prompt instead of scraping.
STOCK_PROVIDERS = {
    "pexels": {
        "label": "Pexels",
        "env": ("PEXELS_API_KEY",),
        "kinds": ("video", "image"),
        "license": "Pexels License",
        "license_url": "https://www.pexels.com/license/",
        "home": "https://www.pexels.com/",
    },
    "pixabay": {
        "label": "Pixabay",
        "env": ("PIXABAY_API_KEY",),
        "kinds": ("video", "image"),
        "license": "Pixabay Content License",
        "license_url": "https://pixabay.com/service/license-summary/",
        "home": "https://pixabay.com/",
    },
    "unsplash": {
        "label": "Unsplash",
        "env": ("UNSPLASH_ACCESS_KEY", "UNSPLASH_API_KEY"),
        "kinds": ("image",),
        "license": "Unsplash License",
        "license_url": "https://unsplash.com/license",
        "home": "https://unsplash.com/",
    },
}
LICENSE_TIERS = ("open", "conditional", "unknown")
LICENSE_TIER_RANK = {"open": 2, "conditional": 1, "unknown": 0}
LICENSE_BONUS = {"open": 2.0, "conditional": 0.5, "unknown": 0.0}
# Finer ordering inside the existing coarse tiers (license_tier values stay
# unchanged for backward compatibility): Public Domain/CC0 > CC-BY/CC-BY-SA >
# other open terms (stock/NASA guidelines) > conditional > unknown.
LICENSE_SUBTIERS = ("public_domain", "cc_by", "open_other", "conditional", "unknown")
LICENSE_SUBTIER_RANK = {
    "public_domain": 4,
    "cc_by": 3,
    "open_other": 2,
    "conditional": 1,
    "unknown": 0,
}
ARCHIVAL_INSTITUTION_RE = re.compile(
    r"library of congress|loc\.gov|\bloc[-_ ]|national archives|\bnara\b|prelinger|"
    r"british path[eé]|national aeronautics|\bnasa\b|miles brothers|"
    r"\bap archive\b|wikimedia commons",
    re.IGNORECASE,
)


def _contact_fragment() -> str:
    contact = os.environ.get("SOURCE_ANYTHING_CONTACT", "").strip()
    return f"contact: {contact}" if contact else f"+{PROJECT_URL}"


def current_user_agent() -> str:
    """Return a descriptive, policy-compliant User-Agent (with contact support)."""
    override = os.environ.get("SOURCE_ANYTHING_UA", "").strip()
    if override:
        return override
    base = DEFAULT_UA[:-1] if DEFAULT_UA.endswith(")") else DEFAULT_UA
    return f"{base}; {_contact_fragment()})"


USER_AGENT = current_user_agent()
_INITIAL_USER_AGENT = USER_AGENT


def _effective_user_agent() -> str:
    if USER_AGENT != _INITIAL_USER_AGENT:
        return USER_AGENT
    return current_user_agent()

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
    for key in ("description", "subject", "keywords", "provider", "author", "tags"):
        value = item.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend(str(part) for part in value if part)
        elif value:
            parts.append(str(value))
    return " ".join(parts)


def _as_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number < 0:  # NaN or negative
        return None
    return number


def _positive_int(value: Any) -> Optional[int]:
    number = _as_number(value)
    if number is None or number <= 0:
        return None
    return int(round(number))


def license_profile(
    license_text: Any = None,
    license_url: Any = None,
    source: Any = None,
) -> dict:
    """Classify a licence signal as open, conditional or unknown with evidence.

    This is a ranking/selection signal, not a clearance decision. Public
    domain/CC0/PDM, CC BY/BY-SA, NASA guidelines and the named stock licences
    rank as ``open``; CC NC/ND variants and free-form rights statements rank
    as ``conditional``; absent or 'unknown' declarations rank as ``unknown``.
    """
    text = str(license_text or "").strip()
    url = str(license_url or "").strip()
    source_name = str(source or "").strip().lower()
    low = text.lower()
    match = None
    if url:
        match = licensing.normalize_license_url(url)
    if match is None and text:
        match = licensing.normalize_license_text(text)
    if match:
        spdx = match.get("spdx")
        code = str(spdx or "").upper()
        tier = "conditional" if ("-NC" in code or "-ND" in code or "NC" in code.split("-") or "ND" in code.split("-")) else "open"
        return {"tier": tier, "spdx": spdx, "label": match.get("label") or match.get("display")}
    stock_names = ("pexels license", "pixabay content license", "unsplash license", "mixkit license", "coverr license")
    if any(name in low for name in stock_names):
        return {"tier": "open", "spdx": None, "label": text[:80]}
    if ("nasa" in low and "guideline" in low) or (source_name == "nasa" and "nasa" in low):
        return {"tier": "open", "spdx": None, "label": text[:80] or "NASA media usage guidelines"}
    if licensing.is_public_domain_claim(text):
        return {"tier": "open", "spdx": None, "label": text[:80] or "public domain"}
    if not text and not url:
        return {"tier": "unknown", "spdx": None, "label": None}
    if low.startswith("unknown"):
        if url:
            return {"tier": "conditional", "spdx": None, "label": text[:80]}
        return {"tier": "unknown", "spdx": None, "label": None}
    # Free-form rights text or an unrecognized licence URL is recorded evidence,
    # but not proof of an open licence.
    return {"tier": "conditional", "spdx": None, "label": text[:80] or None}


def _item_license_tier(item: dict) -> str:
    explicit = str(item.get("license_tier") or "").strip().lower()
    if explicit in LICENSE_TIERS:
        return explicit
    profile = license_profile(item.get("license"), item.get("license_url"), item.get("source"))
    return profile["tier"]


def _item_license_spdx(item: dict) -> Optional[str]:
    explicit = item.get("license_spdx")
    if explicit:
        return str(explicit)
    return license_profile(item.get("license"), item.get("license_url"), item.get("source")).get("spdx")


def _item_license_subtier(
    item: dict, tier: Optional[str] = None, spdx: Optional[str] = None
) -> str:
    """Finer licence ranking inside the existing open/conditional/unknown tiers."""
    tier = tier or _item_license_tier(item)
    if tier == "unknown":
        return "unknown"
    if tier == "conditional":
        return "conditional"
    code = str(spdx or _item_license_spdx(item) or "").upper()
    text = str(item.get("license") or "").lower()
    url = str(item.get("license_url") or "").lower()
    if code in ("CC0-1.0", "PDM-1.0") or "pdm-1.0" in url or "publicdomain" in url:
        return "public_domain"
    if (
        "public domain" in text
        or "no known copyright" in text
        or "no known restrictions" in text
        or "cc0" in text
        or licensing.is_public_domain_claim(item.get("license"))
    ):
        return "public_domain"
    if code.startswith("CC-BY") or "creativecommons.org/licenses/by" in url or "cc by" in text:
        return "cc_by"
    return "open_other"


def _effective_height(width: Any, height: Any) -> float:
    w = _as_number(width) or 0.0
    h = _as_number(height) or 0.0
    if h > 0:
        return h
    if w > 0:
        return w * 9.0 / 16.0
    return 0.0


def _resolution_tier(width: Any, height: Any) -> str:
    effective = _effective_height(width, height)
    if effective <= 0:
        return "unknown"
    if effective >= 2160:
        return "2160p"
    if effective >= 1440:
        return "1440p"
    if effective >= 1080:
        return "1080p"
    if effective >= 720:
        return "720p"
    if effective >= 480:
        return "480p"
    return "sd"


def _resolution_penalty(width: Any, height: Any) -> float:
    """Gating quality penalty so an SD reupload cannot beat an HD original on a tiny edge.

    Unknown dimensions are neutral (auto-download reports a note instead).
    """
    effective = _effective_height(width, height)
    if effective <= 0 or effective >= 720:
        return 0.0
    if effective >= 480:
        return 0.75
    return 2.0


def _is_original_source(item: dict) -> bool:
    source = str(item.get("source") or "").strip().lower()
    if source != "archive":
        return source in ("wikimedia", "nasa", "openverse") or source in STOCK_SOURCES
    fields = (
        "title", "author", "creator", "description", "rights", "license",
        "identifier", "page_url", "collection", "subject",
    )
    text = " ".join(str(item.get(key) or "") for key in fields)
    return bool(ARCHIVAL_INSTITUTION_RE.search(text))


def _resolution_score(width: Any, height: Any) -> float:
    w = _as_number(width) or 0.0
    h = _as_number(height) or 0.0
    if h <= 0 and w <= 0:
        return 0.0
    effective_height = h if h > 0 else w * 9.0 / 16.0
    if effective_height >= 2160:
        return 0.45
    if effective_height >= 1440:
        return 0.40
    if effective_height >= 1080:
        return 0.35
    if effective_height >= 720:
        return 0.28
    if effective_height >= 480:
        return 0.18
    if effective_height >= 360:
        return 0.10
    return 0.04


def _duration_score(duration: Any) -> float:
    value = _as_number(duration)
    if value is None:
        return 0.0
    if value < 2:
        return -0.10
    if value >= 5:
        return 0.05
    return 0.0


def _quality_score(item: dict) -> float:
    width = item.get("width")
    height = item.get("height")
    resolution = max(
        _resolution_score(width, height),
        _resolution_score(item.get("thumbnail_width"), item.get("thumbnail_height")),
    )
    return round(resolution + _duration_score(item.get("duration")), 4)


def _title_proximity(token_sets: list[list[str]], title_text: Any) -> float:
    """Return 0..1 proximity of query tokens within the title (best variant)."""
    title_tokens = tokenize(title_text)
    if not title_tokens or not token_sets:
        return 0.0
    best = 0.0
    for tokens in token_sets:
        positions: list[list[int]] = []
        for token in tokens:
            indexes = [
                index
                for index, candidate in enumerate(title_tokens)
                if candidate == token
                or (any(ord(ch) > 127 for ch in token) and token in candidate)
            ]
            if not indexes:
                positions = []
                break
            positions.append(indexes[:12])
        if not positions:
            continue
        # Cap combinatorial exploration; query token counts are small in practice.
        combos = itertools.product(*positions)
        best_span = len(title_tokens) + 1
        best_ordered = False
        for combo in itertools.islice(combos, 4096):
            span = max(combo) - min(combo) + 1
            ordered = all(combo[i] <= combo[i + 1] for i in range(len(combo) - 1))
            if span < best_span or (span == best_span and ordered and not best_ordered):
                best_span = span
                best_ordered = ordered
        extra = max(0, best_span - len(tokens))
        if extra == 0:
            score = 1.0
        elif extra <= 2:
            score = 0.75
        elif extra <= 4:
            score = 0.5
        elif extra <= 8:
            score = 0.25
        else:
            score = 0.1
        if best_ordered:
            score = min(1.0, score + 0.1)
        best = max(best, score)
    return round(best, 4)


def _score_open_entry(item: dict, token_sets: list[list[str]]) -> tuple[float, dict]:
    relevance, coverage, hits, meta_cov = _best_match(
        token_sets, item.get("title") or "", _result_metadata_text(item)
    )
    source_name = str(item.get("source") or "").strip().lower()
    prior = SOURCE_PRIOR.get(source_name, 0.0)
    tier = _item_license_tier(item)
    spdx = _item_license_spdx(item)
    subtier = _item_license_subtier(item, tier, spdx)
    quality = _quality_score(item)
    proximity = _title_proximity(token_sets, item.get("title") or "")
    width_value = _positive_int(item.get("width"))
    height_value = _positive_int(item.get("height"))
    resolution_tier = _resolution_tier(width_value, height_value)
    resolution_penalty = _resolution_penalty(width_value, height_value)
    original_source = _is_original_source(item)
    archive_reupload = source_name == "archive" and not original_source
    source_adjust = -0.15 if archive_reupload else 0.0
    score = (
        relevance
        + prior
        + LICENSE_BONUS.get(tier, 0.0)
        + quality
        + 0.35 * proximity
        + source_adjust
        - resolution_penalty
    )
    title_tokens = tokenize(item.get("title") or "")
    precision = hits / max(1, len(title_tokens)) if token_sets else 0.0
    details = {
        "score": round(score, 4),
        "relevance": round(relevance, 4),
        "coverage": round(coverage, 4),
        "title_precision": round(precision, 4),
        "proximity": proximity,
        "source_prior": prior,
        "license_tier": tier,
        "license_subtier": subtier,
        "license_subtier_rank": LICENSE_SUBTIER_RANK.get(subtier, 0),
        "license_spdx": spdx,
        "quality_score": quality,
        "resolution_score": max(
            _resolution_score(item.get("width"), item.get("height")),
            _resolution_score(item.get("thumbnail_width"), item.get("thumbnail_height")),
        ),
        "resolution_tier": resolution_tier,
        "resolution_penalty": resolution_penalty,
        "original_source": original_source,
        "archive_reupload": archive_reupload,
        "source_adjust": source_adjust,
        "width": width_value,
        "height": height_value,
        "duration": _as_number(item.get("duration")),
        "metadata_coverage": round(meta_cov, 4),
    }
    return score, details


def _format_evidence_duration(seconds: Any) -> Optional[str]:
    value = _as_number(seconds)
    if value is None:
        return None
    total = int(round(value))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def explain_open_result(item: dict, query: Any) -> dict:
    """Return ranking evidence plus a human-readable reason for one result."""
    token_sets = _query_token_sets(query)
    _score, details = _score_open_entry(item, token_sets)
    license_text = str(item.get("license") or "").strip() or "unknown — check the source page"
    if len(license_text) > 60:
        license_text = license_text[:59].rstrip() + "…"
    tier = details["license_tier"]
    subtier = details.get("license_subtier") or "unknown"
    if tier == "open":
        reason_part = f"open licence [{subtier}] ({license_text})"
    elif tier == "conditional":
        reason_part = f"licence needs review ({license_text})"
    else:
        reason_part = "licence unknown (verify on source page)"
    parts = [reason_part]
    if details.get("width") and details.get("height"):
        resolution_text = f"{details['width']}x{details['height']}"
        resolution_tier = details.get("resolution_tier")
        if resolution_tier and resolution_tier != "unknown":
            resolution_text += f" ({resolution_tier})"
        parts.append(resolution_text)
    elif details.get("resolution_tier") and details.get("resolution_tier") != "unknown":
        parts.append(f"resolution {details['resolution_tier']}")
    duration = _format_evidence_duration(details.get("duration"))
    if duration:
        parts.append(duration)
    parts.append(f"relevance {details['relevance']:.2f}")
    parts.append(f"quality {details['quality_score']:.2f}")
    penalty = details.get("resolution_penalty")
    if isinstance(penalty, (int, float)) and penalty > 0:
        parts.append(f"low-resolution penalty -{penalty:g}")
    if details.get("archive_reupload"):
        parts.append("archive reupload")
    source_name = str(item.get("source") or "").strip().lower()
    if source_name:
        parts.append(source_name)
    details["reason"] = "; ".join(parts)
    return details


def rank_open_results(
    results: list[dict],
    query: Any,
    *,
    min_coverage: float = 0.0,
    min_proximity: float = 0.0,
    limit: Optional[int] = None,
) -> list[dict]:
    """Rank open-source results by licence evidence, quality, source and relevance.

    ``query`` may be one string or a list/pipe-separated set of alias or
    translation variants; each result takes its best score across variants.
    ``min_coverage`` optionally drops items whose title contains less than that
    fraction of a variant's significant tokens (0 keeps everything).
    ``min_proximity`` optionally drops full-coverage titles whose query tokens
    are scattered far apart (partial titles are governed by ``min_coverage``).
    Known open licences sort ahead of conditional/unrecognized ones; within a
    tier, finer licence subtiers order Public Domain/CC0 ahead of CC-BY/BY-SA
    and other open terms, then title relevance, proximity, source prior and
    resolution/duration evidence decide. Low-resolution items carry a quality
    penalty and Archive reuploads lose a small source adjustment so an SD copy
    cannot outrank a higher-resolution original on a tiny relevance edge. Items
    are returned as the same dicts, unmutated, with stable tie-breaking by
    input order. No fields are added, so callers keep their output schema.
    """
    token_sets = _query_token_sets(query)
    scored: list[tuple[int, int, float, int, dict]] = []
    for position, item in enumerate(results or []):
        if not isinstance(item, dict):
            continue
        _score, details = _score_open_entry(item, token_sets)
        coverage = details["coverage"]
        if min_coverage > 0 and coverage + 1e-9 < float(min_coverage):
            continue
        if (
            min_proximity > 0
            and coverage >= 1.0 - 1e-9
            and details["proximity"] + 1e-9 < float(min_proximity)
        ):
            continue
        tier_rank = LICENSE_TIER_RANK.get(details["license_tier"], 0)
        subtier_rank = LICENSE_SUBTIER_RANK.get(details.get("license_subtier"), 0)
        scored.append((-tier_rank, -subtier_rank, -details["score"], position, item))
    scored.sort(key=lambda entry: (entry[0], entry[1], entry[2], entry[3]))
    ranked = [item for _tier, _subtier, _score, _position, item in scored]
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


def _normalized_title(value: Any) -> str:
    text = normalize_text(value)
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


_ARCHIVE_DETAILS_RE = re.compile(r"/details/([^/?#]+)", re.IGNORECASE)


def _result_identifier(item: dict) -> Optional[str]:
    identifier = item.get("identifier")
    if identifier:
        return str(identifier).strip()
    page = str(item.get("page_url") or "")
    if "archive.org" in page.lower():
        match = _ARCHIVE_DETAILS_RE.search(page)
        if match:
            return urllib.parse.unquote(match.group(1)).strip()
    return None


def _result_keys(item: dict) -> list[tuple]:
    """Return all identity keys for dedupe: media/identifier/URL/title."""
    keys: list[tuple] = []
    source = str(item.get("source") or "").strip().lower()
    kind = str(item.get("kind") or "").strip().lower()
    media = _canonical_url(item.get("media_url")) if item.get("media_url") else ""
    page = _canonical_url(item.get("page_url")) if item.get("page_url") else ""
    identifier = _result_identifier(item)
    if media:
        keys.append(("media", media))
    if identifier:
        keys.append(("identifier", source, identifier))
    # A landing page shared by distinct media URLs (for example an Openverse
    # gallery) must not collapse those distinct images; use page only without media.
    if page and not media:
        keys.append(("page", page))
    title = _normalized_title(item.get("title"))
    if title and source not in STOCK_SOURCES:
        keys.append(("title", source, kind, title))
    if not keys:
        keys.append(("raw", source, kind, _normalized_title(item.get("title"))))
    return keys


def _result_key(item: dict) -> tuple:
    """Primary identity key (kept for callers/tests that inspect it)."""
    keys = _result_keys(item)
    for wanted in ("media", "identifier", "page", "title", "raw"):
        for key in keys:
            if key and key[0] == wanted:
                return key
    return keys[0]


def dedupe_results(results: list[dict]) -> list[dict]:
    """Drop duplicate merged hits, keeping the first occurrence.

    Duplicate checks cover canonical media URL, Archive/archive-style
    identifier, canonical page URL (when there is no media URL) and normalized
    title within the same source+kind. Input dicts are returned unchanged.
    """
    seen: set[tuple] = set()
    unique: list[dict] = []
    for item in results or []:
        if not isinstance(item, dict):
            continue
        keys = _result_keys(item)
        if any(key in seen for key in keys):
            continue
        seen.update(keys)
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


class _JsonResponseTooLarge(Exception):
    """Raised internally when a bounded JSON response exceeds max_bytes."""


def get_json(
    url: str,
    timeout: int = 20,
    retries: int = 1,
    max_sleep: float = MAX_RETRY_WAIT,
    headers: Optional[dict] = None,
    max_bytes: Optional[int] = None,
) -> dict:
    """GET a JSON document with a polite User-Agent and bounded retry.

    Retries 429/5xx and transient network errors. A numeric or HTTP-date
    ``Retry-After`` is honoured when the wait is at most ``max_sleep``; a longer
    server-requested wait stops immediately and is reported in the error instead
    of sleeping or working around the limit. Extra ``headers`` (for example an
    optional stock API key) are merged over the default request headers and
    never logged. ``max_bytes`` bounds how much of the response body is read;
    oversized documents fail cleanly without retrying.
    """
    last_error = "request failed"
    attempts = max(0, int(retries)) + 1
    for attempt in range(attempts):
        request_headers = {"User-Agent": _effective_user_agent(), "Accept": "application/json"}
        if headers:
            request_headers.update({str(key): str(value) for key, value in headers.items() if value})
        request = urllib.request.Request(url, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if max_bytes is not None:
                    raw = response.read(int(max_bytes) + 1)
                else:
                    raw = response.read()
            if max_bytes is not None and len(raw) > int(max_bytes):
                raise _JsonResponseTooLarge()
            return json.loads(raw.decode("utf-8", errors="replace"))
        except _JsonResponseTooLarge:
            raise RuntimeError(f"JSON response from {urllib.parse.urlsplit(url).netloc} exceeded max size of {max_bytes} bytes")
        except urllib.error.HTTPError as exc:
            netloc = urllib.parse.urlsplit(url).netloc
            error_headers = exc.headers or {}
            retry_header = None
            if hasattr(error_headers, "get"):
                retry_header = error_headers.get("Retry-After")
                if retry_header is None:
                    retry_header = error_headers.get("retry-after")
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
    """Build a normalized result with stable keys and licence/quality evidence."""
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
        "identifier": None,
        "width": None,
        "height": None,
        "duration": None,
        "size_bytes": None,
        "license_tier": None,
        "license_spdx": None,
    }
    item.update(fields)
    if item.get("width") is not None:
        item["width"] = _positive_int(item.get("width"))
    if item.get("height") is not None:
        item["height"] = _positive_int(item.get("height"))
    if item.get("duration") is not None:
        item["duration"] = _as_number(item.get("duration"))
    if item.get("size_bytes") is not None:
        item["size_bytes"] = _positive_int(item.get("size_bytes"))
    profile = license_profile(item.get("license"), item.get("license_url"), item.get("source"))
    if not item.get("license_tier"):
        item["license_tier"] = profile["tier"]
    else:
        item["license_tier"] = str(item["license_tier"]).strip().lower()
    if not item.get("license_spdx"):
        item["license_spdx"] = profile.get("spdx")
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


class WikimediaSearchResult(list):
    """List of Wikimedia results with non-fatal fallback or partial warnings."""

    def __init__(self, items: Any = (), warnings: Optional[list[str]] = None) -> None:
        super().__init__(items)
        self.warnings = [str(item) for item in (warnings or []) if str(item).strip()]


class _WikimediaBusyError(RuntimeError):
    """CirrusSearch stayed busy after all bounded retries."""

    def __init__(self, code: str, attempts: int, error: Optional[dict] = None) -> None:
        self.code = code or "unknown"
        self.attempts = int(attempts)
        self.error = error or {}
        super().__init__(
            f"Wikimedia API error: {self.code} (search stayed busy after {self.attempts} attempts)"
        )


_WIKIMEDIA_CACHE: dict[tuple, tuple[float, list[dict], list[str]]] = {}
_WIKIMEDIA_CACHE_LOCK = threading.Lock()


def clear_wikimedia_cache() -> None:
    """Clear the in-process Wikimedia result cache (also used by tests)."""
    with _WIKIMEDIA_CACHE_LOCK:
        _WIKIMEDIA_CACHE.clear()


def _wikimedia_cache_key(kind: str, query: str, limit: int) -> tuple:
    return (str(kind), " ".join(str(query or "").split()).casefold(), int(limit))


def _wikimedia_cache_get(key: tuple) -> Optional[WikimediaSearchResult]:
    now = time.monotonic()
    with _WIKIMEDIA_CACHE_LOCK:
        entry = _WIKIMEDIA_CACHE.get(key)
        if entry is None:
            return None
        created, items, warnings = entry
        if now - created >= WIKIMEDIA_CACHE_TTL:
            _WIKIMEDIA_CACHE.pop(key, None)
            return None
        # Return copies so callers (for example sa.py annotating open results)
        # cannot mutate the cached dicts.
        return WikimediaSearchResult([dict(item) for item in items], warnings)


def _wikimedia_cache_put(key: tuple, items: list[dict], warnings: Optional[list[str]] = None) -> None:
    now = time.monotonic()
    with _WIKIMEDIA_CACHE_LOCK:
        if key not in _WIKIMEDIA_CACHE and len(_WIKIMEDIA_CACHE) >= WIKIMEDIA_CACHE_MAX:
            oldest = min(_WIKIMEDIA_CACHE, key=lambda item: _WIKIMEDIA_CACHE[item][0])
            _WIKIMEDIA_CACHE.pop(oldest, None)
        _WIKIMEDIA_CACHE[key] = (now, [dict(item) for item in items], list(warnings or []))


def _wikimedia_is_busy_code(code: Any) -> bool:
    text = str(code or "").lower()
    return "busy" in text or "rate" in text or text == "maxlag"


def _wikimedia_busy_delay(attempt: int, error: Optional[dict] = None) -> float:
    """Retry-After-aware capped exponential backoff with small jitter.

    Busy replies wait 2s, 4s, 8s, 16s (capped at 30s) unless the API error
    carries a Retry-After-style value. Jitter is small so tests/retries stay
    bounded while clients sharing an IP do not retry in lockstep.
    """
    requested: Optional[float] = None
    if isinstance(error, dict):
        for key in ("retry-after", "retry_after", "retryafter", "Retry-After"):
            if error.get(key) is None:
                continue
            parsed = _retry_after_seconds(error.get(key))
            if parsed is not None:
                requested = parsed
                break
        if requested is None and isinstance(error.get("info"), str):
            match = re.search(r"(?i)retry[- ]after[:\s]+(\d+(?:\.\d+)?)\s*s?", error["info"])
            if match:
                try:
                    requested = max(0.0, float(match.group(1)))
                except ValueError:
                    requested = None
    base = min(
        WIKIMEDIA_BUSY_BACKOFF_CAP,
        WIKIMEDIA_BUSY_BACKOFF_BASE * (2 ** max(0, int(attempt))),
    )
    delay = min(WIKIMEDIA_BUSY_BACKOFF_CAP, requested if requested is not None else base)
    jitter_cap = min(1.0, delay * WIKIMEDIA_BUSY_JITTER_FRACTION)
    jitter = random.uniform(0.0, jitter_cap) if jitter_cap > 0 else 0.0
    return round(min(WIKIMEDIA_BUSY_BACKOFF_CAP, delay + jitter), 3)


def _wikimedia_results_from_pages(
    pages: Any,
    kind: str,
    limit: int,
    *,
    order: Optional[list[str]] = None,
) -> list[dict]:
    """Normalize Commons imageinfo pages into scout result dicts."""
    if isinstance(pages, dict):  # formatversion=1 fallback
        pages = list(pages.values())
    if not isinstance(pages, list):
        return []
    pages = [page for page in pages if isinstance(page, dict)]
    if any("index" in page for page in pages):
        pages.sort(key=lambda page: page.get("index", 0))
    elif order:
        order_map = {
            str(title).replace("_", " ").casefold(): position
            for position, title in enumerate(order)
        }
        pages.sort(
            key=lambda page: order_map.get(
                str(page.get("title") or "").replace("_", " ").casefold(), len(order)
            )
        )
    items: list[dict] = []
    for page in pages:
        info_list = page.get("imageinfo") or []
        if not info_list:
            continue
        info = info_list[0] if isinstance(info_list[0], dict) else {}
        meta = info.get("extmetadata") or {}
        mime = str(info.get("mime") or "")
        if kind in ("video", "image"):
            mime_kind = (
                "video"
                if mime.startswith("video/")
                else "image"
                if mime.startswith("image/")
                else None
            )
            if mime_kind and mime_kind != kind:
                continue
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
        duration = info.get("duration")
        if duration is None:
            duration = (meta.get("Duration") or {}).get("value")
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
                width=info.get("width"),
                height=info.get("height"),
                duration=duration,
                size_bytes=info.get("size"),
            )
        )
        if len(items) >= limit:
            break
    return items


def _wikimedia_api_error(payload: Any, stage: str) -> Optional[RuntimeError]:
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        code = str(error.get("code", "")) or "unknown"
        return RuntimeError(f"Wikimedia API error: {code} ({stage})")
    if error:
        return RuntimeError(f"Wikimedia API error: {error} ({stage})")
    if payload.get("errorKey"):
        return RuntimeError(f"Wikimedia MediaSearch error: {payload.get('errorKey')} ({stage})")
    return None


def _wikimedia_primary(
    kind: str, query: str, limit: int, timeout: int, retries: int
) -> list[dict]:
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
    attempts = MAX_WIKIMEDIA_BUSY_ATTEMPTS if retries > 0 else 1
    last_code = "cirrussearch-too-busy-error"
    for attempt in range(attempts):
        try:
            payload = get_json(url, timeout=timeout, retries=retries)
        except RuntimeError as exc:
            # get_json stops on a Retry-After above its own short cap; honour a
            # Wikimedia-sized wait (up to our 30s cap) before retrying the API
            # search, otherwise propagate the error without hammering.
            match = re.search(r"(?i)retry after\s+(\d+(?:\.\d+)?)s", str(exc))
            if match and attempt < attempts - 1:
                requested = float(match.group(1))
                if requested <= WIKIMEDIA_BUSY_BACKOFF_CAP:
                    time.sleep(_wikimedia_busy_delay(attempt, {"retry-after": str(requested)}))
                    continue
            raise
        error = payload.get("error") or {}
        if not error:
            pages = (payload.get("query") or {}).get("pages") or []
            return _wikimedia_results_from_pages(pages, kind, limit)
        code = str(error.get("code", "")) or "unknown"
        last_code = code
        if _wikimedia_is_busy_code(code):
            if attempt < attempts - 1:
                delay = _wikimedia_busy_delay(attempt, error)
                time.sleep(delay)
                continue
            raise _WikimediaBusyError(code, attempts, error)
        raise RuntimeError(f"Wikimedia API error: {code}")
    raise _WikimediaBusyError(last_code, attempts)


def _wikimedia_title_lookup(
    titles: list[str], kind: str, limit: int, timeout: int, retries: int
) -> list[dict]:
    """Fetch Commons imageinfo directly for known File: titles (no CirrusSearch)."""
    clean_titles: list[str] = []
    for raw_title in titles:
        title = clean_text(raw_title)
        if not title:
            continue
        if not title.lower().startswith("file:"):
            title = "File:" + title
        if title not in clean_titles:
            clean_titles.append(title)
    if not clean_titles:
        return []
    clean_titles = clean_titles[:20]
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "titles": "|".join(clean_titles),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "640",
        "redirects": "1",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    error = _wikimedia_api_error(payload, "title lookup")
    if error:
        raise error
    pages = (payload.get("query") or {}).get("pages") or []
    return _wikimedia_results_from_pages(pages, kind, limit, order=clean_titles)


def _wikimedia_mediasearch(
    query: str, kind: str, limit: int, timeout: int, retries: int
) -> list[dict]:
    """Fallback via the public Commons MediaSearch REST search endpoint."""
    params = {
        "q": _wikimedia_search_term(query, kind),
        "limit": str(max(1, min(50, int(limit)))),
    }
    url = "https://commons.wikimedia.org/w/rest.php/v1/search/page?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    error = _wikimedia_api_error(payload, "MediaSearch")
    if error:
        raise error
    pages = payload.get("pages") if isinstance(payload, dict) else []
    titles: list[str] = []
    for item in pages or []:
        if not isinstance(item, dict):
            continue
        title = clean_text(item.get("title"))
        if title and title.lower().startswith("file:"):
            titles.append(title)
        if len(titles) >= limit:
            break
    if not titles:
        return []
    return _wikimedia_title_lookup(titles, kind, limit, timeout, retries)


def _wikimedia_category_members(
    category: str, kind: str, limit: int, timeout: int, retries: int
) -> list[dict]:
    """Fallback for category queries via categorymembers (no CirrusSearch)."""
    name = str(category or "").strip().strip('"').strip("'").strip()
    if not name:
        return []
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "generator": "categorymembers",
        "gcmtitle": "Category:" + name,
        "gcmtype": "file",
        "gcmlimit": str(max(1, min(50, int(limit)))),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "640",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    payload = get_json(url, timeout=timeout, retries=retries)
    error = _wikimedia_api_error(payload, "category members")
    if error:
        raise error
    pages = (payload.get("query") or {}).get("pages") or []
    return _wikimedia_results_from_pages(pages, kind, limit)


def _wikimedia_category_from_query(query: str) -> Optional[str]:
    match = re.match(r"(?i)^\s*(?:category|cat)\s*:\s*(.+?)\s*$", str(query or ""))
    if match:
        return match.group(1).strip().strip('"').strip("'") or None
    match = re.search(r'(?i)\bincategory\s*:\s*"([^"]+)"', str(query or ""))
    if match:
        return match.group(1).strip() or None
    return None


def _wikimedia_explicit_file_title(query: str) -> Optional[str]:
    match = re.match(r"(?i)^\s*file\s*:\s*(\S.*)$", str(query or ""))
    if not match:
        return None
    title = match.group(1).strip()
    return f"File:{title}" if title else None


def _wikimedia_wikidata(
    query: str, kind: str, limit: int, timeout: int, retries: int
) -> list[dict]:
    """Fallback via Wikipedia -> Wikidata COM files/category for known entities."""
    wiki_params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "generator": "search",
        "gsrsearch": " ".join(str(query or "").split()),
        "gsrlimit": "1",
        "prop": "pageprops",
        "ppprop": "wikibase_item",
    }
    wiki_url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(wiki_params)
    wiki_payload = get_json(wiki_url, timeout=timeout, retries=retries)
    wiki_error = _wikimedia_api_error(wiki_payload, "Wikipedia lookup")
    if wiki_error:
        raise wiki_error
    pages = (wiki_payload.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):
        pages = list(pages.values())
    qid: Optional[str] = None
    for page in pages:
        if not isinstance(page, dict):
            continue
        props = page.get("pageprops") or {}
        if isinstance(props, dict) and props.get("wikibase_item"):
            qid = str(props["wikibase_item"]).strip()
            break
    if not qid:
        return []
    wd_params = {
        "action": "wbgetentities",
        "format": "json",
        "ids": qid,
        "props": "claims",
    }
    wd_url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(wd_params)
    wd_payload = get_json(wd_url, timeout=timeout, retries=retries)
    wd_error = _wikimedia_api_error(wd_payload, "Wikidata lookup")
    if wd_error:
        raise wd_error
    entity = ((wd_payload.get("entities") or {}).get(qid)) or {}
    claims = entity.get("claims") if isinstance(entity, dict) else {}
    claims = claims if isinstance(claims, dict) else {}

    def claim_strings(prop: str) -> list[str]:
        values: list[str] = []
        for claim in claims.get(prop) or []:
            if not isinstance(claim, dict) or claim.get("rank") == "deprecated":
                continue
            snak = claim.get("mainsnak") or {}
            datavalue = snak.get("datavalue") or {}
            value = datavalue.get("value")
            if isinstance(value, str) and value.strip():
                values.append(value.strip())
        return values

    image_values = claim_strings("P18")
    video_values = claim_strings("P10")
    category_values = claim_strings("P373")
    titles: list[str] = []
    if kind == "video":
        titles.extend(video_values)
    elif kind == "image":
        titles.extend(image_values)
    else:
        titles.extend(image_values + video_values)
    deduped_titles: list[str] = []
    seen: set[str] = set()
    for title in titles:
        key = title.replace("_", " ").casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped_titles.append(title)
        if len(deduped_titles) >= 20:
            break
    results: list[dict] = []
    if deduped_titles:
        results.extend(_wikimedia_title_lookup(deduped_titles, kind, limit, timeout, retries))
    if len(results) < limit and category_values:
        try:
            category_results = _wikimedia_category_members(
                category_values[0], kind, limit - len(results), timeout, retries
            )
        except Exception:  # noqa: BLE001 - title results remain useful
            category_results = []
        existing = {str(item.get("media_url") or item.get("page_url") or "") for item in results}
        for item in category_results:
            identity = str(item.get("media_url") or item.get("page_url") or "")
            if identity and identity in existing:
                continue
            results.append(item)
            if len(results) >= limit:
                break
    return results[:limit]


def _wikimedia_fallback(
    kind: str,
    query: str,
    limit: int,
    timeout: int,
    retries: int,
    primary_error: Exception,
) -> WikimediaSearchResult:
    """Try non-CirrusSearch fallbacks after CirrusSearch stays busy."""
    primary_message = str(primary_error) or type(primary_error).__name__
    fallback_errors: list[str] = []

    def attempt(label: str, func: Any) -> Optional[list[dict]]:
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - keep trying bounded fallbacks
            fallback_errors.append(f"{label}: {exc}")
            return None

    stages: list[tuple[str, Any]] = []
    category = _wikimedia_category_from_query(query)
    if category:
        stages.append(
            (
                "Commons category members",
                lambda: _wikimedia_category_members(category, kind, limit, timeout, retries),
            )
        )
    stages.extend(
        [
            (
                "MediaSearch REST",
                lambda: _wikimedia_mediasearch(query, kind, limit, timeout, retries),
            ),
            (
                "Wikipedia/Wikidata Commons files",
                lambda: _wikimedia_wikidata(query, kind, limit, timeout, retries),
            ),
        ]
    )

    completed_any = False
    for label, func in stages:
        results = attempt(label, func)
        if results is None:
            continue
        completed_any = True
        if results:
            warning = (
                f"Wikimedia search fallback: {primary_message}; used {label} for {query!r}"
            )
            if fallback_errors:
                warning += "; earlier fallback error: " + "; ".join(fallback_errors)
            return WikimediaSearchResult(results[:limit], [warning])
        # A fallback that succeeded with zero results is not an error; keep
        # trying other bounded fallbacks in case they know the entity.
        fallback_errors.append(f"{label}: returned no results")

    if completed_any:
        warning = (
            f"Wikimedia search fallback: {primary_message}; fallbacks returned no results for {query!r}"
        )
        if fallback_errors:
            warning += " (" + "; ".join(fallback_errors[:3]) + ")"
        return WikimediaSearchResult([], [warning])

    detail = "; ".join(fallback_errors) if fallback_errors else "no fallback stage available"
    raise RuntimeError(f"{primary_message}; fallback failed: {detail}") from primary_error


def _wikimedia(kind: str, query: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    key = _wikimedia_cache_key(kind, query, limit)
    cached = _wikimedia_cache_get(key)
    if cached is not None:
        return cached

    explicit_title = _wikimedia_explicit_file_title(query)
    if explicit_title:
        try:
            items = _wikimedia_title_lookup([explicit_title], kind, limit, timeout, retries)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Wikimedia API error: title lookup failed: {exc}") from exc
        results = WikimediaSearchResult(items)
        _wikimedia_cache_put(key, results, results.warnings)
        return results

    try:
        items = _wikimedia_primary(kind, query, limit, timeout, retries)
        results = WikimediaSearchResult(items)
        _wikimedia_cache_put(key, results, [])
        return results
    except Exception as primary_error:  # noqa: BLE001 - fall back to non-Cirrus endpoints
        message = str(primary_error).lower()
        if "http 429" in message or "retry after" in message or "rate limit" in message:
            # Respect explicit rate limits instead of trying another endpoint.
            raise
        fallback_result = _wikimedia_fallback(
            kind, query, limit, timeout, retries, primary_error
        )
        _wikimedia_cache_put(key, fallback_result, fallback_result.warnings)
        return fallback_result


def search_wikimedia(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    kinds = ["video", "image"] if kind == "all" else [kind]
    if len(kinds) == 1:
        return _wikimedia(kinds[0], query, limit, timeout, retries)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_wikimedia, each, query, limit, timeout, retries) for each in kinds]
        groups, errors, warnings = [], [], []
        for future in futures:
            try:
                items = future.result()
                groups.append(items)
                warnings.extend(getattr(items, "warnings", []) or [])
            except Exception as exc:  # noqa: BLE001
                groups.append([])
                errors.append(exc)
    if errors and not any(groups):
        raise errors[0]
    if errors:
        for exc in errors:
            warnings.append(f"Wikimedia partial search failure: {exc}")
    merged = interleave(groups, limit)
    return WikimediaSearchResult(merged, warnings)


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
                width=row.get("width"),
                height=row.get("height"),
                size_bytes=row.get("filesize"),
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


def _archive_video_choice(meta: dict) -> tuple[str, dict, list[dict]]:
    """Pick an Archive video derivative; returns (name, chosen entry, all video files)."""
    files = meta.get("files") or []
    candidates: list[tuple[int, str, dict]] = []
    for item in files:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        lower = name.lower()
        fmt = str(item.get("format") or "").lower()
        if not lower.endswith((".mp4", ".webm", ".ogv", ".mov")):
            continue
        score = 5
        if lower.endswith(".mp4"):
            if "512kb" in fmt or "512kb" in lower:
                score = 0
            elif "mpeg4" in fmt:
                score = 1
            elif "h.264" in fmt or "h264" in fmt or "avc" in fmt:
                score = 2
            else:
                score = 3
        elif lower.endswith(".webm"):
            score = 4
        candidates.append((score, name, item))
    if not candidates:
        raise RuntimeError("Internet Archive item has no downloadable video derivative")
    candidates.sort(key=lambda triple: (triple[0], len(triple[1])))
    return candidates[0][1], candidates[0][2], [entry for _score, _name, entry in candidates]


def _archive_video_evidence(chosen: dict, files: list[dict]) -> dict:
    width = _positive_int(chosen.get("width"))
    height = _positive_int(chosen.get("height"))
    duration = _as_number(chosen.get("length")) or _as_number(chosen.get("duration"))
    size = _positive_int(chosen.get("size"))
    for item in files:
        if width is None:
            width = _positive_int(item.get("width"))
        if height is None:
            height = _positive_int(item.get("height"))
        if duration is None:
            duration = _as_number(item.get("length")) or _as_number(item.get("duration"))
        if width is not None and height is not None and duration is not None:
            break
    return {
        "width": width,
        "height": height,
        "duration": round(duration, 3) if duration is not None else None,
        "size_bytes": size,
    }


def _enrich_archive_items(items: list[dict], timeout: int) -> list[dict]:
    targets = [
        item
        for item in items
        if item.get("kind") == "video" and item.get("identifier") and not item.get("media_url")
    ]
    if not targets:
        return items

    def enrich(item: dict) -> None:
        identifier = str(item["identifier"])
        try:
            meta = get_json(
                "https://archive.org/metadata/" + urllib.parse.quote(identifier, safe=""),
                timeout=timeout,
                retries=0,
            )
        except Exception as exc:  # noqa: BLE001 - metadata enrichment is best-effort
            item["media_error"] = f"archive metadata unavailable: {str(exc)[:120]}"
            return
        try:
            name, chosen, files = _archive_video_choice(meta)
        except Exception as exc:  # noqa: BLE001
            item["auto_downloadable"] = False
            item["media_error"] = str(exc)[:160]
            return
        item["media_url"] = (
            "https://archive.org/download/"
            + urllib.parse.quote(identifier, safe="")
            + "/"
            + urllib.parse.quote(name, safe="/")
        )
        for key, value in _archive_video_evidence(chosen, files).items():
            if value is not None and item.get(key) is None:
                item[key] = value

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
        futures = [pool.submit(enrich, item) for item in targets]
        for future in futures:
            try:
                future.result()
            except Exception:  # noqa: BLE001
                continue
    return items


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
                identifier=identifier,
                width=doc.get("width"),
                height=doc.get("height"),
                duration=doc.get("duration") or doc.get("length"),
                size_bytes=doc.get("item_size") or doc.get("size"),
            )
        )
    return _enrich_archive_items(items, timeout=timeout)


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
# Optional stock/creator lane (official APIs, optional env keys)
# --------------------------------------------------------------------------

STOCK_ENV_KEYS = tuple(sorted({name for meta in STOCK_PROVIDERS.values() for name in meta["env"]}))


def parse_dotenv(text: str) -> dict[str, str]:
    """Parse a simple project .env file (KEY=VALUE, optional export/quotes).

    Stdlib-only and deliberately small: blank lines and ``#`` comments are
    ignored, keys must look like environment names, and values may be single-
    or double-quoted. Values are returned for the caller only; callers must
    never print or persist them.
    """
    values: dict[str, str] = {}
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = raw_value.strip()
        stripped = False
        if value and value[0] in ("'", '"'):
            quote = value[0]
            end = value.find(quote, 1)
            if end != -1:
                remainder = value[end + 1:].strip()
                if not remainder or remainder.startswith("#"):
                    inner = value[1:end]
                    if quote == '"':
                        inner = (
                            inner.replace("\\n", "\n")
                            .replace("\\r", "\r")
                            .replace("\\t", "\t")
                            .replace('\\"', '"')
                            .replace("\\\\", "\\")
                        )
                    value = inner
                    stripped = True
        if not stripped:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
        values[key] = value
    return values


def load_project_env(
    env_file: Optional[Any] = None,
    environ: Optional[dict] = None,
) -> dict:
    """Load optional stock API keys from a project .env into the environment.

    Only the known stock-provider key names are imported, so a .env file cannot
    inject unrelated environment variables. Existing environment variables are
    never overridden. Returns metadata with file path, whether it exists and
    the *names* of keys loaded (never key values).
    """
    target = os.environ if environ is None else environ
    if env_file is None:
        path = Path.cwd() / ".env"
    else:
        path = Path(str(env_file)).expanduser()
    info: dict = {"path": str(path), "exists": path.is_file(), "loaded": [], "error": None}
    if not info["exists"]:
        return info
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    parsed = parse_dotenv(text)
    for name in STOCK_ENV_KEYS:
        value = str(parsed.get(name) or "").strip()
        if not value:
            continue
        if str(target.get(name) or "").strip():
            continue  # never override an already-set environment value
        target[name] = value
        info["loaded"].append(name)
    return info


def stock_api_key(provider: str, env: Optional[dict] = None) -> Optional[str]:
    """Return the configured API key for a stock provider, or None.

    With ``env=None``, process environment variables win and missing stock keys
    are filled from a project ``.env`` in the current directory. Passing an
    explicit mapping uses that mapping only (useful for deterministic tests).
    """
    meta = STOCK_PROVIDERS.get(str(provider or "").strip().lower())
    if not meta:
        return None
    if env is None:
        load_project_env()
        environ = os.environ
    else:
        environ = env
    for name in meta["env"]:
        value = str(environ.get(name) or "").strip()
        if value:
            return value
    return None


def stock_configured(provider: str, env: Optional[dict] = None) -> bool:
    return bool(stock_api_key(provider, env))


def configured_stock_sources(env: Optional[dict] = None) -> list[str]:
    return [provider for provider in STOCK_SOURCES if stock_configured(provider, env)]


def _stock_missing_message(provider: str) -> str:
    meta = STOCK_PROVIDERS.get(provider) or {"label": provider, "env": ()}
    env_names = " or ".join(meta.get("env") or ())
    return (
        f"{meta.get('label', provider)} API key not configured: set {env_names} in the environment or a project "
        f".env to enable the optional {provider} stock source; run `sa.py doctor --check-stock` to check providers. "
        f"Keyless automated coverage is lanes 2 and 4; see the stock prompt"
    )


def _stock_page_slug(row: dict, kind: str, prefix: str) -> str:
    links = row.get("links") if isinstance(row.get("links"), dict) else {}
    page = str(row.get("url") or row.get("pageURL") or links.get("html") or "")
    path = urllib.parse.urlsplit(page).path.strip("/")
    slug = path.rsplit("/", 1)[-1] if path else ""
    slug = re.sub(r"-\d+$", "", slug).replace("-", " ").strip()
    if re.fullmatch(r"\d+", slug):
        slug = ""
    identifier = row.get("id") or "item"
    return slug or f"{prefix} {kind} {identifier}"


def _stock_search_urls(provider: str, query: str) -> Optional[dict]:
    text = str(query or "").strip()
    if not text:
        return None
    quoted = urllib.parse.quote(text)
    slug = urllib.parse.quote(text.lower().replace(" ", "-"))
    if provider == "pexels":
        return {
            "video": f"https://www.pexels.com/search/videos/{quoted}/",
            "image": f"https://www.pexels.com/search/{quoted}/",
        }
    if provider == "pixabay":
        return {
            "video": f"https://pixabay.com/videos/search/{quoted}/",
            "image": f"https://pixabay.com/images/search/{quoted}/",
        }
    if provider == "unsplash":
        return {"image": f"https://unsplash.com/s/photos/{slug}"}
    return None


def stock_guidance(query: Any = None, env: Optional[dict] = None) -> dict:
    """Describe the optional stock lane and give an actionable search prompt.

    ``scout.render_markdown`` and ``sa.py find`` embed this block so keyless
    callers see that automated coverage is lanes 2/4 and agents get a concrete
    stock-search prompt with citation and licence caveats.
    """
    if env is None:
        load_project_env()
        environ = os.environ
    else:
        environ = env
    configured = configured_stock_sources(environ)
    unconfigured = [provider for provider in STOCK_SOURCES if provider not in configured]
    providers: dict = {}
    for provider, meta in STOCK_PROVIDERS.items():
        entry = {
            "configured": provider in configured,
            "env": list(meta["env"]),
            "kinds": list(meta["kinds"]),
            "license": meta["license"],
            "license_url": meta["license_url"],
            "home": meta["home"],
        }
        urls = _stock_search_urls(provider, str(query or ""))
        if urls:
            entry["search_urls"] = urls
        providers[provider] = entry
    query_text = str(query or "your subject").strip() or "your subject"
    links: list[str] = []
    for label, url in (
        ("Pexels", f"https://www.pexels.com/search/videos/{urllib.parse.quote(query_text)}/"),
        ("Pixabay", f"https://pixabay.com/videos/search/{urllib.parse.quote(query_text)}/"),
        ("Unsplash", f"https://unsplash.com/s/photos/{urllib.parse.quote(query_text.lower().replace(' ', '-'))}"),
        ("Mixkit", "https://mixkit.co/free-stock-video/"),
        ("Coverr", "https://coverr.co/"),
    ):
        links.append(f"{label}: {url}")
    prompt = (
        f'Find stock/creator b-roll for "{query_text}" in visual terms: subject + setting + shot type + light/mood. '
        "Automated keyless coverage is lanes 2 and 4; this is a lane 3 stock lead. "
        f"Suggested site searches — {'; '.join(links)}. "
        "Optional API-backed CLI sources: Pexels and Pixabay (video + images) when PEXELS_API_KEY / PIXABAY_API_KEY are set, "
        "and Unsplash (images only) when UNSPLASH_ACCESS_KEY or UNSPLASH_API_KEY is set. "
        "Keys are read from the environment and a project .env in the current directory (environment values win; only these stock key names are loaded). "
        "Run `sa.py doctor --check-stock` to see which providers are configured. "
        "Mixkit and Coverr have no public search API: search their sites directly. "
        "For every chosen clip, cite the item page URL, creator/photographer, licence name and licence URL "
        "(Pexels License, Pixabay Content License, Mixkit License, Coverr License, Unsplash License), and note restrictions "
        "(attribution, no resale, identifiable people/brands). Verify the licence on the item page before use and record the signal "
        "in sources.json; Source Anything records signals, not clearance."
    )
    note = (
        "Automated keyless coverage is lanes 2 and 4: open/archive sources (Wikimedia Commons, Openverse, Internet Archive, NASA) "
        "and platform/community search (YouTube via sa.py find). Lane 3 stock libraries are optional: Pexels, Pixabay and Unsplash "
        "run only when their free API keys are set in the environment or a project .env (existing environment values win); "
        "run `sa.py doctor --check-stock` to check configured/missing providers. Mixkit and Coverr remain agent/site-search leads. "
        "No keys, auth or rate limits are bypassed; key values are never printed."
    )
    return {
        "configured": configured,
        "unconfigured": unconfigured,
        "providers": providers,
        "keyless_automated_lanes": ["lane 2: open & archive", "lane 4: platforms & community"],
        "note": note,
        "prompt": prompt,
    }


def search_pexels(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    key = stock_api_key("pexels")
    if not key:
        raise RuntimeError(_stock_missing_message("pexels"))
    meta = STOCK_PROVIDERS["pexels"]
    headers = {"Authorization": key}
    kinds = ["video", "image"] if kind == "all" else [kind]
    groups: list[list[dict]] = []
    for one_kind in kinds:
        items: list[dict] = []
        if one_kind == "video":
            params = {"query": query, "per_page": str(max(1, min(80, int(limit)))), "page": "1"}
            url = "https://api.pexels.com/videos/search?" + urllib.parse.urlencode(params)
            payload = get_json(url, timeout=timeout, retries=retries, headers=headers)
            for row in (payload.get("videos") or [])[:limit]:
                if not isinstance(row, dict):
                    continue
                files = [
                    item
                    for item in (row.get("video_files") or [])
                    if isinstance(item, dict) and item.get("link")
                ]
                mp4s = [
                    item
                    for item in files
                    if str(item.get("file_type") or "").lower() == "video/mp4"
                    or str(item.get("link") or "").lower().split("?")[0].endswith(".mp4")
                ]
                candidates = mp4s or files
                candidates.sort(
                    key=lambda item: (
                        _as_number(item.get("height")) or 0.0,
                        _as_number(item.get("width")) or 0.0,
                        _as_number(item.get("size")) or 0.0,
                    ),
                    reverse=True,
                )
                chosen = candidates[0] if candidates else {}
                user = row.get("user") if isinstance(row.get("user"), dict) else {}
                items.append(
                    result(
                        source="pexels",
                        kind="video",
                        title=clean_text(row.get("alt")) or clean_text(_stock_page_slug(row, "video", "Pexels")),
                        page_url=row.get("url"),
                        media_url=chosen.get("link"),
                        thumbnail_url=row.get("image"),
                        author=clean_text(user.get("name"), 160),
                        license=meta["license"],
                        license_url=meta["license_url"],
                        provider=meta["label"],
                        width=chosen.get("width") or row.get("width"),
                        height=chosen.get("height") or row.get("height"),
                        duration=row.get("duration"),
                        size_bytes=chosen.get("size"),
                        license_tier="open",
                    )
                )
        else:
            params = {"query": query, "per_page": str(max(1, min(80, int(limit)))), "page": "1"}
            url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode(params)
            payload = get_json(url, timeout=timeout, retries=retries, headers=headers)
            for row in (payload.get("photos") or [])[:limit]:
                if not isinstance(row, dict):
                    continue
                src = row.get("src") if isinstance(row.get("src"), dict) else {}
                items.append(
                    result(
                        source="pexels",
                        kind="image",
                        title=clean_text(row.get("alt")) or clean_text(_stock_page_slug(row, "image", "Pexels")),
                        page_url=row.get("url"),
                        media_url=src.get("original") or src.get("large2x") or src.get("large"),
                        thumbnail_url=src.get("medium") or src.get("small"),
                        author=clean_text(row.get("photographer"), 160),
                        license=meta["license"],
                        license_url=meta["license_url"],
                        provider=meta["label"],
                        width=row.get("width"),
                        height=row.get("height"),
                        license_tier="open",
                    )
                )
        groups.append(items)
    if len(groups) == 1:
        return groups[0][:limit]
    return interleave(groups, limit)


def search_pixabay(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    key = stock_api_key("pixabay")
    if not key:
        raise RuntimeError(_stock_missing_message("pixabay"))
    meta = STOCK_PROVIDERS["pixabay"]
    kinds = ["video", "image"] if kind == "all" else [kind]
    groups: list[list[dict]] = []
    per_page = str(max(3, min(50, int(limit))))
    for one_kind in kinds:
        items: list[dict] = []
        if one_kind == "video":
            params = {"key": key, "q": query, "per_page": per_page, "page": "1", "safesearch": "true"}
            url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(params)
            payload = get_json(url, timeout=timeout, retries=retries)
            for row in (payload.get("hits") or [])[:limit]:
                if not isinstance(row, dict):
                    continue
                videos = row.get("videos") if isinstance(row.get("videos"), dict) else {}
                chosen: dict = {}
                for size_name in ("large", "medium", "small", "tiny"):
                    candidate = videos.get(size_name)
                    if isinstance(candidate, dict) and candidate.get("url"):
                        chosen = candidate
                        break
                items.append(
                    result(
                        source="pixabay",
                        kind="video",
                        title=clean_text(row.get("tags"), 160) or f"Pixabay video {row.get('id') or 'item'}",
                        page_url=row.get("pageURL"),
                        media_url=chosen.get("url"),
                        thumbnail_url=None,
                        author=clean_text(row.get("user"), 160),
                        license=meta["license"],
                        license_url=meta["license_url"],
                        provider=meta["label"],
                        width=chosen.get("width"),
                        height=chosen.get("height"),
                        duration=row.get("duration"),
                        size_bytes=chosen.get("size"),
                        license_tier="open",
                    )
                )
        else:
            params = {"key": key, "q": query, "per_page": per_page, "page": "1", "safesearch": "true"}
            url = "https://pixabay.com/api/?" + urllib.parse.urlencode(params)
            payload = get_json(url, timeout=timeout, retries=retries)
            for row in (payload.get("hits") or [])[:limit]:
                if not isinstance(row, dict):
                    continue
                items.append(
                    result(
                        source="pixabay",
                        kind="image",
                        title=clean_text(row.get("tags"), 160) or f"Pixabay image {row.get('id') or 'item'}",
                        page_url=row.get("pageURL"),
                        media_url=row.get("largeImageURL") or row.get("webformatURL"),
                        thumbnail_url=row.get("previewURL") or row.get("webformatURL"),
                        author=clean_text(row.get("user"), 160),
                        license=meta["license"],
                        license_url=meta["license_url"],
                        provider=meta["label"],
                        width=row.get("imageWidth"),
                        height=row.get("imageHeight"),
                        license_tier="open",
                    )
                )
        groups.append(items)
    if len(groups) == 1:
        return groups[0][:limit]
    return interleave(groups, limit)


def search_unsplash(query: str, kind: str, limit: int, timeout: int, retries: int = 1) -> list[dict]:
    if kind == "video":
        return []  # Unsplash has no video endpoint
    key = stock_api_key("unsplash")
    if not key:
        raise RuntimeError(_stock_missing_message("unsplash"))
    meta = STOCK_PROVIDERS["unsplash"]
    params = {"query": query, "per_page": str(max(1, min(30, int(limit)))), "page": "1"}
    url = "https://api.unsplash.com/search/photos?" + urllib.parse.urlencode(params)
    payload = get_json(
        url,
        timeout=timeout,
        retries=retries,
        headers={"Authorization": f"Client-ID {key}", "Accept-Version": "v1"},
    )
    items: list[dict] = []
    for row in (payload.get("results") or [])[:limit]:
        if not isinstance(row, dict):
            continue
        urls = row.get("urls") if isinstance(row.get("urls"), dict) else {}
        links = row.get("links") if isinstance(row.get("links"), dict) else {}
        user = row.get("user") if isinstance(row.get("user"), dict) else {}
        items.append(
            result(
                source="unsplash",
                kind="image",
                title=clean_text(row.get("alt_description") or row.get("description"), 180)
                or f"Unsplash photo {row.get('id') or 'item'}",
                page_url=links.get("html"),
                media_url=urls.get("raw") or urls.get("full") or urls.get("regular"),
                thumbnail_url=urls.get("small") or urls.get("thumb"),
                author=clean_text(user.get("name"), 160),
                license=meta["license"],
                license_url=meta["license_url"],
                provider=meta["label"],
                width=row.get("width"),
                height=row.get("height"),
                license_tier="open",
            )
        )
    return items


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
    "pexels": search_pexels,
    "pixabay": search_pixabay,
    "unsplash": search_unsplash,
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

    normalized_sources: list[str] = []
    for source in sources:
        if str(source).strip().lower() == "stock":
            targets = configured_stock_sources() or list(STOCK_SOURCES)
            normalized_sources.extend(targets)
        else:
            normalized_sources.append(source)
    tasks: list[tuple[str, str]] = []
    for source in normalized_sources:
        kinds = ["video", "image"] if kind == "all" else [kind]
        for one_kind in kinds:
            if source == "openverse" and one_kind == "video":
                continue  # Openverse has no video endpoint
            if source == "unsplash" and one_kind == "video":
                continue  # Unsplash is images only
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
    for source in normalized_sources:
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
                    for warning in getattr(items, "warnings", []) or []:
                        add_error(source, one_kind, warning)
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
                for warning in getattr(items, "warnings", []) or []:
                    add_error(source, kind, warning)
                merged.extend(items or [])
            if merged:
                ranked = rank_open_results(dedupe_results(merged), queries)
                results.extend(ranked[:limit])

    return {
        "query": queries[0],
        "queries": queries,
        "kind": kind,
        "results": results,
        "errors": errors,
        "stock": stock_guidance(queries[0]),
    }


def _format_resolution(item: dict) -> Optional[str]:
    width = _positive_int(item.get("width"))
    height = _positive_int(item.get("height"))
    if width and height:
        return f"{width}x{height}"
    if height:
        return f"{height}p"
    return None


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
        "pexels": "Pexels (stock, optional key)",
        "pixabay": "Pixabay (stock, optional key)",
        "unsplash": "Unsplash (stock, optional key)",
    }
    for source in ALL_SOURCES:
        group = [item for item in results if item["source"] == source]
        if not group:
            continue
        lines.append(f"### {names[source]} ({counts[source]})")
        for number, item in enumerate(group, 1):
            title = (item.get("title") or "Untitled").replace("\n", " ")
            meta = [item.get("kind") or "media", item.get("license") or "unknown"]
            tier = item.get("license_tier")
            if tier:
                meta.append(f"{tier} tier")
            resolution = _format_resolution(item)
            if resolution:
                meta.append(resolution)
            duration = _format_evidence_duration(item.get("duration"))
            if duration:
                meta.append(duration)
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

    stock = payload.get("stock")
    if isinstance(stock, dict) and stock.get("prompt"):
        lines.append("### Stock lane (lane 3)")
        lines.append(stock.get("note") or "")
        lines.append("")
        lines.append(f"Prompt: {stock['prompt']}")
        lines.append("")

    lines.append("Open each candidate page and confirm the licence before use. Results are candidates, not clearances.")
    return "\n".join(lines)


def parse_sources(value: str) -> list[str]:
    requested = [raw.strip().lower() for raw in value.split(",") if raw.strip()]
    if not requested or "all" in requested:
        return list(SOURCES)
    chosen: list[str] = []
    for raw in requested:
        if raw == "stock":
            targets = configured_stock_sources() or list(STOCK_SOURCES)
            for name in targets:
                if name not in chosen:
                    chosen.append(name)
            continue
        name = ALIASES.get(raw, raw)
        if name not in ALL_SOURCES:
            raise argparse.ArgumentTypeError(
                f"unknown source '{raw}' (choose from: {', '.join(ALL_SOURCES)}, stock, all)"
            )
        if name not in chosen:
            chosen.append(name)
    return [source for source in ALL_SOURCES if source in chosen]


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(
        prog="scout.py",
        description=(
            "Search open media sources without API keys (Wikimedia Commons, Openverse, Internet Archive, NASA), "
            "plus optional key-gated stock sources (Pexels, Pixabay, Unsplash via --source stock or names)."
        ),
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
        help=(
            "comma-separated: wikimedia, openverse, archive, nasa, stock, pexels, pixabay, unsplash, or all "
            "(default: all keyless). Openverse/Unsplash are images only; stock APIs need optional keys."
        ),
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

#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""verify.py - evidence-based candidate verification for Source Anything.

`sa.py find` used to rank candidates with title-keyword guesswork. This module
replaces that with an explicit verification layer:

  * parse_intent()          Turn a subject, shot angle and optional user words
                            into a structured intent (subject terms, aliases,
                            years/seasons, exclusions, gender, sport code,
                            angle terms, duration expectations).
  * verify_candidate()      Score a candidate dict (title, channel, verified,
                            duration, views, description) into a 0..1
                            confidence plus human-readable signals/reasons.
  * candidate_keys() /      Dedupe across angles by video id and normalised
    dedupe_candidates()     title.
  * lookup_video_moments()  Deep mode: metadata-only yt-dlp lookup of chapters
                            and manual/auto subtitles (skip-download, bounded
                            timeout, per-id cache, temp dir) to find matching
                            cue timestamps and improve confidence.
  * apply_lookup()          Fold deep evidence into a verification result.

Standard library only, Python 3.9+. The scoring is heuristic: it never claims
to have watched the footage and it never blocks, refuses or gates a candidate.
A low confidence is a prompt to check the frames and source page yourself.

Source Anything records signals only; the user is responsible for verifying
identity, rights and terms.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import subprocess
import tempfile
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

VERIFY_VERSION = 1
DEEP_CACHE_VERSION = 2
PROBE_CACHE_VERSION = 2
DEFAULT_MIN_CONFIDENCE = 0.6
GENERIC_MIN_CONFIDENCE = 0.42
DEFAULT_MIN_HEIGHT = 1080
ARCHIVE_MIN_HEIGHT = 480
AUTO_MIN_HEIGHT = "auto"
ARCHIVE_MAX_YEAR = 1995
CONFIDENCE_K = 0.6
CONFIDENCE_CENTER = 0.8
HARD_MISMATCH_CAP = 0.6
HARD_MISMATCH_CODES = {
    "wrong_sport_code", "year_mismatch", "season_mismatch", "season_number_mismatch",
    "wrong_matchup", "excluded_term", "excluded_women", "lookalike_number", "wrong_gender",
}
MAX_SUB_BYTES = 4 * 1024 * 1024
MAX_CUES = 6000

# --------------------------------------------------------------------------
# Text normalisation helpers
# --------------------------------------------------------------------------

PHRASE_STOPWORDS = {
    "the", "a", "an", "of", "and", "in", "on", "for", "to", "with", "at", "by",
    "vs", "v", "versus", "from", "is", "are", "was", "were", "be", "or", "but",
    "as", "that", "this", "it", "its", "feat", "ft",
}
SUBJECT_NOISE = PHRASE_STOPWORDS | {
    "best", "top", "shots", "shot", "moments", "moment", "clips", "clip",
    "highlights", "highlight", "video", "videos", "official", "footage", "full",
    "hd", "4k", "8k", "1080p", "720p", "2160p", "hq", "season", "seasons",
}
TITLE_NOISE = PHRASE_STOPWORDS | {
    "official", "video", "videos", "hd", "4k", "8k", "1080p", "720p", "2160p",
    "hq", "audio", "remastered", "remaster", "full", "clip", "clips", "lyric",
    "lyrics",
}


def normalize_text(text: Any) -> str:
    """Lowercase, strip diacritics and normalise dashes/apostrophes."""
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = (
        raw.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2212", "-")
    )
    return raw.lower()


def tokenize(text: Any) -> list[str]:
    """Split text into tokens; strip possessives and split mixed alnum words.

    Short designators such as ``f1``, ``s5``, ``t20`` and ``lh44`` stay whole;
    longer glues like ``pixel10``/``formula1`` also yield their letter and
    digit parts so "Pixel 10" matches "Pixel10".
    """
    cleaned = normalize_text(text).replace("'s", "")
    cleaned = cleaned.replace("&", " and ")
    out: list[str] = []
    for tok in re.findall(r"[a-z0-9]+", cleaned):
        out.append(tok)
        if re.match(r"^[a-z]{1,2}\d{1,2}$", tok) or re.match(r"^\d{1,4}[a-z]{1,2}$", tok):
            continue
        match = re.match(r"^([a-z]{2,})(\d+)$", tok)
        if match:
            out.extend([match.group(1), match.group(2)])
            continue
        match = re.match(r"^(\d+)([a-z]{2,})$", tok)
        if match:
            out.extend([match.group(1), match.group(2)])
    return out


_INVARIANT_SINGULARS = {"series", "species", "news", "lewis", "paris", "tennis", "celsius"}


def _singular(tok: str) -> str:
    if len(tok) <= 3 or tok in _INVARIANT_SINGULARS or tok.endswith(("is", "us", "ss")):
        return tok
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith(("ches", "shes", "sses", "xes", "zes", "oes")):
        return tok[:-2]
    if tok.endswith("s"):
        return tok[:-1]
    return tok


def text_tokens(text: Any) -> list[str]:
    """Tokens used for phrase matching: stopwords removed, not singularised."""
    return [tok for tok in tokenize(text) if tok not in PHRASE_STOPWORDS]


def _sing_seq(tokens: Iterable[str]) -> list[str]:
    return [_singular(tok) for tok in tokens]


def _sing_phrase(text: Any) -> list[str]:
    return _sing_seq(text_tokens(text))


def _phrase_key(text: Any) -> str:
    return " ".join(_sing_phrase(text))


def normalize_phrase(text: Any) -> str:
    """Normalised, singularised phrase used for tables and matching."""
    return _phrase_key(text)


def _seq_in(needle: list[str], haystack_sing: list[str]) -> bool:
    """True when ``needle`` (already singularised) appears contiguously."""
    length = len(needle)
    if not length or length > len(haystack_sing):
        return False
    if length == 1:
        return needle[0] in haystack_sing
    first = needle[0]
    last_start = len(haystack_sing) - length
    for index in range(last_start + 1):
        if haystack_sing[index] == first and haystack_sing[index:index + length] == needle:
            return True
    return False


def normalize_title(title: Any) -> str:
    """Normalised title key for cross-angle dedupe (ids are deduped separately)."""
    tokens = [_singular(tok) for tok in tokenize(title) if tok not in TITLE_NOISE]
    return " ".join(tokens)


def format_timestamp(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "?"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _snippet(text: Any, max_len: int = 140) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None or isinstance(value, bool):
            return None
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class DurationSpec:
    label: str
    ideal_min: float
    ideal_max: float
    accept_max: float
    hard_max: float
    compilation: bool = False
    compilation_limit: float = 0.0
    clip: bool = False


@dataclass
class Intent:
    raw_subject: str
    subject: str
    combined: str
    subject_tokens: list[str] = field(default_factory=list)
    alias_phrases: list[list[str]] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    seasons: list[tuple[int, int]] = field(default_factory=list)
    season_numbers: list[int] = field(default_factory=list)
    numbers: list[str] = field(default_factory=list)
    exclusions: list[list[str]] = field(default_factory=list)
    women_required: bool = False
    exclude_women: bool = False
    angle: Optional[str] = None
    angle_key: str = ""
    angle_configured: bool = False
    angle_variants: list[list[str]] = field(default_factory=list)
    angle_query_terms: list[str] = field(default_factory=list)
    sport_codes: list[str] = field(default_factory=list)
    shots: bool = False
    duration: DurationSpec = field(default_factory=lambda: DurationSpec("default", 45, 900, 1800, 3600))
    matchup_sides: list[list[str]] = field(default_factory=list)
    allow_shorts: bool = False
    kind: str = "entity"
    domain: Optional[str] = None
    core_subject: str = ""
    soft_tokens: list[str] = field(default_factory=list)
    date_tokens: list[str] = field(default_factory=list)
    archive: bool = False

    def summary(self) -> dict:
        return intent_summary(self)


def min_confidence_for_intent(intent: Optional[Intent] = None, explicit: Optional[float] = None) -> float:
    """Return the auto-download confidence floor for an intent.

    Entity, sport and news/event requests keep the 0.60 default; generic and
    b-roll requests use a lower 0.42 floor because generic footage titles rarely
    repeat every visual cue. An explicit user ``--min-confidence`` value always
    wins (``0`` disables the floor). Quality/low-value gates are separate and
    still apply regardless of this floor.
    """
    if explicit is not None:
        try:
            value = float(explicit)
        except (TypeError, ValueError):
            value = None
        if value is not None:
            return round(max(0.0, min(1.0, value)), 3)
    if intent is not None and getattr(intent, "kind", None) == "generic":
        return GENERIC_MIN_CONFIDENCE
    return DEFAULT_MIN_CONFIDENCE


# --------------------------------------------------------------------------
# Reference tables (raw forms are normalised at import time)
# --------------------------------------------------------------------------

_RAW_SUBJECT_ALIASES: dict[str, list[str]] = {
    "lionel messi": ["messi", "leo messi"],
    "cristiano ronaldo": ["ronaldo", "cr7"],
    "manchester united": ["man utd", "man united", "manchester utd"],
    "manchester utd": ["manchester united", "man utd"],
    "man utd": ["manchester united", "man united"],
    "manchester city": ["man city"],
    "man city": ["manchester city"],
    "formula 1": ["f1", "formula one"],
    "formula one": ["f1", "formula 1"],
    "f1": ["formula 1", "formula one"],
    "premier league": ["epl"],
    "epl": ["premier league"],
    "champions league": ["ucl"],
    "uefa champions league": ["champions league", "ucl"],
    "ucl": ["champions league"],
    "indian premier league": ["ipl"],
    "ipl": ["indian premier league"],
    "pro kabaddi league": ["pkl", "pro kabaddi"],
    "pro kabaddi": ["pkl"],
    "pkl": ["pro kabaddi league", "pro kabaddi"],
    "six nations": ["6 nations"],
    "6 nations": ["six nations"],
    "united states": ["usa", "us"],
    "usa": ["united states"],
    "new zealand": ["nz"],
    "nz": ["new zealand"],
    "united kingdom": ["uk"],
    "uk": ["united kingdom"],
    "apollo 11": ["apollo xi"],
    "apollo xi": ["apollo 11"],
    "kerch bridge": ["crimean bridge", "crimea bridge", "kertch bridge"],
    "tel aviv": ["telaviv"],
    "icc cricket world cup": ["cricket world cup", "cwc"],
    "cricket world cup": ["cwc"],
    "cwc": ["cricket world cup"],
    "moto gp": ["motogp"],
    "motogp": ["moto gp"],
    "fifa world cup": ["world cup"],
    "new york": ["new york city", "nyc"],
    "new york city": ["new york", "nyc"],
}

_RAW_TOKEN_ALIASES: dict[str, list[str]] = {
    "f1": ["formula 1", "formula one"],
    "epl": ["premier league"],
    "ucl": ["champions league"],
    "ipl": ["indian premier league"],
    "pkl": ["pro kabaddi league", "pro kabaddi"],
    "usa": ["united states", "american"],
    "united states": ["usa", "us", "american"],
    "uk": ["united kingdom", "britain", "british"],
    "uae": ["united arab emirates", "emirati"],
    "nz": ["new zealand", "kiwi"],
    "motogp": ["moto gp"],
    "cwc": ["cricket world cup"],
    # Country/demonym and common news-scene variants (token-level, soft matching).
    "france": ["french"],
    "french": ["france"],
    "israel": ["israeli"],
    "israeli": ["israel"],
    "palestine": ["palestinian"],
    "palestinian": ["palestine"],
    "ukraine": ["ukrainian"],
    "ukrainian": ["ukraine"],
    "russia": ["russian"],
    "russian": ["russia"],
    "iran": ["iranian"],
    "iranian": ["iran"],
    "iraq": ["iraqi"],
    "iraqi": ["iraq"],
    "syria": ["syrian"],
    "syrian": ["syria"],
    "lebanon": ["lebanese"],
    "lebanese": ["lebanon"],
    "egypt": ["egyptian"],
    "egyptian": ["egypt"],
    "turkey": ["turkish", "turkiye"],
    "turkish": ["turkey"],
    "greece": ["greek"],
    "greek": ["greece"],
    "spain": ["spanish"],
    "spanish": ["spain"],
    "italy": ["italian"],
    "italian": ["italy"],
    "germany": ["german"],
    "german": ["germany"],
    "poland": ["polish"],
    "polish": ["poland"],
    "china": ["chinese"],
    "chinese": ["china"],
    "japan": ["japanese"],
    "japanese": ["japan"],
    "korea": ["korean"],
    "korean": ["korea"],
    "india": ["indian"],
    "indian": ["india"],
    "pakistan": ["pakistani"],
    "pakistani": ["pakistan"],
    "afghanistan": ["afghan"],
    "afghan": ["afghanistan"],
    "yemen": ["yemeni"],
    "yemeni": ["yemen"],
    "sudan": ["sudanese"],
    "sudanese": ["sudan"],
    "nigeria": ["nigerian"],
    "nigerian": ["nigeria"],
    "kenya": ["kenyan"],
    "kenyan": ["kenya"],
    "brazil": ["brazilian"],
    "brazilian": ["brazil"],
    "mexico": ["mexican"],
    "mexican": ["mexico"],
    "canada": ["canadian"],
    "canadian": ["canada"],
    "australia": ["australian"],
    "australian": ["australia"],
    "netherlands": ["dutch"],
    "dutch": ["netherlands"],
    "sweden": ["swedish"],
    "swedish": ["sweden"],
    "norway": ["norwegian"],
    "norwegian": ["norway"],
    "denmark": ["danish"],
    "danish": ["denmark"],
    "finland": ["finnish"],
    "finnish": ["finland"],
    "switzerland": ["swiss"],
    "swiss": ["switzerland"],
    "austria": ["austrian"],
    "austrian": ["austria"],
    "belgium": ["belgian"],
    "belgian": ["belgium"],
    "portugal": ["portuguese"],
    "portuguese": ["portugal"],
    "argentina": ["argentine", "argentinian"],
    "chile": ["chilean"],
    "chilean": ["chile"],
    "colombia": ["colombian"],
    "colombian": ["colombia"],
    "venezuela": ["venezuelan"],
    "venezuelan": ["venezuela"],
    "cuba": ["cuban"],
    "cuban": ["cuba"],
    "haiti": ["haitian"],
    "haitian": ["haiti"],
    # Weather/scene adjective variants for generic b-roll queries.
    "rainy": ["rain"],
    "rain": ["rainy"],
    "snowy": ["snow"],
    "snow": ["snowy"],
    "foggy": ["fog"],
    "fog": ["foggy"],
    "windy": ["wind"],
    "wind": ["windy"],
    "cloudy": ["cloud"],
    "cloud": ["cloudy"],
    "stormy": ["storm"],
    "storm": ["stormy"],
    "sunny": ["sun"],
    "sun": ["sunny"],
}

SUBJECT_ALIASES: dict[tuple[str, ...], list[list[str]]] = {}
for _raw_key, _raw_values in _RAW_SUBJECT_ALIASES.items():
    _key = tuple(_sing_phrase(_raw_key))
    _values = []
    for _value in _raw_values:
        _seq = _sing_phrase(_value)
        if _seq and _seq != list(_key) and _seq not in _values:
            _values.append(_seq)
    if _key and _values:
        SUBJECT_ALIASES[_key] = _values
_ALIAS_KEYS = sorted(SUBJECT_ALIASES, key=len, reverse=True)

TOKEN_ALIASES: dict[str, list[list[str]]] = {}
for _raw_key, _raw_values in _RAW_TOKEN_ALIASES.items():
    _key_sing = _singular(_raw_key)
    TOKEN_ALIASES[_key_sing] = [_sing_phrase(v) for v in _raw_values if _sing_phrase(v)]


def _norm_alias_key(raw: str) -> tuple[str, ...]:
    return tuple(_sing_phrase(raw))


def _nfkc_name(raw: str) -> str:
    return _phrase_key(raw)


# --------------------------------------------------------------------------
# News/event and generic-request classification (soft terms)
# --------------------------------------------------------------------------

_RAW_EVENT_GROUPS: dict[str, list[str]] = {
    "strike": [
        "strike", "strikes", "striking", "struck", "airstrike", "airstrikes", "air strike", "air strikes",
        "missile strike", "missile strikes", "drone strike", "drone strikes", "shelling", "shelled",
        "bombing", "bombings", "bombardment", "bombed", "attack", "attacks", "attacked", "attacking",
        "explosion", "explosions", "explode", "explodes", "exploded", "exploding",
        "blast", "blasts", "hit", "hits", "hitting", "damage", "damaged", "damaging", "struck",
    ],
    "protest": [
        "protest", "protests", "protester", "protesters", "demonstration", "demonstrations",
        "demonstrator", "demonstrators", "rally", "rallies", "unrest", "uprising", "revolt",
        "riot", "riots", "clashes", "clash", "marches", "walkout", "walkouts",
    ],
    "conflict": [
        "war", "conflict", "conflicts", "fighting", "battle", "invasion", "offensive",
        "ceasefire", "frontline", "fighting", "troops", "military",
    ],
    "election": [
        "election", "elections", "vote", "votes", "voting", "voters", "poll", "polls",
        "ballot", "ballots", "referendum",
    ],
    "disaster": [
        "earthquake", "earthquakes", "quake", "hurricane", "typhoon", "cyclone", "storm",
        "storms", "flood", "floods", "flooding", "wildfire", "wildfires", "fire", "fires",
        "eruption", "tsunami", "drought", "heatwave", "landslide",
    ],
    "cost_of_living": [
        "cost of living", "cost-of-living", "cost", "costs", "living", "inflation",
        "prices", "price", "bills", "rent", "wages", "economy", "economic", "crisis",
    ],
    "summit": [
        "summit", "summits", "visit", "visits", "talks", "meeting", "meetings",
        "conference", "tour", "trip",
    ],
    "legal": [
        "trial", "trials", "court", "verdict", "sentencing", "arrest", "arrests",
        "charged", "indictment", "probe", "investigation",
    ],
    "launch": [
        "launch", "launches", "unveil", "unveils", "unveiled", "reveal", "reveals",
        "revealed", "keynote", "release", "released", "event",
    ],
    "casualty": [
        "death", "deaths", "died", "funeral", "memorial", "killed", "injured",
        "victims",
    ],
    "aid": [
        "aid", "humanitarian", "refugees", "evacuation", "evacuations", "rescue",
    ],
    "news": ["news", "breaking"],
}

EVENT_GROUP_TOKENS: dict[str, set[str]] = {}
EVENT_TOKEN_GROUPS: dict[str, list[str]] = {}
EVENT_GROUP_SEQUENCES: dict[str, list[list[str]]] = {}
_WEAK_EVENT_TOKENS = {"event", "tour", "trip", "court", "hit", "hits", "fire", "fires"}
for _group_name, _phrases in _RAW_EVENT_GROUPS.items():
    _seqs: list[list[str]] = []
    for _phrase in _phrases:
        _seq = _sing_phrase(_phrase)
        if not _seq:
            continue
        if _seq not in _seqs:
            _seqs.append(_seq)
        for _tok in _seq:
            EVENT_GROUP_TOKENS.setdefault(_tok, set()).add(_group_name)
            _groups = EVENT_TOKEN_GROUPS.setdefault(_tok, [])
            if _group_name not in _groups:
                _groups.append(_group_name)
    EVENT_GROUP_SEQUENCES[_group_name] = _seqs

# Plain-language month tokens; ambiguous "may" is only treated as a month when
# it is clearly paired with a year/event term (handled by classification).
_MONTH_ALIASES: dict[str, list[str]] = {
    "january": ["january", "jan"], "jan": ["january", "jan"],
    "february": ["february", "feb"], "feb": ["february", "feb"],
    "march": ["march", "mar"], "mar": ["march", "mar"],
    "april": ["april", "apr"], "apr": ["april", "apr"],
    "may": ["may"],
    "june": ["june", "jun"], "jun": ["june", "jun"],
    "july": ["july", "jul"], "jul": ["july", "jul"],
    "august": ["august", "aug"], "aug": ["august", "aug"],
    "september": ["september", "sept", "sep"], "sept": ["september", "sept", "sep"], "sep": ["september", "sept", "sep"],
    "october": ["october", "oct"], "oct": ["october", "oct"],
    "november": ["november", "nov"], "nov": ["november", "nov"],
    "december": ["december", "dec"], "dec": ["december", "dec"],
}
_MONTH_KEYS = set(_MONTH_ALIASES)

_GENERIC_SUBJECT_RE = re.compile(
    r"\b(?:b-?roll|stock (?:footage|video|clip|clips)|generic (?:footage|b-?roll|clip)|"
    r"aerial(?: (?:footage|view|shot|video))?|drone (?:footage|shot|video|aerial)|"
    r"timelapse|time-lapse|time lapse|background footage|establishing shot|cutaway|"
    r"ambience|ambient|overlay|vj loops?)\b",
    re.I,
)
_GENERIC_FORMAT_TOKENS = {
    "b", "roll", "broll", "stock", "generic", "aerial", "drone", "timelapse",
    "time", "lapse", "background", "establishing", "cutaway", "ambience", "ambient",
    "atmosphere", "overlay", "vj", "loop", "loops", "footage", "video", "clip", "clips",
}

_PRODUCT_TECH_TOKENS = {
    "robot", "robots", "robotic", "robotics", "humanoid", "humanoids", "android",
    "ai", "llm", "llms", "chatbot", "chatbots", "smartphone", "smartphones", "phone",
    "phones", "iphone", "ipad", "pixel", "laptop", "laptops", "computer", "gpu",
    "gpus", "cpu", "cpus", "chip", "chips", "semiconductor", "semiconductors",
    "console", "consoles", "playstation", "xbox", "nintendo", "vr", "headset",
    "headsets", "wearable", "wearables", "smartwatch", "tablet", "tablets",
    "cybertruck", "tesla", "spacex", "starship", "openai", "anthropic", "nvidia",
    "ubtech", "unitree", "xiaomi", "dji", "waymo", "software", "app", "apps",
    "firmware", "processor", "processors", "electric", "ev", "evs",
}


# --------------------------------------------------------------------------
# Sport codes
# --------------------------------------------------------------------------

SPORT_WORD_CODES: dict[str, set[str]] = {
    "football": {"association_football", "american_football"},
    "soccer": {"association_football"},
    "rugby": {"rugby_union", "rugby_league"},
    "cricket": {"cricket"},
    "basketball": {"basketball"},
    "hockey": {"ice_hockey", "field_hockey"},
    "tennis": {"tennis"},
    "golf": {"golf"},
    "motorsport": {"motorsport"},
}

_SPORT_PARENT = {
    "rugby_union": "rugby",
    "rugby_league": "rugby",
    "ice_hockey": "hockey",
    "field_hockey": "hockey",
}

_RAW_SPORT_MARKERS: list[tuple[str, str]] = [
    ("soccer", "association_football"),
    ("association football", "association_football"),
    ("premier league", "association_football"),
    ("epl", "association_football"),
    ("uefa", "association_football"),
    ("fifa", "association_football"),
    ("la liga", "association_football"),
    ("laliga", "association_football"),
    ("bundesliga", "association_football"),
    ("serie a", "association_football"),
    ("ligue 1", "association_football"),
    ("champions league", "association_football"),
    ("fc barcelona", "association_football"),
    ("real madrid", "association_football"),
    ("manchester united", "association_football"),
    ("manchester city", "association_football"),
    ("liverpool fc", "association_football"),
    ("arsenal", "association_football"),
    ("chelsea", "association_football"),
    ("tottenham", "association_football"),
    ("bayern", "association_football"),
    ("juventus", "association_football"),
    ("psg", "association_football"),
    ("usmnt", "association_football"),
    ("uswnt", "association_football"),
    ("wsl", "association_football"),
    ("football club", "association_football"),
    ("nfl", "american_football"),
    ("american football", "american_football"),
    ("gridiron", "american_football"),
    ("super bowl", "american_football"),
    ("touchdown", "american_football"),
    ("touchdowns", "american_football"),
    ("quarterback", "american_football"),
    ("college football", "american_football"),
    ("cfb", "american_football"),
    ("ncaa football", "american_football"),
    ("rugby union", "rugby_union"),
    ("rugby league", "rugby_league"),
    ("six nations", "rugby_union"),
    ("6 nations", "rugby_union"),
    ("all blacks", "rugby_union"),
    ("springboks", "rugby_union"),
    ("world rugby", "rugby_union"),
    ("super rugby", "rugby_union"),
    ("nrl", "rugby_league"),
    ("nrlw", "rugby_league"),
    ("state of origin", "rugby_league"),
    ("rugby", "rugby"),
    ("cricket", "cricket"),
    ("bcci", "cricket"),
    ("icc", "cricket"),
    ("ipl", "cricket"),
    ("indian premier league", "cricket"),
    ("t20", "cricket"),
    ("odi", "cricket"),
    ("ashes", "cricket"),
    ("wicket", "cricket"),
    ("wickets", "cricket"),
    ("batting", "cricket"),
    ("bowling", "cricket"),
    ("sixer", "cricket"),
    ("basketball", "basketball"),
    ("nba", "basketball"),
    ("wnba", "basketball"),
    ("dunk", "basketball"),
    ("dunks", "basketball"),
    ("three pointers", "basketball"),
    ("march madness", "basketball"),
    ("fiba", "basketball"),
    ("euroleague", "basketball"),
    ("f1", "motorsport"),
    ("formula 1", "motorsport"),
    ("formula one", "motorsport"),
    ("motogp", "motorsport"),
    ("nascar", "motorsport"),
    ("indycar", "motorsport"),
    ("formula e", "motorsport"),
    ("grand prix", "motorsport"),
    ("pole lap", "motorsport"),
    ("onboard", "motorsport"),
    ("overtakes", "motorsport"),
    ("race start", "motorsport"),
    ("nhl", "ice_hockey"),
    ("ice hockey", "ice_hockey"),
    ("stanley cup", "ice_hockey"),
    ("field hockey", "field_hockey"),
    ("wimbledon", "tennis"),
    ("atp", "tennis"),
    ("wta", "tennis"),
    ("roland garros", "tennis"),
    ("pga", "golf"),
    ("lpga", "golf"),
    ("ryder cup", "golf"),
]
SPORT_MARKERS: list[tuple[list[str], str]] = [
    (_sing_phrase(raw), code) for raw, code in _RAW_SPORT_MARKERS if _sing_phrase(raw)
]

PACK_SPORTS: dict[str, list[str]] = {
    "motorsport": ["motorsport"],
    "cricket": ["cricket"],
    "football": ["association_football"],
    "american-football": ["american_football"],
    "rugby": ["rugby_union", "rugby_league"],
    "basketball": ["basketball"],
}

_RAW_ANGLE_SPORTS: dict[str, list[str]] = {
    "touchdowns": ["american_football"],
    "wicket": ["cricket"],
    "wickets": ["cricket"],
    "batting": ["cricket"],
    "bowling": ["cricket"],
    "six": ["cricket"],
    "century celebration": ["cricket"],
    "tries": ["rugby_union", "rugby_league"],
    "scrum": ["rugby_union", "rugby_league"],
    "dunks": ["basketball"],
    "three pointers": ["basketball"],
    "crossover": ["basketball"],
    "onboard": ["motorsport"],
    "overtakes": ["motorsport"],
    "pole lap": ["motorsport"],
    "podium celebration": ["motorsport"],
    "helmet": ["motorsport"],
    "race start": ["motorsport"],
}
ANGLE_SPORTS: dict[str, list[str]] = {
    _phrase_key(raw): codes for raw, codes in _RAW_ANGLE_SPORTS.items()
}


def _sport_label(codes: Iterable[str]) -> str:
    return ", ".join(code.replace("_", " ") for code in codes)


def _sports_compatible(candidate_code: str, allowed: Iterable[str]) -> bool:
    allowed_set = set(allowed)
    if not allowed_set:
        return True
    if candidate_code in allowed_set:
        return True
    parent = _SPORT_PARENT.get(candidate_code)
    if parent and parent in allowed_set:
        return True
    if candidate_code in ("rugby", "hockey"):
        if any(_SPORT_PARENT.get(a) == candidate_code for a in allowed_set):
            return True
    return False


# --------------------------------------------------------------------------
# Angle terms and duration expectations
# --------------------------------------------------------------------------

_RAW_ANGLE_SYNONYMS: dict[str, list[str]] = {
    "onboard": ["onboard", "on-board", "on board", "helmet cam", "cockpit", "driver cam", "pov"],
    "overtakes": ["overtake", "overtakes", "overtaking", "wheel to wheel", "battle", "pass"],
    "pole lap": ["pole lap", "pole", "pole position", "qualifying", "quali"],
    "podium celebration": ["podium", "podium celebration", "celebration", "champagne", "trophy"],
    "helmet": ["helmet", "helmets", "livery"],
    "race start": ["race start", "start", "lights out", "launch", "getaway"],
    "interview": ["interview", "interviews", "press conference", "presser", "speaks", "talks", "q&a"],
    "title win": ["title win", "title", "champion", "championship", "world champion", "clinch", "title celebration"],
    "highlights": ["highlights", "highlight", "recap", "extended highlights", "best moments"],
    "best moments": ["best moments", "best", "top moments", "moments", "highlights"],
    "skills": ["skills", "skill", "tricks", "dribbles", "freestyle", "tekkers"],
    "celebration": ["celebration", "celebrates", "celebrating", "goal celebration"],
    "behind the scenes": ["behind the scenes", "bts", "making of", "inside access"],
    "slow motion": ["slow motion", "slow-mo", "slowmo", "slo-mo", "super slow"],
    "iconic moments": ["iconic moments", "iconic", "legendary", "classic", "unforgettable"],
    "batting": ["batting", "bat", "innings", "knock", "century", "fifty"],
    "bowling": ["bowling", "bowl", "spell", "yorker", "bouncer"],
    "wicket": ["wicket", "wickets", "bowled", "caught", "lbw", "stumped"],
    "six": ["six", "sixes", "maximum", "sixer"],
    "century celebration": ["century", "hundred", "100", "celebration", "ton"],
    "crowd": ["crowd", "fans", "atmosphere", "stadium", "supporters", "chants"],
    "training": ["training", "train", "practice", "nets", "workout", "drills"],
    "goals": ["goal", "goals", "scored", "scoring", "finish"],
    "press conference": ["press conference", "presser", "media conference", "conference", "speaking"],
    "touchdowns": ["touchdown", "touchdowns", "td", "end zone", "endzone"],
    "catches": ["catch", "catches", "reception", "receptions", "one-handed", "grab"],
    "draft highlights": ["draft", "prospect", "scouting", "college highlights"],
    "mic'd up": ["mic'd up", "micd up", "miced up", "mic up", "wired", "wired for sound"],
    "tries": ["try", "tries", "try time", "score", "finish"],
    "big hits": ["big hit", "big hits", "hits", "tackle", "tackles", "big tackle"],
    "scrum": ["scrum", "scrums", "set piece"],
    "dunks": ["dunk", "dunks", "slam", "poster", "jam", "throw down"],
    "three pointers": ["three pointer", "three-pointers", "3 pointer", "3pt", "three", "trey"],
    "crossover": ["crossover", "crossovers", "ankle breaker", "handle"],
    # Generic b-roll angles: morphological/scene synonyms (token-level lemma
    # matching below also covers rain/rainy/raining and neon-lit variants).
    "rain": ["rain", "rainy", "raining", "rainfall", "rainstorm", "drizzle", "drizzly", "wet"],
    "neon": ["neon", "neon-lit", "neon lit", "neon light", "neon lights", "neon sign", "neon signs", "neon glow"],
    "city street": ["city street", "city streets", "street", "streets", "downtown", "urban street"],
    "night": ["night", "nighttime", "night time", "after dark", "nightfall", "nightlife"],
    "hands": ["hands", "hand", "fingers", "fingertips", "hands typing"],
    "aerial": ["aerial", "drone", "drone shot", "drone footage", "bird's eye", "birds eye", "top down"],
    "traffic": ["traffic", "cars", "vehicles", "commute", "rush hour", "road traffic"],
    "coffee": ["coffee", "coffee cup", "cafe", "espresso"],
}
ANGLE_SYNONYMS: dict[str, list[list[str]]] = {}
ANGLE_QUERY_TERMS: dict[str, list[str]] = {}
for _raw_angle, _raw_terms in _RAW_ANGLE_SYNONYMS.items():
    _norm = _phrase_key(_raw_angle)
    _seen: list[list[str]] = []
    for _term in [_raw_angle] + _raw_terms:
        _seq = _sing_phrase(_term)
        if _seq and _seq not in _seen:
            _seen.append(_seq)
    ANGLE_SYNONYMS[_norm] = _seen
    ANGLE_QUERY_TERMS[_norm] = [_raw_angle] + [t for t in _raw_terms if _phrase_key(t) != _norm]

# Conservative lemma groups used only for angle matching (not for hard subject
# tokens or --words constraints). Surface forms of one group canonicalise to
# the same token so e.g. angle "rain" matches "Rainy"/"Raining", and "neon-lit"
# matches "neon lights".
_RAW_ANGLE_LEMMA_GROUPS: dict[str, list[str]] = {
    "rain": ["rain", "rainy", "raining", "rains", "rainfall", "rainstorm", "rainstorms", "drizzle", "drizzly"],
    "snow": ["snow", "snowy", "snowing", "snows", "snowfall", "snowstorm"],
    "fog": ["fog", "foggy", "fogged", "mist", "misty", "haze", "hazy"],
    "wind": ["wind", "windy", "winds", "breezy", "breeze"],
    "cloud": ["cloud", "clouds", "cloudy", "overcast"],
    "storm": ["storm", "storms", "stormy", "storming", "thunderstorm", "lightning"],
    "sun": ["sun", "sunny", "sunshine", "sunlight"],
    "glow": ["glow", "glowing", "glows", "glowed"],
    "light": ["light", "lights", "lit", "lighting", "illuminated", "luminous"],
    "neon": ["neon"],
    "crowd": ["crowd", "crowds", "crowded", "crowding"],
    "hand": ["hand", "hands", "fingers", "fingertips"],
    "blur": ["blur", "blurry", "blurred", "blurring", "bokeh"],
    "smoke": ["smoke", "smoky", "smokey", "smoking", "steam", "steamy"],
    "fire": ["fire", "fires", "fiery", "flame", "flames", "burning", "burn"],
    "city": ["city", "cities", "urban", "downtown", "cityscape", "metropolis"],
    "street": ["street", "streets", "road", "roads", "roadway", "alley", "alleyway"],
    "night": ["night", "nights", "nighttime", "nightfall", "midnight", "evening"],
    "traffic": ["traffic", "cars", "vehicles", "commute"],
    "slow": ["slow", "slower", "slowly"],
    "motion": ["motion", "moving", "movement"],
}
ANGLE_TOKEN_LEMMAS: dict[str, str] = {}
for _canonical, _forms in _RAW_ANGLE_LEMMA_GROUPS.items():
    for _form in [_canonical] + list(_forms):
        _tokens = tokenize(_form)
        if len(_tokens) != 1:
            continue
        ANGLE_TOKEN_LEMMAS.setdefault(_singular(_tokens[0]), _singular(_canonical))


def _angle_seq_in(needle: list[str], haystack_sing: list[str]) -> bool:
    """Contiguous angle phrase match with conservative lemma canonicalisation."""
    if not needle or not haystack_sing:
        return False
    if _seq_in(needle, haystack_sing):
        return True
    canon_needle = [ANGLE_TOKEN_LEMMAS.get(tok, tok) for tok in needle]
    canon_hay = [ANGLE_TOKEN_LEMMAS.get(tok, tok) for tok in haystack_sing]
    return _seq_in(canon_needle, canon_hay)

_EVENT_SYNONYM_ANGLE_GROUPS = {"strike", "protest"}


def _event_angle_variants(primary: list[str]) -> list[list[str]]:
    """Event-term synonyms used for angle matching (strike/attack/explosion, protest/clash...)."""
    if not primary:
        return []
    variants: list[list[str]] = []
    for index, tok in enumerate(primary):
        for group in EVENT_TOKEN_GROUPS.get(tok) or []:
            if group not in _EVENT_SYNONYM_ANGLE_GROUPS:
                continue
            for seq in EVENT_GROUP_SEQUENCES.get(group) or []:
                if not seq:
                    continue
                candidate = list(seq) if len(primary) == 1 else (
                    primary[:index] + list(seq) + primary[index + 1:]
                )
                if candidate and candidate != primary and candidate not in variants:
                    variants.append(candidate)
    return variants

_LONG_ANGLE_KEYS = {
    _phrase_key(k) for k in ("interview", "press conference", "behind the scenes", "mic'd up")
}
_HIGHLIGHTS_ANGLE_KEYS = {
    _phrase_key(k) for k in ("highlights", "title win", "iconic moments", "draft highlights", "recap")
}
_SHOTS_ANGLE_KEYS = {
    _phrase_key(k) for k in ("best moments", "best shots", "best clips", "best of", "shots", "clips", "moments", "top moments")
}
_CLIP_ANGLE_KEYS = {
    _phrase_key(k) for k in (
        "onboard", "overtakes", "pole lap", "helmet", "race start", "podium", "podium celebration",
        "celebration", "century celebration", "skills", "goals", "goal", "wicket", "wickets", "six",
        "sixes", "batting", "bowling", "crowd", "training", "touchdowns", "catches", "big hits",
        "tries", "scrum", "dunks", "three pointers", "crossover", "slow motion",
    )
}
_FEATURE_PHRASES = (
    "documentary", "full match", "full race", "full replay", "full game", "full film",
    "movie", "podcast", "feature length", "extended highlights",
)

_RAW_COMPILATION_PHRASES = [
    "compilation", "mega compilation", "full movie", "1 hour", "one hour", "2 hours", "two hours",
    "3 hours", "three hours", "all goals", "every goal", "all tries", "all wickets", "best of",
    "hours", "tribute", "movie",
]
COMPILATION_PHRASES = [_sing_phrase(p) for p in _RAW_COMPILATION_PHRASES if _sing_phrase(p)]

_SHORTS_RE = re.compile(r"#shorts?\b|\bshorts\b", re.I)
_SHOTS_SUFFIX_RE = re.compile(
    r"^(.*?)(?:'s|\u2019s)?\s+(?:best|top)\s+(?:shots|moments|clips|highlights)$", re.I
)


def _strip_shots_suffix(subject: str) -> tuple[str, bool]:
    cleaned = re.sub(r"\s+", " ", subject or "").strip()
    match = _SHOTS_SUFFIX_RE.match(cleaned)
    if match and match.group(1).strip():
        return match.group(1).strip(), True
    return cleaned, False


def _duration_spec(angle_key: str, shots: bool, combined_lower: str) -> DurationSpec:
    if any(phrase in combined_lower for phrase in _FEATURE_PHRASES):
        return DurationSpec("feature", 600, 7200, 10800, 18000, False, 0.0, False)
    if angle_key in _LONG_ANGLE_KEYS:
        return DurationSpec("long-form", 120, 1500, 2400, 4800, False, 0.0, False)
    if angle_key in _HIGHLIGHTS_ANGLE_KEYS:
        return DurationSpec("highlights", 90, 900, 1500, 2700, False, 0.0, False)
    if shots or angle_key in _SHOTS_ANGLE_KEYS:
        return DurationSpec("shots", 12, 300, 600, 1200, True, 900.0, True)
    if angle_key in _CLIP_ANGLE_KEYS:
        return DurationSpec("clip", 12, 360, 600, 1200, True, 1200.0, True)
    return DurationSpec("default", 45, 900, 1800, 3600, False, 0.0, False)


# --------------------------------------------------------------------------
# Exclusions, years, seasons, gender
# --------------------------------------------------------------------------

_EXCLUSION_CLAUSE_RE = re.compile(
    r"(?:^|(?<=[\s,;(\[]))(?:not|without|excluding|except|avoid)\s+([^,;()\[\]]+)", re.I
)
_EXCLUSION_DASH_RE = re.compile(r"(?:^|\s)-([a-z][a-z0-9'-]{1,24})\b")
_EXCLUSION_BOUNDARY = {
    "and", "or", "but", "with", "only", "without", "excluding", "except", "avoid",
    "from", "in", "on", "at", "for", "to", "of", "the", "a", "an", "vs", "v", "is",
    "are", "that", "which", "who", "please", "just", "during", "over", "under",
    "into", "by",
}
_WOMEN_MARKERS = {"women", "womens", "ladies", "female", "females", "wnba", "wpl", "wsl", "nrlw", "pwhl", "uswnt"}
_MEN_MARKERS = {"men", "mens", "male", "males"}
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10,
}
_SEASON_RANGE_RE = re.compile(r"\b((?:19|20)\d{2})\s*[-/]\s*(\d{2}|(?:19|20)\d{2})\b")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_SEASON_NUM_RE = re.compile(r"\bseason\s*#?\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b")
_EVENT_WORDS = {
    "world", "cup", "final", "finals", "semi", "semifinal", "quarter", "quarterfinal", "match",
    "game", "highlight", "full", "series", "test", "odi", "t20", "tour", "friendly", "league",
    "grand", "prix", "gp", "race", "round", "stage", "fight", "bout", "derby", "clash",
    "showdown", "preview", "recap", "extended", "official", "season", "playoff", "playoffs",
    "edition", "live", "stream", "replay", "free", "semi", "semis",
}


def _blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    ordered = sorted(spans)
    merged: list[list[int]] = []
    for start, end in ordered:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        parts.append(" ")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _extract_exclusions(text: str) -> tuple[str, list[list[str]]]:
    spans: list[tuple[int, int]] = []
    found: list[list[str]] = []
    for match in _EXCLUSION_CLAUSE_RE.finditer(text):
        tail = match.group(1)
        tokens: list[str] = []
        end_in_tail = 0
        for token_match in re.finditer(r"[a-z0-9]+(?:'[a-z]+)?", tail):
            word = token_match.group(0)
            norm = word[:-2] if word.endswith("'s") else word
            if norm in _EXCLUSION_BOUNDARY:
                break
            if _YEAR_RE.fullmatch(norm):
                if not tokens:
                    tokens.append(norm)
                    end_in_tail = token_match.end()
                break
            tokens.append(norm)
            end_in_tail = token_match.end()
            if len(tokens) >= 3:
                break
        if not tokens:
            continue
        spans.append((match.start(), match.start(1) + end_in_tail))
        seq = _sing_phrase(" ".join(tokens))
        if seq and seq not in found:
            found.append(seq)
    for match in _EXCLUSION_DASH_RE.finditer(text):
        seq = _sing_phrase(match.group(1))
        if not seq:
            continue
        spans.append((match.start(), match.end()))
        if seq not in found:
            found.append(seq)
    if not found or not spans:
        return text, []
    blanked = _blank_spans(text, spans)
    # "Not Another Teen Movie" or a bare "not soccer" is not an exclusion: keep
    # the text whole when blanking the clause would leave nothing to search for.
    if not blanked.strip(" ,;.-"):
        return text, []
    return blanked, found


def _extract_seasons_and_years(text: str) -> dict:
    spans: list[tuple[int, int]] = []
    seasons: list[tuple[int, int]] = []
    for match in _SEASON_RANGE_RE.finditer(text):
        start = int(match.group(1))
        end_raw = match.group(2)
        end = int(end_raw) if len(end_raw) == 4 else (start // 100) * 100 + int(end_raw)
        if len(end_raw) == 2 and end < start:
            end += 100
        pair = (start, end)
        if pair not in seasons:
            seasons.append(pair)
        spans.append((match.start(), match.end()))
    season_numbers: list[int] = []
    for match in _SEASON_NUM_RE.finditer(text):
        raw = match.group(1)
        number = int(raw) if raw.isdigit() else _NUMBER_WORDS.get(raw)
        if number is not None and number not in season_numbers:
            season_numbers.append(number)
        spans.append((match.start(), match.end()))
    without_seasons = _blank_spans(text, spans)
    years: list[int] = []
    for match in _YEAR_RE.finditer(without_seasons):
        year = int(match.group(0))
        if year not in years:
            years.append(year)
    token_text = _blank_spans(without_seasons, [(m.start(), m.end()) for m in _YEAR_RE.finditer(without_seasons)])
    return {
        "seasons": seasons,
        "years": sorted(years),
        "season_numbers": sorted(season_numbers),
        "token_text": token_text,
    }


def _extract_subject_tokens(token_text: str) -> tuple[list[str], bool, bool]:
    tokens: list[str] = []
    women_required = False
    men_mention = False
    generic_women = {"women", "womens", "ladies", "female", "females"}
    for raw in tokenize(token_text):
        tok = _singular(raw)
        if raw in generic_women or tok in generic_women:
            women_required = True
            continue
        if raw in _WOMEN_MARKERS or tok in _WOMEN_MARKERS:
            # Specific markers like WNBA, WPL, NRLW, PWHL or USWNT are entities too
            women_required = True
            if raw not in tokens:
                tokens.append(raw)
            continue
        if raw in _MEN_MARKERS or tok in _MEN_MARKERS:
            men_mention = True
            continue
        if raw in SUBJECT_NOISE or tok in SUBJECT_NOISE:
            continue
        if raw not in tokens:
            tokens.append(raw)
    return tokens, women_required, men_mention


def _significant_tokens(text: str, *, drop_event: bool = False) -> list[str]:
    out: list[str] = []
    for raw in tokenize(text):
        tok = _singular(raw)
        if raw in SUBJECT_NOISE or tok in SUBJECT_NOISE:
            continue
        if raw in _WOMEN_MARKERS or raw in _MEN_MARKERS or tok in _WOMEN_MARKERS or tok in _MEN_MARKERS:
            continue
        if _YEAR_RE.fullmatch(raw):
            continue
        if drop_event and (raw in _EVENT_WORDS or tok in _EVENT_WORDS):
            continue
        if raw not in out:
            out.append(raw)
        if len(out) >= 4:
            break
    return out


def _extract_matchup_sides(text: str) -> list[list[str]]:
    match = re.search(r"\b(?:vs\.?|v\.?|versus)\b", text)
    if not match:
        return []
    left = _significant_tokens(text[: match.start()], drop_event=True)
    right = _significant_tokens(text[match.end():], drop_event=True)
    if left and right:
        return [left, right]
    return []


def _alias_phrases_for(subject_tokens: list[str]) -> list[list[str]]:
    key = tuple(_sing_seq(subject_tokens))
    return list(SUBJECT_ALIASES.get(key, []))


def _alias_units(subject_s: list[str]) -> list[tuple[int, int, list[list[str]]]]:
    units: list[tuple[int, int, list[list[str]]]] = []
    used = [False] * len(subject_s)
    for key in _ALIAS_KEYS:
        size = len(key)
        if not size or size > len(subject_s):
            continue
        for start in range(0, len(subject_s) - size + 1):
            if any(used[start:start + size]):
                continue
            if subject_s[start:start + size] == list(key):
                units.append((start, start + size, SUBJECT_ALIASES[key]))
                for index in range(start, start + size):
                    used[index] = True
                break
    return units


def _subject_sport_codes(
    subject_tokens: list[str],
    exclusions: list[list[str]],
    pack_codes: list[str],
    angle_codes: list[str],
) -> list[str]:
    raw_sing = _sing_seq(subject_tokens)
    marker_codes = set()
    for phrase, code in SPORT_MARKERS:
        if _seq_in(phrase, raw_sing):
            marker_codes.add(code)
    explicit = {code for code in marker_codes if code != "rugby"}
    if explicit:
        return sorted(explicit)
    token_set = set(raw_sing)
    ambiguous: list[set[str]] = []
    if "rugby" in token_set or "rugby" in marker_codes:
        ambiguous.append({"rugby_union", "rugby_league"})
    if "hockey" in token_set:
        ambiguous.append({"ice_hockey", "field_hockey"})
    if "football" in token_set:
        excluded_words = {word for seq in exclusions for word in seq}
        if "soccer" in excluded_words:
            ambiguous.append({"association_football"})
        else:
            ambiguous.append({"association_football", "american_football"})
    if not ambiguous:
        return []
    hints = set(pack_codes) | set(angle_codes)
    result: set[str] = set()
    for possible in ambiguous:
        narrowed = hints & possible
        result |= narrowed if narrowed else possible
    return sorted(result)


# --------------------------------------------------------------------------
# Intent parsing
# --------------------------------------------------------------------------

def _is_product_tech_request(tokens: list[str], raw_text: str) -> bool:
    singular = {_singular(tok) for tok in tokens}
    if singular & {_singular(tok) for tok in _PRODUCT_TECH_TOKENS}:
        return True
    normalized = normalize_text(raw_text)
    return bool(
        re.search(
            r"\b(?:artificial intelligence|machine learning|virtual reality|augmented reality|"
            r"electric vehicle|humanoid|smart phone|wearable tech)\b",
            normalized,
        )
    )


def _classify_subject_request(
    subject_raw: str,
    subject_tokens: list[str],
    words_tokens: list[str],
    *,
    has_pack: bool,
    years: list[int],
) -> tuple[str, list[str], list[str], list[str]]:
    """Split a subject into core terms vs soft event/date/format terms.

    Returns ``(kind, soft_tokens, date_tokens, core_tokens)`` where ``kind`` is
    ``"entity"``, ``"event"`` or ``"generic"``. Explicit user ``--words`` tokens
    are never treated as soft.
    """
    if not subject_tokens:
        return "entity", [], [], []
    words_set = set(words_tokens)
    subject_only = [tok for tok in subject_tokens if tok not in words_set]
    subject_norm = normalize_text(subject_raw)
    event_soft_all = {tok for tok in subject_only if _singular(tok) in EVENT_TOKEN_GROUPS}
    event_word_hit = any(_singular(tok) not in _WEAK_EVENT_TOKENS for tok in event_soft_all)

    has_year = bool(years)
    has_day_number = any(tok.isdigit() and len(tok) <= 2 for tok in subject_only)
    month_tokens: list[str] = []
    for tok in subject_only:
        key = _singular(tok)
        if key not in _MONTH_KEYS and tok not in _MONTH_KEYS:
            continue
        month_key = key if key in _MONTH_KEYS else tok
        if month_key == "may" and not (has_year or event_word_hit or has_day_number):
            continue
        if has_year or event_word_hit or has_day_number:
            month_tokens.append(tok)
    date_set = set(month_tokens)

    generic_matches = list(_GENERIC_SUBJECT_RE.finditer(subject_norm))
    generic_hit = bool(generic_matches)
    generic_format: set[str] = set()
    for match in generic_matches:
        for tok in tokenize(match.group(0)):
            if tok in _GENERIC_FORMAT_TOKENS:
                generic_format.add(tok)
    generic_soft = {tok for tok in subject_only if tok in generic_format}

    event_hit = event_word_hit or bool(date_set and has_year)
    if not event_hit and not generic_hit:
        return "entity", [], [], list(subject_tokens)
    event_soft = set(event_soft_all) if event_hit else set()

    # A pack hint means a sport/format request, not a news event; only strip
    # generic presentation markers there.
    if has_pack:
        event_hit = False
        event_soft = set()

    soft_pool = set()
    if event_hit:
        soft_pool |= event_soft
    if generic_hit:
        soft_pool |= generic_soft
    if not event_hit and not generic_hit:
        return "entity", [], [], list(subject_tokens)

    soft_set = soft_pool - date_set
    remaining = [
        tok for tok in subject_tokens
        if tok in words_set or (tok not in soft_set and tok not in date_set)
    ]
    if not remaining:
        # Do not strip every term from a short request such as "protests".
        if event_hit:
            return "event", [], [], list(subject_tokens)
        # Pure presentation request such as "b-roll" or "stock footage": the
        # format markers are soft, leaving angles to carry the selection.
        return "generic", list(subject_tokens), [], []

    kind = "event" if event_hit else "generic"
    soft_tokens = [tok for tok in subject_tokens if tok in soft_set and tok not in remaining]
    date_tokens = [tok for tok in subject_tokens if tok in date_set and tok not in remaining]
    return kind, soft_tokens, date_tokens, remaining


_ARCHIVE_PHRASES = (
    "library of congress",
    "british pathé",
    "british pathe",
    "national archives",
    "internet archive",
    "archive.org",
    "archive footage",
    "archival footage",
    "silent film",
    "silent films",
    "old footage",
    "vintage footage",
    "historical footage",
    "historic footage",
    "apollo 11",
    "apollo xi",
    "moon landing",
)
_ARCHIVE_TOKENS = {
    "archive", "archives", "archival", "archived", "newsreel", "newsreels",
    "historical", "historic", "prelinger", "nasa", "nara", "wikimedia",
}
_ARCHIVE_SOURCE_PATTERNS = (
    re.compile(r"\blibrary of congress\b"),
    re.compile(r"\bnasa\b"),
    re.compile(r"\bbritish path[eé]\b"),
    re.compile(r"\bnational archives\b"),
    re.compile(r"\bnara\b"),
    re.compile(r"\bap archive\b"),
    re.compile(r"\bprelinger\b"),
    re.compile(r"\binternet archive\b"),
    re.compile(r"\bwikimedia\b"),
    re.compile(r"\bmiles brothers\b"),
)
_ARCHIVE_YEAR_RE = re.compile(r"\b(1[5-9]\d{2})\b")
_ARCHIVE_DECADE_RE = re.compile(r"\b(1[5-9]\d{2})s\b")


def is_archive_request(
    subject: str,
    angle: Optional[str] = None,
    user_words: Optional[str] = None,
    *,
    archive: bool = False,
) -> bool:
    """True for historical/archive-style requests (intent-sensitive defaults).

    Signals: an explicit archive flag, years/decades at or before 1995,
    archive/newsreel/historical wording, or named archive institutions
    (Library of Congress, NASA, British Pathé, NARA, Prelinger, ...).
    """
    if archive:
        return True
    text = " ".join(
        part for part in (str(subject or ""), str(angle or ""), str(user_words or "")) if part
    )
    normalized = normalize_text(text)
    if not normalized:
        return False
    for match in _ARCHIVE_YEAR_RE.finditer(normalized):
        if int(match.group(1)) <= ARCHIVE_MAX_YEAR:
            return True
    for match in _ARCHIVE_DECADE_RE.finditer(normalized):
        if int(match.group(1)) <= ARCHIVE_MAX_YEAR:
            return True
    for phrase in _ARCHIVE_PHRASES:
        if re.search(r"\b" + re.escape(phrase) + r"\b", normalized):
            return True
    tokens = set(re.findall(r"[a-z0-9]+", normalized))
    return bool(tokens & _ARCHIVE_TOKENS)


def archive_source_match(candidate: Any) -> bool:
    """True when a candidate's channel/title/uploader names an archive institution."""
    if not isinstance(candidate, dict):
        return False
    parts = [
        candidate.get("channel"),
        candidate.get("uploader"),
        candidate.get("title"),
        candidate.get("creator"),
    ]
    text = normalize_text(" ".join(str(part) for part in parts if part))
    if not text:
        return False
    return any(pattern.search(text) for pattern in _ARCHIVE_SOURCE_PATTERNS)


def resolve_min_height(value: Any, *, archive: bool = False) -> int:
    """Resolve ``--min-height``: ``auto`` -> 480 for archive/historical, else 1080.

    An explicit integer (including 0) always overrides the auto default.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == AUTO_MIN_HEIGHT):
        return ARCHIVE_MIN_HEIGHT if archive else DEFAULT_MIN_HEIGHT
    if isinstance(value, bool):
        raise ValueError("--min-height must be 'auto' or a non-negative integer")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("--min-height must be 'auto' or a non-negative integer") from None
    if number < 0:
        raise ValueError("--min-height must be 'auto' or a non-negative integer")
    return number


def parse_intent(
    subject: str,
    angle: Optional[str] = None,
    user_words: Optional[str] = None,
    *,
    pack: Optional[str] = None,
    shots: bool = False,
    archive: bool = False,
) -> Intent:
    """Parse subject + angle + optional user words into a structured intent."""
    raw_subject = re.sub(r"\s+", " ", str(subject or "")).strip()
    trimmed_subject, auto_shots = _strip_shots_suffix(raw_subject)
    words = re.sub(r"\s+", " ", str(user_words or "")).strip()
    combined_original = " ".join(part for part in (trimmed_subject, words) if part).strip()
    combined = normalize_text(combined_original)

    # 1. Exclusions ("not soccer", "no women", "-spoilers")
    no_exclusions, exclusion_seqs = _extract_exclusions(combined)
    exclude_women = False
    require_women_from_exclusion = False
    generic_exclusions: list[list[str]] = []
    for seq in exclusion_seqs:
        if any(tok in _WOMEN_MARKERS for tok in seq):
            exclude_women = True
            continue
        if any(tok in _MEN_MARKERS for tok in seq):
            require_women_from_exclusion = True
            continue
        generic_exclusions.append(seq)
    no_exclusions = re.sub(r"\s+", " ", no_exclusions).strip()
    subject_display = no_exclusions.strip(" ,;.-") or trimmed_subject

    # 2. Seasons, years, season numbers
    temporal = _extract_seasons_and_years(no_exclusions)
    token_text = temporal["token_text"]

    # 3. Subject tokens, gender, model numbers
    subject_tokens_all, women_required, men_mention = _extract_subject_tokens(token_text)
    women_required = women_required or require_women_from_exclusion
    if women_required:
        exclude_women = False
    elif men_mention:
        exclude_women = True

    # 3b. Classify the subject (entity vs event vs generic) and split soft
    # terms. Explicit --words tokens stay hard constraints.
    def _fragment_tokens(fragment: str) -> list[str]:
        if not fragment:
            return []
        sentinel = "zxqsentinel"
        context = sentinel + " " + normalize_text(fragment)
        cleaned, _ = _extract_exclusions(context)
        temporal_fragment = _extract_seasons_and_years(cleaned)
        tokens, _, _ = _extract_subject_tokens(temporal_fragment["token_text"])
        return [tok for tok in tokens if tok != sentinel]

    words_tokens = _fragment_tokens(words)
    subject_only_tokens = _fragment_tokens(trimmed_subject)
    kind, soft_tokens, date_tokens, core_tokens = _classify_subject_request(
        trimmed_subject,
        subject_only_tokens,
        words_tokens,
        has_pack=pack in PACK_SPORTS,
        years=list(temporal["years"]),
    )
    # The b-roll pack marks a generic footage request even when the subject has
    # no literal "b-roll" marker; event/news classification is kept when the
    # subject itself is clearly an event.
    if pack == "broll" and kind == "entity":
        kind = "generic"
    # Rebuild hard tokens from the combined extraction so explicit --words
    # tokens remain required even when they look like event/date words.
    soft_set = set(soft_tokens) | set(date_tokens)
    subject_tokens = [
        tok for tok in subject_tokens_all
        if tok not in soft_set or tok in set(words_tokens)
    ]
    for tok in core_tokens + words_tokens:
        if tok not in subject_tokens:
            subject_tokens.append(tok)
    soft_tokens = [tok for tok in soft_tokens if tok not in subject_tokens]
    date_tokens = [tok for tok in date_tokens if tok not in subject_tokens]
    numbers = [tok for tok in subject_tokens if tok.isdigit() and len(tok) <= 3]

    all_tokens = tokenize(combined_original)
    is_product_tech = _is_product_tech_request(all_tokens, combined_original)
    domain: Optional[str] = (
        "product_tech" if is_product_tech else ("news" if kind == "event" else None)
    )
    if kind in ("event", "generic") and (soft_tokens or date_tokens):
        core_subject = " ".join(subject_tokens)
    else:
        core_subject = subject_display

    # 4. Matchup sides
    matchup_sides = _extract_matchup_sides(token_text)

    # 5. Angle terms and duration
    angle_clean = re.sub(r"\s+", " ", str(angle or "")).strip() or None
    angle_key = _phrase_key(angle_clean or "")
    angle_configured = bool(angle_clean)
    if angle_configured:
        variants = ANGLE_SYNONYMS.get(angle_key)
        primary = _sing_phrase(angle_clean)
        if variants is None:
            variants = [primary] if primary else []
            variants = list(variants) + _event_angle_variants(primary)
        else:
            variants = list(variants) + _event_angle_variants(primary)
        angle_variants = []
        for v in variants:
            v_seq = list(v)
            if v_seq and v_seq not in angle_variants:
                angle_variants.append(v_seq)
        angle_query_terms = list(ANGLE_QUERY_TERMS.get(angle_key, [angle_clean]))
        for seq in angle_variants:
            phrase = " ".join(seq)
            if phrase and phrase not in angle_query_terms:
                angle_query_terms.append(phrase)
    else:
        angle_variants = []
        angle_query_terms = []
    shots_flag = bool(shots or auto_shots or pack == "broll")
    angle_token_set = set(tokenize(angle_clean or ""))
    combined_token_set = set(tokenize(combined_original))
    allow_shorts = bool(
        angle_token_set & {"short", "shorts", "vertical"} or "shorts" in combined_token_set
    )
    duration = _duration_spec(angle_key, shots_flag, combined)

    # 6. Sport codes
    pack_codes = list(PACK_SPORTS.get(pack or "", []))
    angle_codes = list(ANGLE_SPORTS.get(angle_key, []))
    subject_codes = _subject_sport_codes(subject_tokens, exclusion_seqs, pack_codes, angle_codes)
    allowed_codes = subject_codes or sorted(set(pack_codes) | set(angle_codes))

    # 7. Subject alias phrases (whole subject)
    alias_phrases = _alias_phrases_for(subject_tokens)
    archive_intent = is_archive_request(
        subject_display, angle_clean, words, archive=archive
    )

    return Intent(
        raw_subject=raw_subject,
        subject=subject_display,
        combined=combined_original,
        subject_tokens=subject_tokens,
        alias_phrases=alias_phrases,
        years=list(temporal["years"]),
        seasons=list(temporal["seasons"]),
        season_numbers=list(temporal["season_numbers"]),
        numbers=numbers,
        exclusions=generic_exclusions,
        women_required=women_required,
        exclude_women=exclude_women,
        angle=angle_clean,
        angle_key=angle_key,
        angle_configured=angle_configured,
        angle_variants=angle_variants,
        angle_query_terms=angle_query_terms,
        sport_codes=allowed_codes,
        shots=shots_flag,
        duration=duration,
        matchup_sides=matchup_sides,
        allow_shorts=allow_shorts,
        kind=kind,
        domain=domain,
        core_subject=core_subject,
        soft_tokens=soft_tokens,
        date_tokens=date_tokens,
        archive=archive_intent,
    )


def intent_summary(intent: Intent) -> dict:
    """Compact JSON-friendly view of what verification is looking for."""
    return {
        "subject": intent.subject,
        "subject_tokens": list(intent.subject_tokens),
        "kind": intent.kind,
        "domain": intent.domain,
        "core_subject": intent.core_subject or intent.subject,
        "soft_tokens": list(intent.soft_tokens),
        "date_tokens": list(intent.date_tokens),
        "aliases": [" ".join(seq) for seq in intent.alias_phrases],
        "years": list(intent.years),
        "seasons": [f"{start}-{str(end)[-2:]}" for start, end in intent.seasons],
        "season_numbers": list(intent.season_numbers),
        "numbers": list(intent.numbers),
        "exclusions": [" ".join(seq) for seq in intent.exclusions],
        "women_required": intent.women_required,
        "exclude_women": intent.exclude_women,
        "sport_codes": list(intent.sport_codes),
        "matchup_sides": [list(side) for side in intent.matchup_sides],
        "shots": intent.shots,
        "archive": bool(intent.archive),
        "duration": {
            "label": intent.duration.label,
            "ideal": [intent.duration.ideal_min, intent.duration.ideal_max],
            "accept_max": intent.duration.accept_max,
        },
    }


# --------------------------------------------------------------------------
# Official / fan channel detection
# --------------------------------------------------------------------------

_RAW_OFFICIAL_ALIASES: dict[str, list[str]] = {
    "formula 1": ["Formula 1", "FORMULA 1", "F1"],
    "f1": ["Formula 1", "FORMULA 1"],
    "mercedes": ["Mercedes-AMG Petronas Formula One Team", "Mercedes-AMG"],
    "ferrari": ["Scuderia Ferrari", "Ferrari"],
    "red bull": ["Red Bull Racing", "Oracle Red Bull Racing"],
    "mclaren": ["McLaren", "McLaren Racing"],
    "aston martin": ["Aston Martin Aramco Formula One Team"],
    "alpine": ["Alpine F1 Team"],
    "williams": ["Williams Racing"],
    "haas": ["Haas F1 Team"],
    "sauber": ["Stake F1 Team Kick Sauber", "Kick Sauber"],
    "icc": ["ICC"],
    "bcci": ["BCCI"],
    "cricket australia": ["Cricket Australia"],
    "ecb": ["England Cricket", "England and Wales Cricket Board"],
    "fifa": ["FIFA"],
    "uefa": ["UEFA"],
    "premier league": ["Premier League"],
    "la liga": ["LaLiga", "La Liga"],
    "bundesliga": ["Bundesliga"],
    "serie a": ["Serie A"],
    "ligue 1": ["Ligue 1"],
    "mls": ["Major League Soccer", "MLS"],
    "nba": ["NBA"],
    "wnba": ["WNBA"],
    "nfl": ["NFL"],
    "mlb": ["MLB"],
    "nhl": ["NHL"],
    "ufc": ["UFC"],
    "wwe": ["WWE"],
    "fia": ["FIA"],
    "nasa": ["NASA"],
    "spacex": ["SpaceX"],
    "apple": ["Apple"],
    "google": ["Google"],
    "samsung": ["Samsung"],
    "figure": ["Figure", "Figure AI"],
    "figure ai": ["Figure", "Figure AI"],
    "tesla": ["Tesla"],
    "ubtech": ["UBTECH Robotics", "UBTECH"],
    "boston dynamics": ["Boston Dynamics"],
    "unitree": ["Unitree Robotics", "Unitree"],
    "xiaomi": ["Xiaomi"],
    "openai": ["OpenAI"],
    "anthropic": ["Anthropic"],
    "nvidia": ["NVIDIA"],
    "microsoft": ["Microsoft"],
    "meta": ["Meta"],
    "amazon": ["Amazon"],
    "sony": ["Sony"],
    "playstation": ["PlayStation"],
    "dji": ["DJI"],
    "waymo": ["Waymo"],
    "marvel": ["Marvel Entertainment", "Marvel"],
    "netflix": ["Netflix"],
    "disney": ["Disney", "Walt Disney Studios"],
    "pixar": ["Pixar"],
    "fc barcelona": ["FC Barcelona"],
    "barcelona": ["FC Barcelona"],
    "real madrid": ["Real Madrid CF", "Real Madrid"],
    "manchester united": ["Manchester United"],
    "manchester city": ["Manchester City"],
    "liverpool": ["Liverpool FC"],
    "arsenal": ["Arsenal"],
    "chelsea": ["Chelsea Football Club"],
    "tottenham": ["Tottenham Hotspur"],
    "bayern munich": ["FC Bayern München", "FC Bayern Munich"],
    "bayern": ["FC Bayern München", "FC Bayern Munich"],
    "juventus": ["Juventus"],
    "psg": ["Paris Saint-Germain"],
    "paris saint germain": ["Paris Saint-Germain"],
    "six nations": ["Six Nations Rugby"],
    "world rugby": ["World Rugby"],
    "nrl": ["NRL"],
    "fiba": ["FIBA"],
    "euroleague": ["EuroLeague"],
    "olympics": ["Olympics", "Olympic Games"],
    "usmnt": ["U.S. Soccer", "USMNT"],
    "uswnt": ["U.S. Soccer", "USWNT"],
    "man utd": ["Manchester United"],
    "manchester utd": ["Manchester United"],
    "man city": ["Manchester City"],
}
OFFICIAL_ALIAS_KEYS: list[tuple[tuple[str, ...], dict[str, str]]] = sorted(
    (
        (
            _norm_alias_key(raw),
            {_nfkc_name(name): name for name in names},
        )
        for raw, names in _RAW_OFFICIAL_ALIASES.items()
        if _norm_alias_key(raw)
    ),
    key=lambda item: -len(item[0]),
)

_RAW_SPORT_OFFICIAL: dict[str, list[str]] = {
    "motorsport": [
        "Formula 1", "FIA", "Mercedes-AMG Petronas Formula One Team", "Scuderia Ferrari", "McLaren",
        "Red Bull Racing", "Oracle Red Bull Racing", "Aston Martin Aramco Formula One Team",
        "Alpine F1 Team", "Williams Racing", "Haas F1 Team", "MotoGP", "NASCAR", "IndyCar", "Formula E",
    ],
    "cricket": [
        "ICC", "BCCI", "Cricket Australia", "England Cricket", "New Zealand Cricket",
        "Cricket South Africa", "Pakistan Cricket Board", "West Indies Cricket", "IPL",
        "Indian Premier League", "Women's Premier League", "Olympics",
    ],
    "association_football": [
        "FIFA", "UEFA", "Premier League", "LaLiga", "Bundesliga", "Serie A", "Ligue 1",
        "Major League Soccer", "MLS", "FC Barcelona", "Real Madrid CF", "Manchester United",
        "Manchester City", "Liverpool FC", "Arsenal", "Chelsea Football Club", "FC Bayern München",
        "Juventus", "Paris Saint-Germain", "England Football", "U.S. Soccer", "Olympics",
    ],
    "american_football": ["NFL", "College Football Playoff", "NCAA Football", "CFB"],
    "rugby_union": [
        "World Rugby", "Six Nations Rugby", "All Blacks", "Springboks", "Premiership Rugby",
        "United Rugby Championship",
    ],
    "rugby_league": ["NRL", "Rugby League", "Super League"],
    "basketball": ["NBA", "WNBA", "FIBA", "EuroLeague", "NCAA Basketball", "Olympics"],
}
SPORT_OFFICIAL_NAMES: dict[str, dict[str, str]] = {
    code: {_nfkc_name(name): name for name in names} for code, names in _RAW_SPORT_OFFICIAL.items()
}

_FAN_CHANNEL_TOKENS = {
    "fan", "fans", "fanmade", "fancam", "fanpage", "fanclub", "fanedits", "edit", "edits",
    "editz", "tribute", "tributes", "reupload", "reuploads",
}
_RAW_FAN_TITLE_PHRASES = [
    "fan edit", "fan edits", "fan made", "fanmade", "fan cam", "fancam", "no copyright",
    "copyright free", "free to use", "tribute", "reupload", "re upload", "whatsapp status",
    "status video",
]
FAN_TITLE_PHRASES = [_sing_phrase(p) for p in _RAW_FAN_TITLE_PHRASES if _sing_phrase(p)]

# Verified/known news agencies and outlets (reward for news/event requests).
_NEWS_AGENCY_NAMES: list[str] = [
    "Reuters", "Associated Press", "AP News", "AP", "Agence France-Presse", "AFP",
    "BBC News", "BBC", "CNN", "Al Jazeera", "France 24", "DW News", "Deutsche Welle",
    "Euronews", "Sky News", "NBC News", "CBS News", "ABC News", "Guardian News",
    "The New York Times", "Washington Post", "Bloomberg Television", "Bloomberg",
    "CNBC", "PBS NewsHour", "NPR", "VOA", "Voice of America", "RFI", "TV5Monde",
    "i24NEWS", "Times of Israel", "Haaretz", "Jerusalem Post", "Al Arabiya",
    "WION", "NDTV", "India Today", "Hindustan Times", "The Hindu", "Firstpost",
    "ABC News Australia", "CBC News", "Global News", "CTV News", "SBS News",
    "RTE News", "ITV News", "Channel 4 News", "LBC", "NewsNation", "UPI",
    "EFE", "DPA", "Kyodo News", "TASS", "Xinhua", "CGTN", "Anadolu Agency",
    "South China Morning Post", "Financial Times", "The Economist", "Politico",
    "Axios", "The Guardian", "USA Today", "Newsweek", "Forbes", "Time",
    "Middle East Eye", "The New Arab", "Middle East Monitor", "Al-Monitor",
    "CNA", "Channel NewsAsia", "The Straits Times", "Nikkei Asia",
    "Rest of World", "MIT Technology Review", "IEEE Spectrum",
    # Expanded agency/outlet names (wire services, public broadcasters, archives-as-outlets).
    "AP Archive", "AP News", "Reuters Archive", "AFP News", "Getty Images", "Getty Archive",
    "PA Media", "Press Association", "PA", "Getty", "BBC News", "BBC World News", "BBC Archive",
    "DW News", "DW Documentary", "DW", "France 24 English", "France 24",
    "Guardian News", "The Guardian", "Guardian", "Sky News", "Sky News Australia", "Sky",
    "Al Jazeera English", "WION",
]
_NEWS_AGENCY_SEQS: list[tuple[list[str], str]] = []
for _name in _NEWS_AGENCY_NAMES:
    _seq = _sing_phrase(_name)
    if _seq:
        _NEWS_AGENCY_SEQS.append((_seq, _name))
_NEWS_AGENCY_SEQS.sort(key=lambda item: -len(item[0]))

# Known archives, public institutions and official footage holders.
_ARCHIVE_INSTITUTION_NAMES: list[str] = [
    "Library of Congress", "Library of Congress Archives", "LOC",
    "NASA Johnson", "NASA Johnson Space Center", "NASA Goddard", "NASA Marshall",
    "NASA Kennedy", "NASA Ames", "NASA Langley", "NASA Glenn", "NASA JPL",
    "Jet Propulsion Laboratory", "NASA",
    "NARA", "US National Archives", "U.S. National Archives", "National Archives",
    "British Pathé", "British Pathe", "Pathé",
    "AP Archive", "Associated Press Archive", "Reuters Archive", "Getty Images", "Getty Archive",
    "BBC Archive", "Smithsonian", "Smithsonian Channel", "Internet Archive",
    "Prelinger Archives", "Prelinger", "BFI", "British Film Institute",
    "National Film Board", "National Film Board of Canada", "DVIDS",
    "Defense Visual Information Distribution Service", "White House", "The White House",
    "Huntley Film Archives", "CriticalPast", "United Nations", "NATO", "European Commission",
]
_ARCHIVE_INSTITUTION_SEQS: list[tuple[list[str], str]] = []
for _name in _ARCHIVE_INSTITUTION_NAMES:
    _seq = _sing_phrase(_name)
    if _seq:
        _ARCHIVE_INSTITUTION_SEQS.append((_seq, _name))
_ARCHIVE_INSTITUTION_SEQS.sort(key=lambda item: -len(item[0]))


def _match_news_agency(channel: str) -> Optional[str]:
    tokens = text_tokens(channel)
    if not tokens:
        return None
    channel_sing = _sing_seq(tokens)
    for seq, name in _NEWS_AGENCY_SEQS:
        if _seq_in(seq, channel_sing):
            return name
    return None


def _match_archive_institution(channel: str) -> Optional[str]:
    tokens = text_tokens(channel)
    if not tokens:
        return None
    channel_sing = _sing_seq(tokens)
    for seq, name in _ARCHIVE_INSTITUTION_SEQS:
        if _seq_in(seq, channel_sing):
            return name
    return None


# Official company/brand channels (for product/tech topics where the subject is
# a topic rather than the brand name itself, e.g. "humanoid robots").
_RAW_BRAND_CHANNELS: list[tuple[str, list[str]]] = [
    ("Figure", ["figure", "figure ai"]),
    ("Tesla", ["tesla", "tesla motors", "tesla optimus"]),
    ("UBTECH", ["ubtech", "ubtech robotics"]),
    ("Boston Dynamics", ["boston dynamics"]),
    ("Unitree", ["unitree", "unitree robotics"]),
    ("Agility Robotics", ["agility robotics"]),
    ("Apptronik", ["apptronik"]),
    ("Sanctuary AI", ["sanctuary ai"]),
    ("1X", ["1x", "1x technologies"]),
    ("Fourier", ["fourier", "fourier intelligence"]),
    ("Xiaomi", ["xiaomi", "xiaomi global", "xiaomi technology"]),
    ("Google DeepMind", ["google deepmind", "deepmind"]),
    ("OpenAI", ["openai"]),
    ("Anthropic", ["anthropic"]),
    ("NVIDIA", ["nvidia"]),
    ("Samsung", ["samsung", "samsung electronics"]),
    ("Apple", ["apple"]),
    ("Google", ["google", "google pixel"]),
    ("Microsoft", ["microsoft"]),
    ("Meta", ["meta", "meta ai"]),
    ("Amazon", ["amazon", "amazon robotics"]),
    ("Sony", ["sony", "playstation"]),
    ("DJI", ["dji"]),
    ("Waymo", ["waymo"]),
    ("Engineered Arts", ["engineered arts"]),
    ("PAL Robotics", ["pal robotics"]),
    ("ANYbotics", ["anybotics"]),
    ("Toyota Research Institute", ["toyota research institute"]),
    ("Honda", ["honda"]),
    ("Hyundai", ["hyundai"]),
]
BRAND_CHANNEL_MAP: dict[str, str] = {}
for _display, _aliases in _RAW_BRAND_CHANNELS:
    for _alias in _aliases:
        _alias_key = _phrase_key(_alias)
        if _alias_key:
            BRAND_CHANNEL_MAP.setdefault(_alias_key, _display)


def _channel_core(channel: str) -> list[str]:
    tokens = text_tokens(channel)
    core = _sing_seq(tokens)
    while core and core[-1] == "official":
        core.pop()
    return core


def _brand_channel_name(channel: str) -> Optional[str]:
    tokens = text_tokens(channel)
    if not tokens or any(tok in _FAN_CHANNEL_TOKENS for tok in tokens):
        return None
    core = _channel_core(channel)
    if not core:
        return None
    return BRAND_CHANNEL_MAP.get(" ".join(core))


_NEWS_CHANNEL_WORD_TOKENS = {
    "news", "blog", "blogs", "daily", "times", "post", "insider", "verge",
    "techcrunch", "engadget", "wired", "gizmodo", "cnet", "reviews", "review",
    "gadgets", "gadget", "tech", "technology", "media", "report", "reports",
    "exclusive", "magazine", "press", "journal", "online", "network", "wire",
    "published", "desk", "today", "week", "weekly", "digest", "newsletter",
    "update", "updates", "leaks", "rumors", "rumour", "android", "appleinsider",
    "macrumors", "9to5google", "9to5mac", "phonearena", "gsmarena", "pcmag",
    "techradar", "mashable", "zdnet", "protocol", "spectrum",
}


def _channel_looks_like_news(channel: str) -> bool:
    if _match_news_agency(channel):
        return True
    tokens = {_singular(tok) for tok in text_tokens(channel)}
    if not tokens:
        return False
    return bool(tokens & _NEWS_CHANNEL_WORD_TOKENS)


def _official_channel_name(channel: str, intent: Intent, subject_sing: list[str]) -> Optional[str]:
    ch_tokens = text_tokens(channel)
    if not ch_tokens:
        return None
    ch_s = _sing_seq(ch_tokens)
    core = list(ch_s)
    while core and core[-1] == "official":
        core.pop()
    if not core or any(tok in _FAN_CHANNEL_TOKENS for tok in core):
        return None
    core_norm = " ".join(core)
    official: dict[str, str] = {}
    if subject_sing:
        subject_norm = " ".join(subject_sing)
        official.setdefault(subject_norm, intent.subject)
    for key_sing, names in OFFICIAL_ALIAS_KEYS:
        if _seq_in(list(key_sing), subject_sing):
            for name, display in names.items():
                official.setdefault(name, display)
    for code in intent.sport_codes:
        for name, display in SPORT_OFFICIAL_NAMES.get(code, {}).items():
            official.setdefault(name, display)
    if core_norm in official:
        return official[core_norm]
    return None


def _title_fan_marker(title_tokens: list[str]) -> Optional[str]:
    title_sing = _sing_seq(title_tokens)
    for phrase in FAN_TITLE_PHRASES:
        if _seq_in(phrase, title_sing):
            return " ".join(phrase)
    return None


# --------------------------------------------------------------------------
# Resolution and title-quality signals
# --------------------------------------------------------------------------

LOW_VALUE_TITLE_FLAGS: dict[str, tuple[str, re.Pattern[str]]] = {
    "commentary": (
        "commentary/talking-head style title, not raw footage",
        re.compile(r"\b(?:commentary|commentaries|talking[- ]head|talking heads|opinion|panel discussion)\b", re.I),
    ),
    "commentary_family": (
        "commentary/OSINT/analysis style title, not raw footage",
        re.compile(
            r"\b(?:update from|live update from|frontline|geopolitics|military update|war update|"
            r"situation report|sitrep|osint|insights?|analysis)\b",
            re.I,
        ),
    ),
    "reaction": (
        "reaction video title, not raw footage",
        re.compile(r"\b(?:reaction|reactions|reacts|reacting|react to|watch[- ]?along)\b", re.I),
    ),
    "explainer": (
        "explainer/breakdown title, usually graphics or narration rather than raw footage",
        re.compile(r"\b(?:explainer|explained|explaining|explains|video essay|deep dive|breakdown)\b", re.I),
    ),
    "infographic": (
        "infographic/illustration/vector title, not raw footage",
        re.compile(r"\b(?:infographic|infographics|motion graphics?|animated map|illustration|illustrations|illustrated|vector)\b", re.I),
    ),
    "static_card": (
        "static-image/slideshow title, likely a text or still-image card",
        re.compile(r"\b(?:static[- ](?:image|card|frame|video)|still image|slideshow|photo montage|text only)\b", re.I),
    ),
    "blurred": (
        "blurred/copyright-card title, not usable source footage",
        re.compile(r"\b(?:blurred|blurred out|blurred to avoid|copyright issues|avoid copyright)\b", re.I),
    ),
    "end_card": (
        "end-card/outro title (Like & Share / Stay Tuned style)",
        re.compile(
            r"\b(?:like\s*(?:&|and|,)?\s*share|stay tuned|end[- ]card|end[- ]screen|outro|"
            r"thanks for watching|don'?t forget to subscribe|subscribe for more)\b",
            re.I,
        ),
    ),
}
COMMENTARY_QUALITY_FLAGS = frozenset({
    "commentary", "channel_commentary", "commentary_family", "deep_commentary",
    "explainer", "channel_explainer",
})
BLOCKING_QUALITY_FLAGS = (
    frozenset(LOW_VALUE_TITLE_FLAGS)
    | {"channel_commentary", "channel_reaction", "channel_explainer", "channel_infographic"}
    | {"deep_commentary", "kids_edutainment", "misleading_resolution"}
)
_CHANNEL_FLAG_CODES = {
    "commentary": "channel_commentary",
    "reaction": "channel_reaction",
    "explainer": "channel_explainer",
    "infographic": "channel_infographic",
}
_CHANNEL_LOW_VALUE_RE = re.compile(
    r"\b(?:commentary|explainer|explains|explained|reaction|reacts|reacting|infographic|infographics)\b", re.I
)
_CHANNEL_COMMENTARY_FAMILY_RE = re.compile(
    r"\b(?:insights?|frontline|update from|explains?|explained|analysis|analyses|geopolitics|"
    r"military update|war update|situation report|sitrep|war room|osint|intel|commentary|"
    r"deep dive|breakdown|conflict monitor|conflict monitoring|map room)\b",
    re.I,
)
_DESCRIPTION_COMMENTARY_RE = re.compile(
    r"(?:\bin this (?:video|episode|stream|update)\b|\bin today'?s (?:video|episode|update)\b|"
    r"\bi(?:'m| am)? (?:going to )?(?:break down|analy[sz]e|discuss|explain|review|look at|show you)\b|"
    r"\blet'?s (?:break down|discuss|look at|dive into|get into)\b|\bmy (?:analysis|take|breakdown|thoughts)\b|"
    r"\bi (?:think|believe)\b|\bin my opinion\b|\bpersonally\b|\bjoin me\b|"
    r"\bwelcome back\b|\bjoin (?:this|the) channel\b|\blike and subscribe\b|"
    r"\bsmash that like\b|\bcomment below\b|\blet me know\b|\bwhat do you think\b|"
    r"\bsupport the channel\b|\bpatreon\b)",
    re.I,
)
_DEEP_STRONG_COMMENTARY_RE = re.compile(
    r"\b(?:in this (?:video|episode|stream|update)|in today'?s (?:video|episode|update)|"
    r"welcome back|let me (?:explain|break|tell you)|let'?s (?:break down|dive into|get into|look at)|"
    r"my (?:analysis|take|breakdown)|i(?:'m| am) (?:going to )?(?:break down|analy[sz]e|discuss|explain)|"
    r"join (?:this|the) channel|like and subscribe|smash that like|hit the bell|comment below|"
    r"let me know (?:what|your)|what do you think|support the channel|patreon)\b",
    re.I,
)
_DEEP_OPINION_RE = re.compile(r"\b(?:i think|i believe|in my opinion|personally|as always)\b", re.I)

_STOCK_TEXT_RE = re.compile(
    r"\b(?:stock footage|free stock|royalty[- ]free|no copyright footage|stock video|stock clip|"
    r"b-?roll|broll)\b",
    re.I,
)
_STOCK_CHANNEL_RE = re.compile(
    r"\b(?:pexels|pixabay|videvo|storyblocks|artgrid|shutterstock|envato|videezy|mixkit|coverr)\b",
    re.I,
)
_KIDS_CHANNEL_RE = re.compile(
    r"\b(?:kids?|kidz|children'?s?|nursery|rhymes?|toons?|cartoon(?:s)?|animation|animated|"
    r"peekaboo|cocomelon|storybots|preschool|toddler|babies|baby|edutainment|ted[- ]?ed|kurzgesagt)\b",
    re.I,
)
_KIDS_TEXT_RE = re.compile(
    r"\b(?:for kids|kids? (?:video|learning|song|story|cartoon)|children'?s (?:video|song|story|animation)|"
    r"nursery rhymes?|preschool|toddler|edutainment|peekaboo|dr\.? binocs|storybots|cocomelon|cartoon|"
    r"animated (?:story|video|film|series)|animation for kids|fun facts for kids)\b",
    re.I,
)
_KIDS_STRONG_TAGS = {
    "kids", "kid", "kidz", "children", "children's", "cartoon", "cartoons", "animation",
    "animated", "nursery rhymes", "nursery", "rhymes", "edutainment", "preschool",
    "toddler", "peekaboo kidz", "dr binocs", "cocomelon", "storybots", "ted ed",
    "learning video", "educational video", "science for kids", "fun facts for kids",
}
_KIDS_EDU_TAGS = {
    "education", "educational", "learning", "learn", "explainer", "e-learning",
    "fun facts", "science", "history for kids",
}
_KIDS_CATEGORY_STRONG = {"kids", "children", "animation"}
_KIDS_CATEGORY_MEDIUM = {"film & animation", "film animation", "education"}
_OFFICIAL_INSTITUTION_RE = re.compile(
    r"\b(?:official|ministry|department|gov(?:ernment)?|embassy|consulate|parliament|congress|senate|"
    r"city of|state of|county of|police|sheriff|fire department|defen[cs]e|armed forces|military|army|"
    r"navy|air force|space force|white house|kremlin|nato|united nations|european commission|"
    r"european union|agency|authority|bureau|commission|council|office)\b",
    re.I,
)
_NEWS_NAME_WORD_TOKENS = {
    "news", "press", "journal", "times", "post", "herald", "tribune", "broadcast",
    "broadcasting", "television", "wire", "media", "network", "gazette", "chronicle",
    "observer", "desk",
}
_HISTORY_ARCHIVE_RE = re.compile(
    r"\b(?:archive|archives|archival|historical|history|newsreel|newsreels|vintage|retro|"
    r"silent film|early film|old footage|19\d0s)\b",
    re.I,
)
_HISTORICAL_SUBJECT_HINTS = (
    "apollo 11", "apollo xi", "moon landing", "moonwalk", "world war i", "world war ii", "ww2", "wwii",
)
GENERIC_CHAPTER_WORDS = {
    "introduction", "intro", "welcome", "conclusion", "outro", "recap", "summary",
    "overview", "closing", "ending", "start", "beginning", "final", "thoughts",
    "thanks", "watching", "wrap", "up", "end", "chapter", "section",
}


def intent_is_history_archive(intent: Optional[Intent]) -> bool:
    """True for historical/archive-style requests (old year, archive wording, known history topics)."""
    if intent is None:
        return False
    if any(int(year) <= 2015 for year in (intent.years or []) if str(year).isdigit()):
        return True
    text = normalize_text(" ".join(part for part in (
        getattr(intent, "raw_subject", ""), getattr(intent, "combined", ""), getattr(intent, "subject", ""),
    ) if part))
    if _HISTORY_ARCHIVE_RE.search(text):
        return True
    if re.search(r"\b(?:19[0-9]{2}|19[0-9]0s)\b", text):
        return True
    return any(hint in text for hint in _HISTORICAL_SUBJECT_HINTS)


def _intent_wants_kids(intent: Optional[Intent]) -> bool:
    if intent is None:
        return False
    text = normalize_text(" ".join(part for part in (
        getattr(intent, "raw_subject", ""), getattr(intent, "combined", ""), getattr(intent, "subject", ""),
    ) if part))
    return bool(re.search(
        r"\b(?:kids?|kidz|children|cartoon|cartoons|animation|animated|nursery|rhymes?|"
        r"edutainment|preschool|toddler|peekaboo|learning video)\b",
        text,
    ))


def _intent_is_factual(intent: Optional[Intent]) -> bool:
    if intent is None:
        return False
    return bool(intent.kind == "event" or intent.domain == "news" or intent_is_history_archive(intent))


def _intent_commentary_sensitive(intent: Optional[Intent]) -> bool:
    if intent is None:
        return False
    return bool(intent.kind == "event" or intent.domain == "news" or intent_is_history_archive(intent))


def _matched_in_subject(matched: str, intent: Optional[Intent]) -> bool:
    if intent is None:
        return False
    matched_tokens = {_singular(tok) for tok in text_tokens(matched)}
    if not matched_tokens:
        return False
    subject_tokens = set(_sing_phrase(intent.subject)) | set(_sing_phrase(intent.combined))
    return matched_tokens <= subject_tokens


def _kids_evidence(
    title: str,
    channel: str,
    description: str,
    categories: list[str],
    tags: list[str],
    intent: Optional[Intent],
) -> dict:
    reasons: list[str] = []
    strong = False
    medium = 0
    factual = _intent_is_factual(intent)
    cats_lower = {str(cat).strip().lower() for cat in categories if str(cat).strip()}
    tags_lower = {str(tag).strip().lower() for tag in tags if str(tag).strip()}
    if channel and _KIDS_CHANNEL_RE.search(channel):
        strong = True
        reasons.append(f"channel '{_snippet(channel, 40)}' looks like kids/edutainment/animation")
    if cats_lower & _KIDS_CATEGORY_STRONG:
        strong = True
        reasons.append("yt-dlp category: " + ", ".join(sorted(cats_lower & _KIDS_CATEGORY_STRONG)))
    if tags_lower & _KIDS_STRONG_TAGS:
        strong = True
        reasons.append("kids/animation tags: " + ", ".join(sorted(tags_lower & _KIDS_STRONG_TAGS)[:4]))
    if title and _KIDS_TEXT_RE.search(title):
        strong = True
        reasons.append("title mentions kids/edutainment/animation")
    if description and _KIDS_TEXT_RE.search(description[:1200]):
        strong = True
        reasons.append("description mentions kids/edutainment/animation")
    cat_medium = cats_lower & _KIDS_CATEGORY_MEDIUM
    if cat_medium:
        if factual:
            strong = True
            reasons.append("yt-dlp category on a factual/history query: " + ", ".join(sorted(cat_medium)))
        else:
            medium += 1
            reasons.append("yt-dlp category: " + ", ".join(sorted(cat_medium)))
    if tags_lower & _KIDS_EDU_TAGS:
        medium += 1
        reasons.append("educational/edutainment tags: " + ", ".join(sorted(tags_lower & _KIDS_EDU_TAGS)[:4]))
    return {"is_kids": bool(strong or medium >= 2), "reasons": reasons}


def classify_content(candidate: dict, intent: Optional[Intent] = None) -> dict:
    """Classify a candidate's source/content type from metadata.

    Categories: news_agency, archive_institution, kids_edutainment,
    commentary_analysis, stock, other. This is a sourcing preference signal,
    not a licence or permission judgement.
    """
    title = str(candidate.get("title") or "")
    channel = str(candidate.get("channel") or candidate.get("uploader") or "")
    description = str(candidate.get("description") or "")
    uploader_id = str(candidate.get("uploader_id") or "")
    raw_categories = candidate.get("categories") or []
    raw_tags = candidate.get("tags") or []
    categories = [str(item)[:80] for item in raw_categories if isinstance(item, str) and item.strip()][:12]
    tags = [str(item)[:80] for item in raw_tags if isinstance(item, str) and item.strip()][:30]
    verified = bool(candidate.get("verified") or candidate.get("channel_is_verified"))
    authentic_required = bool(intent is not None and (intent.kind == "event" or intent.domain == "news"))
    wants_kids = _intent_wants_kids(intent)
    factual = _intent_is_factual(intent)
    reasons: list[str] = []

    archive = _match_archive_institution(channel)
    if archive:
        reasons.append(f"known archive/institution channel: {archive}")
        return {
            "content_type": "archive_institution",
            "label": "archive/institution",
            "authentic_source": True,
            "authentic_required": authentic_required,
            "reasons": reasons,
            "wants_kids": wants_kids,
            "factual": factual,
        }
    agency = _match_news_agency(channel)
    if agency:
        reasons.append(f"known news agency/outlet channel: {agency}")
        return {
            "content_type": "news_agency",
            "label": "news/agency",
            "authentic_source": True,
            "authentic_required": authentic_required,
            "reasons": reasons,
            "wants_kids": wants_kids,
            "factual": factual,
        }

    kids = _kids_evidence(title, channel, description, categories, tags, intent)
    if kids["is_kids"]:
        return {
            "content_type": "kids_edutainment",
            "label": "kids/edutainment/animation",
            "authentic_source": False,
            "authentic_required": authentic_required,
            "reasons": kids["reasons"],
            "wants_kids": wants_kids,
            "factual": factual,
        }

    commentary_reasons: list[str] = []
    if _CHANNEL_LOW_VALUE_RE.search(channel) or _CHANNEL_COMMENTARY_FAMILY_RE.search(channel):
        commentary_reasons.append(f"channel name suggests commentary/OSINT/analysis: '{_snippet(channel, 50)}'")
    title_family = LOW_VALUE_TITLE_FLAGS["commentary_family"][1].search(title)
    if title_family:
        commentary_reasons.append(f"title commentary-family wording: '{title_family.group(0)}'")
    for code in ("commentary", "explainer", "reaction", "infographic"):
        _, pattern = LOW_VALUE_TITLE_FLAGS[code]
        match = pattern.search(title)
        if match:
            commentary_reasons.append(f"title {code} wording: '{match.group(0)}'")
            break
    if description and _intent_commentary_sensitive(intent) and _DESCRIPTION_COMMENTARY_RE.search(description[:1200]):
        commentary_reasons.append("first-person commentary/opinion wording in description")
    deep = candidate.get("deep") if isinstance(candidate.get("deep"), dict) else {}
    if deep and isinstance(deep.get("low_value_flags"), list) and deep.get("low_value_flags"):
        commentary_reasons.append("commentary/opinion wording in chapters/subtitles")
    if commentary_reasons:
        return {
            "content_type": "commentary_analysis",
            "label": "commentary/OSINT/analysis",
            "authentic_source": False,
            "authentic_required": authentic_required,
            "reasons": commentary_reasons,
            "wants_kids": wants_kids,
            "factual": factual,
        }

    if _STOCK_CHANNEL_RE.search(channel) or _STOCK_TEXT_RE.search(title) or _STOCK_TEXT_RE.search(description[:800]):
        reasons.append("stock/b-roll wording in channel, title or description")
        return {
            "content_type": "stock",
            "label": "stock",
            "authentic_source": False,
            "authentic_required": authentic_required,
            "reasons": reasons,
            "wants_kids": wants_kids,
            "factual": factual,
        }

    if verified:
        subject_sing = _sing_seq(intent.subject_tokens) if intent is not None else []
        official_name = _official_channel_name(channel, intent, subject_sing) if intent is not None else None
        channel_tokens = {_singular(tok) for tok in text_tokens(channel)}
        if _OFFICIAL_INSTITUTION_RE.search(channel) or (official_name and factual):
            reasons.append(
                f"verified official channel: {official_name or _snippet(channel, 50)}"
            )
            return {
                "content_type": "archive_institution",
                "label": "official institution",
                "authentic_source": True,
                "authentic_required": authentic_required,
                "reasons": reasons,
                "wants_kids": wants_kids,
                "factual": factual,
            }
        categories_lower = {str(cat).strip().lower() for cat in categories if str(cat).strip()}
        if channel_tokens & _NEWS_NAME_WORD_TOKENS or "news & politics" in categories_lower:
            reasons.append(f"verified news channel: {_snippet(channel, 50)}")
            return {
                "content_type": "news_agency",
                "label": "verified news channel",
                "authentic_source": True,
                "authentic_required": authentic_required,
                "reasons": reasons,
                "wants_kids": wants_kids,
                "factual": factual,
            }

    return {
        "content_type": "other",
        "label": "other",
        "authentic_source": False,
        "authentic_required": authentic_required,
        "reasons": reasons,
        "wants_kids": wants_kids,
        "factual": factual,
    }


def is_generic_chapter_title(title: Any) -> bool:
    """True for generic chapter labels (Introduction, Intro, Welcome, Conclusion, Outro, Recap...)."""
    raw = re.sub(r"^[\s\d.:#\-–—]+", "", str(title or "").strip())
    if not raw:
        return True
    normalized = normalize_text(raw)
    if re.match(
        r"^(?:introduction|intro|welcome(?:\s+back)?|conclusion|outro|recap|summary|overview|"
        r"closing|ending|final thoughts|wrap\s*up|thanks for watching)(?:\b|$)",
        normalized,
    ):
        return True
    tokens = [_singular(tok) for tok in text_tokens(normalized)]
    if not tokens:
        return True
    return all(tok in GENERIC_CHAPTER_WORDS for tok in tokens)

_RESOLUTION_CLAIM_RE = re.compile(r"(?<![a-z0-9])(8k|4k|2160p|1440p|1080p|720p)(?![a-z])", re.I)
_RESOLUTION_CLAIM_RE_FULLHD = re.compile(r"\bfull hd\b", re.I)
_CLAIM_HEIGHTS = {
    "8k": 4320,
    "2160p": 2160,
    "4k": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "full hd": 1080,
    "720p": 720,
}


def _positive_int(value: Any) -> Optional[int]:
    try:
        if isinstance(value, bool) or value is None:
            return None
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def resolution_from_candidate(candidate: dict) -> dict:
    """Read width/height from explicit fields or a WxH / 1080p string."""
    width = _positive_int(candidate.get("width") if candidate.get("width") is not None else candidate.get("video_width"))
    height = _positive_int(candidate.get("height") if candidate.get("height") is not None else candidate.get("video_height"))
    source = candidate.get("resolution_source")
    raw_resolution = (
        candidate.get("resolution")
        or candidate.get("video_resolution")
        or candidate.get("quality_label")
        or ""
    )
    fixed_width = width
    fixed_height = height
    if isinstance(raw_resolution, dict):
        fixed_width = width if width is not None else _positive_int(raw_resolution.get("width"))
        fixed_height = height if height is not None else _positive_int(raw_resolution.get("height"))
        if not source:
            source = raw_resolution.get("source")
        raw = ""
    else:
        raw = str(raw_resolution).strip()
    width, height = fixed_width, fixed_height
    if width is None or height is None:
        match = re.search(r"(\d{2,5})\s*[x×]\s*(\d{2,5})", raw, re.I)
        if match:
            width = _positive_int(match.group(1))
            height = _positive_int(match.group(2))
        elif width is None and height is None:
            match = re.search(r"\b(\d{3,4})[pi]\b", raw, re.I)
            if match:
                height = _positive_int(match.group(1))
    if width is None and height is None and not source:
        source = None
    elif not source:
        source = "search metadata"
    return {
        "width": width,
        "height": height,
        "source": source,
    }


def title_resolution_claim(title: Any) -> Optional[dict]:
    text = normalize_text(title)
    best: Optional[tuple[int, str]] = None
    for match in _RESOLUTION_CLAIM_RE.finditer(text):
        key = match.group(1).lower()
        height = _CLAIM_HEIGHTS.get(key)
        if height and (best is None or height > best[0]):
            best = (height, match.group(1).upper())
    if _RESOLUTION_CLAIM_RE_FULLHD.search(text):
        if best is None or 1080 > best[0]:
            best = (1080, "Full HD")
    if best is None:
        return None
    return {"height": best[0], "label": best[1]}


def _intent_subject_tokens(intent: Optional[Intent]) -> set[str]:
    if intent is None:
        return set()
    return {_singular(tok) for tok in intent.subject_tokens}


def detect_low_value_flags(
    candidate: dict,
    intent: Optional[Intent] = None,
    *,
    content: Optional[dict] = None,
) -> list[dict]:
    """Flag commentary/explainer/card/end-card/kids style titles, channels and metadata."""
    title = str(candidate.get("title") or "")
    channel = str(candidate.get("channel") or candidate.get("uploader") or "")
    description = str(candidate.get("description") or "")
    subject_sing = _intent_subject_tokens(intent)
    content = content if isinstance(content, dict) else classify_content(candidate, intent)
    flags: list[dict] = []
    for code, (label, pattern) in LOW_VALUE_TITLE_FLAGS.items():
        match = pattern.search(title)
        if not match:
            continue
        matched_text = match.group(0)
        matched_tokens = {_singular(tok) for tok in text_tokens(matched_text)}
        if subject_sing and matched_tokens and matched_tokens <= subject_sing:
            # The user explicitly asked for this concept (e.g. "explained").
            continue
        if code == "commentary_family" and content.get("authentic_source"):
            continue
        flags.append({
            "code": code,
            "label": label,
            "matched": matched_text,
            "where": "title",
        })
    channel_match = _CHANNEL_LOW_VALUE_RE.search(channel)
    if channel_match:
        chan_text = channel_match.group(0).lower()
        if "explain" in chan_text:
            chan_code = "channel_explainer"
        elif "react" in chan_text:
            chan_code = "channel_reaction"
        elif "infographic" in chan_text:
            chan_code = "channel_infographic"
        else:
            chan_code = "channel_commentary"
        if not (subject_sing and _singular(chan_text) in subject_sing):
            flags.append({
                "code": chan_code,
                "label": f"channel name suggests commentary/explainer content ('{channel_match.group(0)}')",
                "matched": channel_match.group(0),
                "where": "channel",
            })
    if not content.get("authentic_source"):
        family_match = _CHANNEL_COMMENTARY_FAMILY_RE.search(channel)
        if family_match and not _matched_in_subject(family_match.group(0), intent):
            flags.append({
                "code": "channel_commentary",
                "label": (
                    "channel name suggests commentary/OSINT/analysis content "
                    f"('{family_match.group(0)}')"
                ),
                "matched": family_match.group(0),
                "where": "channel",
            })
        if (
            description
            and intent is not None
            and _intent_commentary_sensitive(intent)
            and _DESCRIPTION_COMMENTARY_RE.search(description[:1200])
        ):
            match = _DESCRIPTION_COMMENTARY_RE.search(description[:1200])
            flags.append({
                "code": "commentary",
                "label": "first-person commentary/opinion wording in the description, not raw news footage",
                "matched": match.group(0) if match else "",
                "where": "description",
            })
    if (
        content.get("content_type") == "kids_edutainment"
        and not content.get("wants_kids")
        and (intent is None or content.get("factual"))
    ):
        reasons = content.get("reasons") or []
        flags.append({
            "code": "kids_edutainment",
            "label": "kids/edutainment/animation content, not raw factual footage",
            "matched": _snippet(reasons[0] if reasons else "kids/edutainment metadata", 60),
            "where": "metadata",
        })
    if (
        not content.get("authentic_source")
        and intent is not None
        and _intent_commentary_sensitive(intent)
    ):
        deep = candidate.get("deep") if isinstance(candidate.get("deep"), dict) else {}
        for item in (deep.get("low_value_flags") or candidate.get("deep_low_value_flags") or []):
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "deep_commentary")
            flags.append({
                "code": code,
                "label": str(item.get("label") or "first-person/opinion commentary wording in chapters/subtitles"),
                "matched": item.get("matched") or "",
                "where": str(item.get("where") or "transcript"),
            })
    # Multiple flags can describe the same issue; dedupe codes.
    seen: set[str] = set()
    unique: list[dict] = []
    for flag in flags:
        if flag["code"] in seen:
            continue
        seen.add(flag["code"])
        unique.append(flag)
    return unique


def misleading_resolution_is_egregious(claim: Any, height: Any) -> bool:
    """True when a title's resolution overclaim is far beyond ordinary marketing.

    A 4K title on a real 1080p clip is only a penalty/demotion; claims such as
    4K at <=720p or 8K at <=1440p (or any claim >= 3x the real height) remain
    blocking even when the height itself clears --min-height.
    """
    try:
        claimed = int(claim.get("height") if isinstance(claim, dict) else claim)
        actual = int(height)
    except (TypeError, ValueError):
        return False
    if claimed <= 0 or actual <= 0 or claimed <= actual:
        return False
    if claimed >= 2160 and actual <= 720:
        return True
    if claimed >= 4320 and actual <= 1440:
        return True
    return actual * 3 <= claimed


def quality_info(candidate: dict, intent: Optional[Intent] = None) -> dict:
    """JSON-friendly resolution, content-type and title-quality metadata for a candidate."""
    res = resolution_from_candidate(candidate)
    width, height, source = res["width"], res["height"], res["source"]
    content = classify_content(candidate, intent)
    flags = detect_low_value_flags(candidate, intent, content=content)
    claim = title_resolution_claim(candidate.get("title") or "")
    misleading = bool(claim and height and height < claim["height"])
    misleading_egregious = bool(misleading and misleading_resolution_is_egregious(claim, height))
    if misleading:
        flags.append({
            "code": "misleading_resolution",
            "label": f"title claims {claim['label']} but metadata reports {height}p",
            "matched": claim["label"],
            "where": "title",
        })
    if height:
        label = f"{width}x{height}" if width else f"{height}p"
        height_label = f"{height}p"
        source_name = source or "candidate metadata"
        reason = f"{source_name} reported {label}"
    else:
        label = None
        height_label = None
        source_name = source or "unavailable"
        error = candidate.get("resolution_error") or candidate.get("probe_error")
        reason = "no width/height in metadata"
        if error:
            reason += f" (metadata probe failed: {_snippet(error, 80)})"
        else:
            reason += "; bounded metadata probe did not report a resolution"
    bitrate_raw = candidate.get("bitrate_kbps")
    try:
        bitrate = round(float(bitrate_raw), 1) if bitrate_raw is not None and not isinstance(bitrate_raw, bool) else None
    except (TypeError, ValueError):
        bitrate = None
    return {
        "resolution": {
            "width": width,
            "height": height,
            "label": label,
            "height_label": height_label,
            "bitrate_kbps": bitrate,
            "source": source_name,
            "reason": reason,
            "claimed": claim["label"] if claim else None,
            "claimed_height": claim["height"] if claim else None,
            "misleading_claim": misleading,
            "misleading_egregious": misleading_egregious,
        },
        "flags": [flag["code"] for flag in flags],
        "flag_details": flags,
        "flag_labels": [flag["label"] for flag in flags],
        "thumbnail": candidate.get("thumbnail") or None,
        "needs_visual_review": True,
        "content_type": content["content_type"],
        "content_type_label": content["label"],
        "content_type_reasons": list(content.get("reasons") or []),
        "authentic_source": bool(content.get("authentic_source")),
        "authentic_required": bool(content.get("authentic_required")),
        "archive_source": archive_source_match(candidate),
    }


# --------------------------------------------------------------------------
# Candidate verification
# --------------------------------------------------------------------------

def confidence_from_score(score: float) -> float:
    """Map an additive evidence score to a 0..1 confidence (logistic curve)."""
    value = 1.0 / (1.0 + math.exp(-CONFIDENCE_K * (float(score) - CONFIDENCE_CENTER)))
    return round(max(0.0, min(1.0, value)), 3)


def finalize_confidence(score: float, signals: Iterable[dict]) -> float:
    """Confidence from score, capped while a hard factual contradiction stands."""
    confidence = confidence_from_score(score)
    if any(
        signal.get("code") in HARD_MISMATCH_CODES and float(signal.get("weight") or 0.0) < 0
        for signal in signals
    ):
        confidence = min(confidence, HARD_MISMATCH_CAP)
    return confidence


def _fmt_duration(seconds: float) -> str:
    return format_timestamp(seconds)


def _years_in(text: str) -> set[int]:
    return {int(m.group(0)) for m in _YEAR_RE.finditer(normalize_text(text))}


def _ranges_in(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for match in _SEASON_RANGE_RE.finditer(normalize_text(text)):
        start = int(match.group(1))
        end_raw = match.group(2)
        end = int(end_raw) if len(end_raw) == 4 else (start // 100) * 100 + int(end_raw)
        if len(end_raw) == 2 and end < start:
            end += 100
        pair = (start, end)
        if pair not in ranges:
            ranges.append(pair)
    return ranges


def _season_numbers_in(text: str) -> set[int]:
    found: set[int] = set()
    for match in _SEASON_NUM_RE.finditer(normalize_text(text)):
        raw = match.group(1)
        number = int(raw) if raw.isdigit() else _NUMBER_WORDS.get(raw)
        if number is not None:
            found.add(number)
    return found


def _evaluate_temporal(intent: Intent, title: str, description: str, add) -> tuple[bool, bool]:
    """Return (temporal_ok_for_exact, any_temporal_constraint)."""
    title_years = _years_in(title)
    title_ranges = _ranges_in(title)
    desc_years = _years_in(description) if description else set()
    desc_ranges = _ranges_in(description) if description else set()
    ok = True
    constrained = False
    soft_year = intent.kind == "event" or intent.domain == "product_tech"

    if intent.years:
        constrained = True
        expected = list(intent.years)
        expected_text = ", ".join(str(y) for y in expected)
        present = [y for y in expected if y in title_years]
        if len(present) == len(expected):
            add("year_match", f"year {expected_text} in title", 0.6 if soft_year else 0.8)
        elif present:
            missing = [y for y in expected if y not in title_years]
            add(
                "year_partial",
                f"title has {', '.join(map(str, present))} but not {', '.join(map(str, missing))}",
                -0.25 if soft_year else -1.0,
            )
            if not soft_year:
                ok = False
        else:
            other = sorted(y for y in title_years if y not in expected)
            if other:
                add(
                    "year_mismatch",
                    f"year mismatch: title has {', '.join(map(str, other))}, expected {expected_text}",
                    -2.5 if soft_year else -3.5,
                )
                ok = False
            elif all(y in desc_years for y in expected):
                add(
                    "year_in_description",
                    f"expected year {expected_text} only in description",
                    0.4 if soft_year else 0.35,
                )
            else:
                the_year = expected_text
                add(
                    "year_unverified",
                    f"expected year {the_year} not shown in title"
                    + (" (soft for news/event or product queries; check description and deep evidence)" if soft_year else ""),
                    0.0 if soft_year else -0.8,
                )
                if not soft_year:
                    ok = False

    if intent.seasons:
        constrained = True
        title_token_set = set(tokenize(title))
        for start, end in intent.seasons:
            label = f"{start}-{str(end)[-2:]}"
            matched = (start, end) in title_ranges or (
                start in title_years and (end in title_years or str(end)[-2:] in title_token_set)
            )
            if matched:
                add("season_match", f"season {label} in title", 0.8)
                continue
            if title_ranges:
                found = ", ".join(f"{s}-{str(e)[-2:]}" for s, e in title_ranges)
                add("season_mismatch", f"season mismatch: title has {found}, expected {label}", -3.5)
                ok = False
                continue
            if start in title_years or end in title_years:
                add("season_partial", f"title has only part of season {label}", -1.2)
                ok = False
                continue
            if title_years:
                other = ", ".join(str(y) for y in sorted(title_years))
                add("season_mismatch", f"season mismatch: title has {other}, expected {label}", -3.5)
                ok = False
                continue
            if (start, end) in desc_ranges:
                add("season_in_description", f"expected season {label} only in description", 0.35)
                continue
            add("season_unverified", f"expected season {label} not shown in title", -0.9)
            ok = False

    if intent.season_numbers:
        constrained = True
        found = _season_numbers_in(title)
        wanted = list(intent.season_numbers)
        wanted_text = ", ".join(str(n) for n in wanted)
        if all(n in found for n in wanted):
            add("season_number_match", f"season {wanted_text} in title", 0.6)
        elif found:
            add(
                "season_number_mismatch",
                f"season mismatch: title has season {', '.join(str(n) for n in sorted(found))}, expected {wanted_text}",
                -3.0,
            )
            ok = False
        elif _season_numbers_in(description):
            if all(n in _season_numbers_in(description) for n in wanted):
                add("season_number_in_description", f"season {wanted_text} only in description", 0.3)
            else:
                add("season_number_mismatch", f"description mentions another season, expected {wanted_text}", -1.2)
                ok = False
        else:
            add("season_number_unverified", f"expected season {wanted_text} not shown in title", -0.6)
            ok = False

    return ok, constrained


def _evaluate_subject(
    intent: Intent,
    candidate: dict,
    title_tokens: list[str],
    title_sing: list[str],
    channel_sing: list[str],
    desc_sing: list[str],
    candidate_codes: set[str],
    temporal_ok: bool,
    add,
) -> dict:
    subject_tokens = intent.subject_tokens
    total = len(subject_tokens)
    if total == 0:
        return {"evidence": True, "coverage": 1.0, "missing": False}
    kind = getattr(intent, "kind", "entity") or "entity"
    subject_label = intent.core_subject or intent.subject

    subject_s = _sing_seq(subject_tokens)
    title_set = set(title_sing)
    title_exact = _seq_in(subject_s, title_sing)

    units = _alias_units(subject_s)
    covered = [False] * total
    alias_hits: list[str] = []
    for start, end, aliases in units:
        for alias in aliases:
            if _seq_in(alias, title_sing):
                for index in range(start, end):
                    covered[index] = True
                alias_hits.append(" ".join(alias))
                break

    partial_alias_tokens: dict[int, str] = {}
    matched_count = 0
    sport_matched = False
    for index, tok_s in enumerate(subject_s):
        if covered[index]:
            matched_count += 1
            continue
        if tok_s in title_set:
            covered[index] = True
            matched_count += 1
            continue
        token_aliases = TOKEN_ALIASES.get(tok_s) or TOKEN_ALIASES.get(subject_tokens[index], [])
        alias_hit = False
        for alt in token_aliases:
            if _seq_in(alt, title_sing):
                covered[index] = True
                matched_count += 1
                alias_hits.append(" ".join(alt))
                alias_hit = True
                break
        if alias_hit:
            continue
        partial_alt = None
        for alt in token_aliases:
            if len(alt) >= 2 and _seq_in(alt[:-1], title_sing) and not _seq_in(alt, title_sing):
                partial_alt = alt
                break
        if partial_alt is not None:
            partial_alias_tokens[index] = " ".join(partial_alt)
            continue
        orig = subject_tokens[index]
        if orig in SPORT_WORD_CODES and candidate_codes:
            sport_codes = SPORT_WORD_CODES[orig]
            overlap = candidate_codes & sport_codes
            if overlap and (not intent.sport_codes or overlap & set(intent.sport_codes)):
                covered[index] = True
                matched_count += 1
                sport_matched = True
                continue

    title_coverage = (matched_count + 0.5 * len(partial_alias_tokens)) / total

    # Number/model evidence and lookalikes
    lookalike_label: Optional[str] = None
    if intent.numbers:
        for index, tok in enumerate(subject_tokens):
            if not (tok.isdigit() and len(tok) <= 3) or index == 0:
                continue
            prev = _singular(subject_tokens[index - 1])
            for pos, text_tok in enumerate(title_sing):
                if text_tok == prev and pos + 1 < len(title_sing):
                    nxt = title_sing[pos + 1]
                    if nxt != tok:
                        lookalike_label = f"looks like '{prev} {nxt}' rather than '{prev} {tok}'"
                    break
            if lookalike_label:
                break
    if not lookalike_label and partial_alias_tokens:
        index = sorted(partial_alias_tokens)[0]
        lookalike_label = (
            f"title matches part of an alias for '{subject_tokens[index]}' but not the full form "
            f"(expected '{partial_alias_tokens[index]}')"
        )
    title_numbers = {tok for tok in title_tokens if tok.isdigit() and len(tok) <= 3}
    number_matched = bool(intent.numbers) and all(num in title_numbers for num in intent.numbers)
    if intent.numbers and number_matched:
        add("number_match", f"number {', '.join(intent.numbers)} in title", 0.4)
    elif lookalike_label:
        add("lookalike_number", f"lookalike: {lookalike_label}", -1.8)
    else:
        # Secondary check: required number absent while the title carries other model numbers
        missing_numbers = [num for num in intent.numbers if num not in title_numbers]
        if missing_numbers and title_numbers:
            add(
                "lookalike_number",
                f"lookalike: title has number {', '.join(sorted(title_numbers))}, expected {', '.join(missing_numbers)}",
                -1.8,
            )
            lookalike_label = "number mismatch"

    evidence = True
    if title_coverage >= 0.999:
        if title_exact and temporal_ok and not partial_alias_tokens:
            add("subject_exact", f"title contains exact subject phrase '{subject_label}'", 2.4)
        elif alias_hits and not partial_alias_tokens:
            add("subject_alias", f"title matches '{subject_label}' via alias '{alias_hits[0]}'", 2.0)
        else:
            label = f"title mentions all subject terms ('{subject_label}')"
            if sport_matched:
                label += " via sport code"
            add("subject_full", label, 1.9)
        _matchup_signals(intent, title_sing, channel_sing, add)
        return {"evidence": True, "coverage": 1.0, "missing": False}

    if title_coverage > 0:
        matched_terms = [subject_tokens[i] for i in range(total) if covered[i]]
        missing_terms = [subject_tokens[i] for i in range(total) if not covered[i] and i not in partial_alias_tokens]
        if kind == "generic":
            weight = -(0.5 + 1.2 * (1.0 - title_coverage))
        elif kind == "event":
            weight = -(0.5 + 1.0 * (1.0 - title_coverage))
        else:
            weight = -(1.2 + 2.0 * (1.0 - title_coverage))
        detail = f"title mentions {len(matched_terms)} of {total} subject terms"
        if missing_terms:
            detail += f"; missing {', '.join(missing_terms)}"
        add("subject_partial", detail, weight)
        if kind == "entity" and total >= 2 and matched_count == 1 and not lookalike_label and not alias_hits:
            only = matched_terms[0] if matched_terms else "one term"
            if all(tok.isalpha() for tok in subject_tokens):
                add(
                    "generic_name_only",
                    f"matches only one name term ('{only}'); may be a different person or topic",
                    -1.6,
                )
            else:
                add(
                    "generic_name_only",
                    f"matches only one subject term ('{only}'); other required terms are missing",
                    -1.6,
                )
        if len(intent.matchup_sides) == 2:
            _matchup_signals(intent, title_sing, channel_sing, add)
        return {"evidence": True, "coverage": title_coverage, "missing": False}

    # Nothing in the title: check channel and description for weak evidence
    channel_cov = sum(1 for tok in subject_s if tok in set(channel_sing)) / total
    desc_cov = sum(1 for tok in subject_s if tok in set(desc_sing)) / total
    channel_name = _snippet(candidate.get("channel") or candidate.get("uploader") or "", 50)
    if channel_cov >= 0.999:
        add("subject_in_channel", f"subject appears in channel name '{channel_name}', not the title", 1.5)
    elif desc_cov >= 0.999:
        add("subject_in_description", "subject appears in the description, not the title", 0.8)
    elif max(channel_cov, desc_cov) > 0:
        cov = 0.5 * max(channel_cov, desc_cov)
        if kind == "event":
            weight = -(0.4 + 0.8 * (1.0 - cov))
        elif kind == "generic":
            weight = -(0.3 + 0.8 * (1.0 - cov))
        else:
            weight = -(1.2 + 2.0 * (1.0 - cov))
        add("subject_partial", "subject only partly appears in the channel or description, not the title", weight)
        if len(intent.matchup_sides) == 2:
            _matchup_signals(intent, title_sing, channel_sing, add)
    else:
        add("subject_missing", f"title, channel and description never mention '{subject_label}'", -6.0)
        evidence = False
    return {"evidence": evidence, "coverage": 0.0, "missing": not evidence}


def _evaluate_soft_terms(
    intent: Intent,
    title_sing: list[str],
    channel_sing: list[str],
    desc_sing: list[str],
    add,
) -> int:
    """Score event/issue and month/date terms softly; returns title event-group matches."""
    if intent.kind != "event":
        return 0
    matched_title_groups = 0
    soft_tokens = list(intent.soft_tokens)
    if soft_tokens:
        matched_groups: dict[str, tuple[str, str]] = {}
        for tok in soft_tokens:
            tok_s = _singular(tok)
            groups = EVENT_TOKEN_GROUPS.get(tok_s)
            if groups:
                for group in groups:
                    if group in matched_groups:
                        continue
                    candidates = EVENT_GROUP_SEQUENCES.get(group) or [[tok_s]]
                    for seq in candidates:
                        for where, hay in (("title", title_sing), ("channel", channel_sing), ("description", desc_sing)):
                            if hay and _seq_in(seq, hay):
                                matched_groups[group] = (" ".join(seq), where)
                                break
                        if group in matched_groups:
                            break
            else:
                group = tok_s
                if group in matched_groups:
                    continue
                for where, hay in (("title", title_sing), ("channel", channel_sing), ("description", desc_sing)):
                    if hay and _seq_in([tok_s], hay):
                        matched_groups[group] = (tok, where)
                        break
        if not matched_groups:
            add(
                "event_terms_missing",
                "event/issue terms (" + ", ".join(soft_tokens) + ") not found in title, channel or description (soft relevance signal)",
                -0.35,
            )
        else:
            matched_title_groups = sum(1 for _, (_, where) in matched_groups.items() if where == "title")
            ordered = list(matched_groups.items())
            total_weight = 0.0
            for index, (group, (phrase, where)) in enumerate(ordered):
                base = 0.45 if index == 0 else 0.25
                weight = base if where == "title" else round(base * 0.5, 2)
                weight = min(weight, max(0.0, 0.95 - total_weight))
                if weight <= 0:
                    continue
                total_weight += weight
                add(
                    "event_term_match",
                    f"event/issue term match for '{group.replace('_', ' ')}' via '{phrase}' in {where}",
                    round(weight, 2),
                )
    if intent.date_tokens:
        matched_months: list[str] = []
        for tok in intent.date_tokens:
            key = _singular(tok) if _singular(tok) in _MONTH_ALIASES else tok
            aliases = _MONTH_ALIASES.get(key, [key])
            seqs = [_sing_phrase(alias) or [alias] for alias in aliases]
            for where, hay in (("title", title_sing), ("channel", channel_sing), ("description", desc_sing)):
                if hay and any(_seq_in(seq, hay) for seq in seqs):
                    matched_months.append(tok)
                    break
        if matched_months:
            add("date_match", f"month/date term in metadata: {', '.join(dict.fromkeys(matched_months))}", 0.3)
        else:
            add(
                "date_unverified",
                "month/date term not shown in title, channel or description (soft for news/event requests)",
                0.0,
            )
    return matched_title_groups


def _matchup_signals(intent: Intent, title_sing: list[str], channel_sing: list[str], add) -> None:
    if len(intent.matchup_sides) != 2:
        return
    left, right = intent.matchup_sides
    left_s = _sing_seq(left)
    right_s = _sing_seq(right)
    haystack = list(title_sing) + list(channel_sing)
    left_hit = any(tok in haystack for tok in left_s)
    right_hit = any(tok in haystack for tok in right_s)
    if left_hit and right_hit:
        add("matchup_match", "both sides of the matchup appear", 0.5)
    elif left_hit != right_hit:
        missing = right if left_hit else left
        add("wrong_matchup", f"only one side of the matchup appears; missing '{' '.join(missing)}'", -2.8)


def _evaluate_angle(
    intent: Intent,
    title_sing: list[str],
    desc_sing: list[str],
    add,
    *,
    subject_coverage: float = 1.0,
    subject_confident: bool = False,
    event_title_match: bool = False,
    trusted_source: bool = False,
) -> None:
    if not intent.angle_configured:
        return
    angle_label = intent.angle or "angle"
    for index, variant in enumerate(intent.angle_variants):
        if _angle_seq_in(variant, title_sing):
            if index == 0:
                add("angle_match", f"angle match: '{angle_label}'", 1.2)
            else:
                add("angle_synonym", f"angle match: '{' '.join(variant)}' for '{angle_label}'", 0.9)
            return
    for variant in intent.angle_variants:
        if desc_sing and _angle_seq_in(variant, desc_sing):
            add("angle_in_description", f"angle terms for '{angle_label}' appear only in the description", 0.3)
            return
    if getattr(intent, "kind", "entity") == "generic":
        # Angle terms are soft visual hints for generic/b-roll requests when the
        # subject is already fully covered; keep a small nudge instead of an
        # entity-style contradiction penalty.
        if subject_coverage >= 0.999:
            add(
                "angle_missing",
                f"title has no '{angle_label}' terms (soft hint for generic/b-roll request)",
                -0.3,
            )
        else:
            add("angle_missing", f"title has no '{angle_label}' terms", -0.8)
        return
    # Verified agencies/archives often title stories by the event itself
    # ("Ukraine strikes Crimea bridge again") rather than the requested shot
    # angle. Soften the missing-angle penalty there and when the full subject
    # plus a tight event-term match already anchor the candidate.
    if trusted_source:
        add(
            "angle_missing",
            f"title has no '{angle_label}' terms (softened for a known news agency/archive/official channel)",
            -0.3,
        )
    elif subject_confident and event_title_match:
        add(
            "angle_missing",
            f"title has no '{angle_label}' terms (softened: subject and event term already match)",
            -0.5,
        )
    else:
        add("angle_missing", f"title has no '{angle_label}' terms", -1.8)


def _evaluate_duration(intent: Intent, candidate: dict, title_raw: str, title_tokens: list[str], url: str, add) -> None:
    spec = intent.duration
    duration = _to_float(candidate.get("duration"))
    title_sing = _sing_seq(title_tokens)

    # Short-form vertical clips
    is_short = bool(_SHORTS_RE.search(title_raw or "")) or "/shorts/" in (url or "") or "youtube.com/shorts" in (url or "")
    if is_short and not intent.allow_shorts:
        add("shorts_penalty", "short-form clip (#shorts); usually vertical, truncated or low-bitrate", -1.4)

    compilation_hit = None
    for phrase in COMPILATION_PHRASES:
        if _seq_in(phrase, title_sing):
            compilation_hit = " ".join(phrase)
            break

    if duration is None:
        add("duration_unknown", "duration unknown", -0.1)
        if spec.compilation and compilation_hit and spec.clip:
            add("compilation_title", f"title looks like a compilation ('{compilation_hit}')", -0.8)
        return
    if duration < spec.ideal_min:
        weight = -1.2 if duration < 8 else -0.9
        add("duration_short", f"duration {_fmt_duration(duration)} is shorter than the {spec.label} ideal ({_fmt_duration(spec.ideal_min)}+)", weight)
    elif duration <= spec.ideal_max:
        add("duration_fit", f"duration {_fmt_duration(duration)} fits the {spec.label} target", 0.6)
    elif duration <= spec.accept_max:
        add("duration_ok", f"duration {_fmt_duration(duration)} is acceptable for {spec.label}", 0.1)
    else:
        span = max(1.0, spec.hard_max - spec.accept_max)
        scale = min(1.0, (duration - spec.accept_max) / span)
        weight = -2.4 if duration > spec.hard_max else -(0.8 + 1.4 * scale)
        add("duration_long", f"duration {_fmt_duration(duration)} is long for {spec.label}", weight)

    if spec.compilation:
        if duration > spec.compilation_limit:
            add(
                "compilation_too_long",
                f"overly long compilation ({_fmt_duration(duration)}) for a '{spec.label}' request",
                -1.6,
            )
        elif compilation_hit and duration > spec.ideal_max:
            add("compilation_title", f"title looks like a compilation ('{compilation_hit}')", -0.8)


def verify_candidate(candidate: dict, intent: Intent) -> dict:
    """Verify one candidate dict against an Intent.

    Returns {"confidence": 0..1, "score": float, "signals": [{"code","label","weight"}]}.
    Confidence is derived from the summed signal weights via a logistic curve.
    """
    title_raw = str(candidate.get("title") or "")
    channel_raw = str(candidate.get("channel") or candidate.get("uploader") or "")
    description_raw = str(candidate.get("description") or "")
    url = str(candidate.get("url") or "")

    title_tokens = text_tokens(title_raw)
    channel_tokens = text_tokens(channel_raw)
    desc_tokens = text_tokens(description_raw)[:600]
    title_sing = _sing_seq(title_tokens)
    channel_sing = _sing_seq(channel_tokens)
    desc_sing = _sing_seq(desc_tokens)

    signals: list[dict] = []

    def add(code: str, label: str, weight: float) -> None:
        signals.append({"code": code, "label": label, "weight": round(float(weight), 2)})

    content = classify_content(candidate, intent)
    verified = bool(candidate.get("verified") or candidate.get("channel_is_verified"))
    channel_fan = any(tok in _FAN_CHANNEL_TOKENS for tok in channel_sing)
    title_fan = _title_fan_marker(title_tokens)
    official_name = None if channel_fan else _official_channel_name(channel_raw, intent, _sing_seq(intent.subject_tokens))
    agency = _match_news_agency(channel_raw)
    archive = _match_archive_institution(channel_raw)
    trusted_source = bool(archive or agency or content.get("authentic_source"))

    # --- Sport code -------------------------------------------------------
    candidate_codes: set[str] = set()
    for hay in (title_sing, channel_sing):
        for phrase, code in SPORT_MARKERS:
            if _seq_in(phrase, hay):
                candidate_codes.add(code)
    if intent.sport_codes and candidate_codes:
        compatible = sorted(code for code in candidate_codes if _sports_compatible(code, intent.sport_codes))
        if compatible:
            add("sport_match", f"sport match: {_sport_label(compatible)}", 0.5)
        else:
            add(
                "wrong_sport_code",
                f"wrong sport code: looks like {_sport_label(sorted(candidate_codes))} "
                f"(expected {_sport_label(intent.sport_codes)})",
                -2.6,
            )

    # --- Exclusions -------------------------------------------------------
    exclusion_penalty = 0.0
    for seq in intent.exclusions:
        where = None
        if _seq_in(seq, title_sing):
            where = "title"
        elif _seq_in(seq, channel_sing):
            where = "channel"
        if where:
            weight = -4.5
            label = f"contains excluded term '{' '.join(seq)}' in {where} (user said not '{' '.join(seq)}')"
        elif desc_sing and _seq_in(seq, desc_sing):
            weight = -1.5
            label = f"description mentions excluded term '{' '.join(seq)}'"
        else:
            continue
        if exclusion_penalty + weight < -6.5:
            weight = max(-6.5 - exclusion_penalty, -0.5)
        exclusion_penalty += weight
        add("excluded_term", label, weight)

    # --- Gender -----------------------------------------------------------
    title_has_women = any(tok in _WOMEN_MARKERS for tok in title_sing + channel_sing)
    title_has_men = any(tok in _MEN_MARKERS for tok in title_sing + channel_sing)
    if intent.women_required:
        if title_has_men and not title_has_women:
            add("wrong_gender", "title/channel says men's/male but the request is women's", -2.4)
        elif title_has_women:
            add("women_match", "women's marker present in title/channel", 0.6)
        else:
            add("women_required_missing", "women's marker not found in title/channel (request is women's)", -1.3)
    elif intent.exclude_women:
        if title_has_women:
            add("excluded_women", "title/channel has a women's marker but the request excludes women's", -3.0)

    # --- Years, seasons, season numbers -----------------------------------
    temporal_ok, _ = _evaluate_temporal(intent, title_raw, description_raw, add)

    # --- Subject, aliases, numbers, lookalikes, matchup -------------------
    subject_state = _evaluate_subject(
        intent, candidate, title_tokens, title_sing, channel_sing, desc_sing,
        candidate_codes, temporal_ok, add,
    )
    event_title_match_count = 0
    if subject_state["evidence"]:
        event_title_match_count = _evaluate_soft_terms(intent, title_sing, channel_sing, desc_sing, add)

    # --- Angle ------------------------------------------------------------
    if subject_state["evidence"]:
        _evaluate_angle(
            intent, title_sing, desc_sing, add,
            subject_coverage=float(subject_state.get("coverage") or 0.0),
            subject_confident=float(subject_state.get("coverage") or 0.0) >= 0.999,
            event_title_match=event_title_match_count > 0,
            trusted_source=trusted_source,
        )

    # --- Duration, shorts, compilations -----------------------------------
    _evaluate_duration(intent, candidate, title_raw, title_tokens, url, add)

    # --- Resolution and title-quality signals ------------------------------
    quality = quality_info(candidate, intent)
    resolution = quality["resolution"]
    height = resolution.get("height")
    if height:
        label = resolution.get("label") or f"{height}p"
        if height >= 2160:
            add("resolution_uhd", f"resolution: {label} (4K/UHD)", 0.5)
        elif height >= 1440:
            add("resolution_1440p", f"resolution: {label}", 0.4)
        elif height >= 1080:
            add("resolution_1080p", f"resolution: {label} (1080p+)", 0.3)
        elif height >= 720:
            add("resolution_720p", f"resolution: {label}", 0.0)
        else:
            add("low_resolution", f"low resolution: {label} (<720p)", -0.7)
    if resolution.get("misleading_claim"):
        shown = resolution.get("label") or f"{height}p"
        add(
            "misleading_resolution",
            f"title claims {resolution.get('claimed')} but metadata reports {shown}",
            -0.7,
        )
    remaining_flag_penalty = 2.0
    for flag in quality["flag_details"]:
        if flag["code"] == "misleading_resolution":
            continue
        if remaining_flag_penalty <= 0:
            break
        weight = -min(1.0, remaining_flag_penalty)
        remaining_flag_penalty = max(0.0, remaining_flag_penalty - 1.0)
        add(
            "low_value_title",
            f"low-value title flag ({flag['code']}): {flag['label']} — '{_snippet(flag.get('matched'), 40)}'; "
            "not raw footage, check frames before use",
            weight,
        )

    # --- Content-type demotion (factual/news/history queries) --------------
    is_news_event = bool(intent.kind == "event" or intent.domain == "news")
    if content["content_type"] == "commentary_analysis" and _intent_commentary_sensitive(intent):
        add(
            "commentary_source",
            "commentary/OSINT/analysis source; prefer raw news agency/archive footage",
            -0.6,
        )
    if (
        content["content_type"] == "kids_edutainment"
        and not content.get("wants_kids")
        and (intent is None or content.get("factual"))
    ):
        add(
            "kids_edutainment_source",
            "kids/edutainment/animation source; not raw factual/archive footage",
            -0.8,
        )

    # --- Official / verified / fan ----------------------------------------
    if verified:
        verified_weight = 1.0 if is_news_event else 0.9
        add("verified_channel", f"verified channel: {_snippet(channel_raw, 50)}", verified_weight)
    if official_name:
        weight = 0.4 if verified else 0.8
        detail = f"official channel match: {official_name}"
        if channel_raw and _snippet(channel_raw, 50).lower() != official_name.lower():
            detail += f" (channel '{_snippet(channel_raw, 50)}')"
        add("official_channel", detail, weight)
    if archive:
        if is_news_event:
            archive_weight = 0.6 if verified else 0.4
        else:
            archive_weight = 0.8 if verified else 0.6
        add(
            "archive_institution_channel",
            f"known archive/institution channel: {archive}"
            + (" (verified)" if verified else " (not marked verified by yt-dlp)"),
            archive_weight,
        )
    elif agency:
        if is_news_event:
            agency_weight = 0.5 if verified else 0.3
        else:
            agency_weight = 0.45 if verified else 0.3
        add(
            "news_agency_channel",
            f"known news agency/outlet channel: {agency}"
            + (" (verified)" if verified else " (not marked verified by yt-dlp)"),
            agency_weight,
        )
    if intent.domain == "product_tech":
        if not official_name and not channel_fan:
            brand = _brand_channel_name(channel_raw)
            if brand:
                add("official_brand_channel", f"official company/brand channel: {brand}", 1.6)
            elif _channel_looks_like_news(channel_raw):
                add(
                    "third_party_news_channel",
                    f"third-party news/blog channel '{_snippet(channel_raw, 50)}'; "
                    "prefer official company/brand channel for product/tech footage",
                    -0.5,
                )
    if channel_fan or title_fan:
        if not (verified and official_name):
            if channel_fan:
                label = f"fan/clip upload markers in channel '{_snippet(channel_raw, 50)}'"
            else:
                label = f"fan/clip upload markers in title ('{title_fan}')"
            add("fan_upload", label, -1.6)

    # Sort signals by strength, keeping insertion order for ties
    indexed = list(enumerate(signals))
    indexed.sort(key=lambda pair: (-abs(pair[1]["weight"]), pair[0]))
    ordered = [signal for _, signal in indexed]
    score = round(sum(signal["weight"] for signal in ordered), 3)
    return {"confidence": finalize_confidence(score, ordered), "score": score, "signals": ordered}


def score_candidate(candidate: dict, intent: Intent) -> float:
    """Compatibility helper: return the raw additive verification score."""
    return verify_candidate(candidate, intent)["score"]


# --------------------------------------------------------------------------
# Dedupe
# --------------------------------------------------------------------------

def candidate_keys(candidate: dict) -> list[str]:
    """Dedupe keys for a candidate: video id (or URL) and normalised title."""
    keys: list[str] = []
    video_id = str(candidate.get("id") or "").strip()
    if video_id:
        keys.append(video_id)
    elif candidate.get("url"):
        keys.append(str(candidate["url"]))
    norm_title = normalize_title(candidate.get("title") or "")
    if norm_title:
        keys.append("title:" + norm_title)
    return keys


def dedupe_candidates(candidates: Iterable[dict], seen: Optional[set[str]] = None, limit: Optional[int] = None) -> list[dict]:
    """Drop candidates whose video id or normalised title was already seen."""
    seen = seen if seen is not None else set()
    out: list[dict] = []
    for candidate in candidates:
        keys = candidate_keys(candidate)
        if not keys:
            continue
        if any(key in seen for key in keys):
            continue
        seen.update(keys)
        out.append(candidate)
        if limit is not None and len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# Deep mode: chapters and subtitles via yt-dlp (metadata only)
# --------------------------------------------------------------------------

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_youtube_id(value: Any) -> Optional[str]:
    """Return the 11-character YouTube id from a URL or raw id, else None."""
    text = str(value or "").strip()
    if _YOUTUBE_ID_RE.match(text):
        return text
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host.endswith("youtu.be"):
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if _YOUTUBE_ID_RE.match(candidate) else None
    if "youtube" in host or "youtube-nocookie" in host:
        query = urllib.parse.parse_qs(parsed.query)
        for key in ("v",):
            values = query.get(key) or []
            if values and _YOUTUBE_ID_RE.match(values[0]):
                return values[0]
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            return parts[1] if _YOUTUBE_ID_RE.match(parts[1]) else None
    return None


def default_cache_dir() -> Path:
    """Cache directory for deep evidence (per-video JSON)."""
    override = os.environ.get("SOURCE_ANYTHING_CACHE")
    if override:
        return Path(override).expanduser() / "verify"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "source-anything" / "verify"


def _parse_resolution_from_info(info: dict) -> tuple[Optional[int], Optional[int], Optional[str], Optional[float]]:
    width = _positive_int(info.get("width"))
    height = _positive_int(info.get("height"))
    thumbnails: list[str] = []
    raw_thumb = info.get("thumbnail")
    if isinstance(raw_thumb, str) and raw_thumb.strip():
        thumbnails.append(raw_thumb.strip())
    for item in info.get("thumbnails") or []:
        if isinstance(item, dict):
            url = item.get("url")
            if isinstance(url, str) and url.strip() and url.strip() not in thumbnails:
                thumbnails.append(url.strip())
    best_format: Optional[tuple[int, Optional[int], Optional[float]]] = None
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        if str(fmt.get("vcodec") or "").lower() == "none":
            continue
        fmt_height = _positive_int(fmt.get("height"))
        if not fmt_height:
            continue
        fmt_width = _positive_int(fmt.get("width"))
        fmt_bitrate = None
        for key in ("tbr", "vbr", "abr"):
            value = _to_float(fmt.get(key))
            if value and value > 0:
                fmt_bitrate = round(value, 1)
                break
        if best_format is None or fmt_height > best_format[0]:
            best_format = (fmt_height, fmt_width, fmt_bitrate)
    bitrate = None
    for key in ("tbr", "vbr", "abr"):
        value = _to_float(info.get(key))
        if value and value > 0:
            bitrate = round(value, 1)
            break
    if best_format and (height is None or best_format[0] > height):
        height = best_format[0]
        width = best_format[1]
        if bitrate is None:
            bitrate = best_format[2]
    return width, height, (thumbnails[-1] if thumbnails else None), bitrate


def probe_video_resolution(
    target: Any,
    ytdlp: Optional[str] = None,
    *,
    timeout: int = 20,
    cache_dir: Optional[Any] = None,
) -> dict:
    """Bounded metadata-only resolution probe for one candidate.

    Runs ``yt-dlp --skip-download --dump-json`` (never downloads the media),
    reads width/height, thumbnail, bitrate, a bounded description and richer
    classification metadata (channel, uploader_id, categories, tags,
    channel_is_verified), caches successes per video id and returns
    ``{"ok", "width", "height", "thumbnail", ...}``. Failures never raise.
    """
    base: dict = {
        "ok": False,
        "width": None,
        "height": None,
        "thumbnail": None,
        "bitrate_kbps": None,
        "filesize_bytes": None,
        "description": None,
        "channel": None,
        "uploader_id": None,
        "categories": [],
        "tags": [],
        "channel_is_verified": False,
        "resolution_source": "yt-dlp metadata probe",
        "cached": False,
        "error": None,
    }
    raw_target = str(target or "").strip()
    if not raw_target:
        base["error"] = "missing candidate URL"
        return base
    video_id = extract_youtube_id(raw_target)
    if video_id:
        url = f"https://www.youtube.com/watch?v={video_id}"
        cache_key = video_id
    else:
        url = raw_target
        cache_key = hashlib.sha1(raw_target.encode("utf-8")).hexdigest()[:16]
    cache_root = Path(cache_dir).expanduser() if cache_dir else default_cache_dir()
    cache_file = cache_root / f"probe-{cache_key}.json"
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
        evidence = payload.get("evidence") if isinstance(payload, dict) else None
        if (
            isinstance(payload, dict)
            and payload.get("version") == PROBE_CACHE_VERSION
            and isinstance(evidence, dict)
            and evidence.get("ok")
        ):
            restored = dict(base)
            for key in (
                "width", "height", "thumbnail", "bitrate_kbps", "filesize_bytes",
                "description", "channel", "uploader_id", "categories", "tags",
                "channel_is_verified", "resolution_source",
            ):
                if key in evidence:
                    restored[key] = evidence.get(key)
            restored["ok"] = True
            restored["cached"] = True
            return restored
    except (OSError, ValueError):
        pass
    if not ytdlp:
        base["error"] = "yt-dlp is not available"
        return base
    command = [
        ytdlp,
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        "--dump-json",
        "--",
        url,
    ]
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired:
        base["error"] = f"yt-dlp metadata probe timed out after {timeout}s"
        return base
    except FileNotFoundError:
        base["error"] = "yt-dlp executable not found"
        return base
    except Exception as exc:  # noqa: BLE001
        base["error"] = str(exc)[:200]
        return base
    info: Optional[dict] = None
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            info = parsed
    if info is None:
        detail = _last_error_line(proc.stderr) or f"yt-dlp exited with code {proc.returncode}"
        base["error"] = detail[:240]
        return base
    width, height, thumbnail, bitrate_kbps = _parse_resolution_from_info(info)
    filesize_bytes = None
    for key in ("filesize_approx", "filesize"):
        raw_size = _to_float(info.get(key))
        if raw_size and raw_size > 0:
            filesize_bytes = int(round(raw_size))
            break
    description = _snippet(info.get("description"), 1200) or None
    channel = _snippet(info.get("channel") or info.get("uploader"), 200) or None
    uploader_id = _snippet(info.get("uploader_id") or info.get("channel_id"), 120) or None
    raw_categories = info.get("categories") or []
    raw_tags = info.get("tags") or []
    categories = [
        str(item)[:60] for item in raw_categories[:12]
        if isinstance(item, str) and item.strip()
    ] if isinstance(raw_categories, (list, tuple)) else []
    tags = [
        str(item)[:60] for item in raw_tags[:25]
        if isinstance(item, str) and item.strip()
    ] if isinstance(raw_tags, (list, tuple)) else []
    channel_is_verified = bool(info.get("channel_is_verified"))
    result = dict(base)
    result.update({
        "ok": True,
        "width": width,
        "height": height,
        "thumbnail": thumbnail,
        "bitrate_kbps": bitrate_kbps,
        "filesize_bytes": filesize_bytes,
        "description": description,
        "channel": channel,
        "uploader_id": uploader_id,
        "categories": categories,
        "tags": tags,
        "channel_is_verified": channel_is_verified,
        "resolution_source": "yt-dlp metadata probe",
    })
    evidence = {
        "ok": True,
        "width": width,
        "height": height,
        "thumbnail": thumbnail,
        "bitrate_kbps": bitrate_kbps,
        "filesize_bytes": filesize_bytes,
        "description": description,
        "channel": channel,
        "uploader_id": uploader_id,
        "categories": categories,
        "tags": tags,
        "channel_is_verified": channel_is_verified,
        "resolution_source": "yt-dlp metadata probe",
        "fetched_at": _utc_now(),
    }
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": PROBE_CACHE_VERSION, "key": cache_key, "evidence": evidence}
        fd, tmp_name = tempfile.mkstemp(prefix=".probe-", suffix=".tmp", dir=str(cache_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
            os.replace(tmp_name, cache_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except OSError:
        pass
    return result


def _parse_vtt_timestamp(value: str) -> Optional[float]:
    match = re.search(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})", value or "")
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    millis = int(match.group(4).ljust(3, "0")[:3])
    return round(hours * 3600 + minutes * 60 + seconds + millis / 1000.0, 3)


_TAG_RE = re.compile(r"<[^>]+>")


def parse_vtt(text: str, max_cues: int = MAX_CUES) -> list[dict]:
    """Parse WebVTT/SRT captions into cues; drops rolling duplicate lines."""
    cues: list[dict] = []
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index].strip()
        if "-->" in line:
            parts = line.split("-->", 1)
            start = _parse_vtt_timestamp(parts[0])
            end = _parse_vtt_timestamp(parts[1]) if len(parts) > 1 else None
            index += 1
            text_lines: list[str] = []
            while index < total and lines[index].strip():
                text_lines.append(lines[index].strip())
                index += 1
            body = " ".join(text_lines)
            if "<" in body:
                body = _TAG_RE.sub("", body)
            if "&" in body:
                body = html.unescape(body)
            body = re.sub(r"\s+", " ", body).strip()
            if body and start is not None:
                end_value = end if end is not None else start
                if cues and cues[-1]["text"] == body:
                    cues[-1]["end"] = max(cues[-1]["end"], end_value)
                else:
                    cues.append({"start": start, "end": end_value, "text": body[:500]})
                    if len(cues) >= max_cues:
                        break
            continue
        index += 1
    return cues


def _last_error_line(stderr: str) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _subtitle_kind(lang: str, manual_keys: list[str], auto_keys: list[str]) -> str:
    if not lang:
        return "unknown"
    for key in manual_keys:
        if key == lang:
            return "manual"
        if key.startswith(lang + "-"):
            rest = key[len(lang) + 1:]
            if not re.match(r"^[A-Z]{2}(-|$)", rest):
                return "manual"
    for key in auto_keys:
        if key == lang or key.startswith(lang + "-") or key == "en-orig":
            return "auto"
    if lang == "en-orig" and any(key.startswith("en") for key in auto_keys):
        return "auto"
    return "unknown"


def _read_cache(cache_file: Path, video_id: str) -> Optional[dict]:
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != DEEP_CACHE_VERSION:
        return None
    evidence = payload.get("evidence")
    if not isinstance(evidence, dict) or evidence.get("video_id") != video_id or not evidence.get("ok"):
        return None
    return evidence


def _write_cache(cache_file: Path, evidence: dict) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": DEEP_CACHE_VERSION,
            "video_id": evidence.get("video_id"),
            "cached_at": _utc_now(),
            "evidence": evidence,
        }
        fd, tmp_name = tempfile.mkstemp(prefix=".verify-", suffix=".tmp", dir=str(cache_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
            os.replace(tmp_name, cache_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        pass


def fetch_video_evidence(
    target: Any,
    ytdlp: Optional[str] = None,
    *,
    timeout: int = 45,
    cache_dir: Optional[Any] = None,
    langs: str = "en,en-US,en-GB,en-orig",
) -> dict:
    """Fetch chapters + captions metadata for one YouTube video, never the video.

    Uses one metadata-only yt-dlp call (--skip-download --write-info-json
    --write-subs --write-auto-subs) inside a temporary directory with a
    bounded timeout. Successful results are cached per video id.
    """
    video_id = extract_youtube_id(target)
    base: dict = {
        "ok": False,
        "video_id": video_id,
        "cached": False,
        "error": None,
        "notes": [],
    }
    if not video_id:
        base["error"] = "not a YouTube video URL or id"
        return base
    cache_root = Path(cache_dir).expanduser() if cache_dir else default_cache_dir()
    cache_file = cache_root / f"{video_id}.json"
    cached = _read_cache(cache_file, video_id)
    if cached is not None:
        restored = dict(cached)
        restored["cached"] = True
        return restored
    if not ytdlp:
        base["error"] = "yt-dlp is not available"
        return base
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with tempfile.TemporaryDirectory(prefix="sa-verify-") as tmp:
            command = [
                ytdlp,
                "--skip-download",
                "--no-warnings",
                "--no-playlist",
                "--ignore-errors",
                "--write-info-json",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                langs,
                "--sub-format",
                "vtt",
                "-o",
                os.path.join(tmp, "%(id)s.%(ext)s"),
                "--",
                url,
            ]
            try:
                proc = subprocess.run(
                    command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
                )
            except subprocess.TimeoutExpired:
                base["error"] = f"yt-dlp timed out after {timeout}s"
                return base
            except FileNotFoundError:
                base["error"] = "yt-dlp executable not found"
                return base
            except Exception as exc:  # noqa: BLE001
                base["error"] = str(exc)[:200]
                return base

            tmp_path = Path(tmp)
            info_path: Optional[Path] = tmp_path / f"{video_id}.info.json"
            if not info_path.exists():
                found_infos = sorted(tmp_path.glob("*.info.json"))
                info_path = found_infos[0] if found_infos else None
            notes: list[str] = []
            info: Optional[dict] = None
            if info_path is not None and info_path.exists():
                try:
                    info = json.loads(info_path.read_text(encoding="utf-8", errors="replace"))
                except (OSError, ValueError) as exc:
                    notes.append(f"could not read video metadata: {exc}")
            if not isinstance(info, dict):
                detail = _last_error_line(proc.stderr) or f"yt-dlp exited with code {proc.returncode}"
                base["error"] = detail[:240]
                base["notes"] = notes
                return base
            if proc.returncode != 0:
                detail = _last_error_line(proc.stderr)
                if detail:
                    notes.append("yt-dlp reported: " + detail[:160])

            chapters: list[dict] = []
            for chapter in info.get("chapters") or []:
                if not isinstance(chapter, dict):
                    continue
                start = _to_float(chapter.get("start_time"))
                end = _to_float(chapter.get("end_time"))
                title = _snippet(chapter.get("title"), 200)
                if start is None or not title:
                    continue
                chapters.append({
                    "title": title,
                    "start": round(start, 3),
                    "end": round(end, 3) if end is not None else None,
                })
            chapters.sort(key=lambda item: item["start"])

            manual_keys = [str(key) for key in (info.get("subtitles") or {}).keys()]
            auto_keys = [str(key) for key in (info.get("automatic_captions") or {}).keys()]
            subtitle_files = sorted(
                list(tmp_path.glob(f"{video_id}.*.vtt")) + list(tmp_path.glob(f"{video_id}.*.srt"))
            )
            best: Optional[tuple[tuple, Path, str, str]] = None
            for path in subtitle_files:
                parts = path.name.split(".")
                lang = parts[1] if len(parts) >= 3 else ""
                kind = _subtitle_kind(lang, manual_keys, auto_keys)
                rank = (
                    0 if kind == "manual" else 1 if kind == "auto" else 2,
                    0 if lang == "en" else 1 if lang in ("en-US", "en-GB") else 2 if lang.startswith("en") else 3,
                    path.name,
                )
                if best is None or rank < best[0]:
                    best = (rank, path, lang, kind)
            transcript: Optional[dict] = None
            if best is not None:
                _, path, lang, kind = best
                try:
                    with path.open("r", encoding="utf-8", errors="replace") as handle:
                        caption_text = handle.read(MAX_SUB_BYTES)
                    cues = parse_vtt(caption_text)
                    if cues:
                        transcript = {"language": lang or "en", "kind": kind, "cues": cues}
                except OSError as exc:
                    notes.append(f"could not read subtitles: {exc}")
            if not chapters and transcript is None:
                notes.append("no chapters or subtitles available")

            evidence = {
                "ok": True,
                "video_id": video_id,
                "cached": False,
                "fetched_at": _utc_now(),
                "title": _snippet(info.get("title"), 300),
                "channel": _snippet(info.get("channel") or info.get("uploader"), 200),
                "uploader_id": _snippet(info.get("uploader_id") or info.get("channel_id"), 120),
                "channel_is_verified": bool(info.get("channel_is_verified")),
                "duration": _to_float(info.get("duration")),
                "upload_date": str(info.get("upload_date") or ""),
                "description": _snippet(info.get("description"), 4000),
                "categories": [
                    str(cat)[:60] for cat in (info.get("categories") or [])[:12]
                    if isinstance(cat, str) and cat.strip()
                ],
                "tags": [str(tag)[:60] for tag in (info.get("tags") or [])[:25] if isinstance(tag, str)],
                "chapters": chapters,
                "transcript": transcript,
                "subtitle_languages": {
                    "manual": manual_keys[:6],
                    "auto": [key for key in auto_keys if key.startswith("en")][:6],
                },
                "notes": notes,
                "error": None,
            }
            _write_cache(cache_file, evidence)
            return evidence
    except Exception as exc:  # noqa: BLE001
        base["error"] = str(exc)[:200]
        return base


def _compile_terms(terms: Any) -> list[list[str]]:
    if terms is None:
        return []
    if isinstance(terms, str):
        raw_terms: Iterable[Any] = [terms]
    else:
        raw_terms = terms
    compiled: list[list[str]] = []
    for term in raw_terms:
        if isinstance(term, (list, tuple)):
            raw = " ".join(str(part) for part in term)
        else:
            raw = str(term or "")
        seq = _sing_phrase(raw)
        if seq and seq not in compiled:
            compiled.append(seq)
    return compiled


_GENERIC_MATCH_FILLER = {
    "archive", "archival", "archives", "footage", "video", "videos", "clip", "clips",
    "film", "films", "movie", "full", "highlights", "broll",
}


def _scan_deep_commentary(evidence: dict, max_cues: int = 200) -> list[dict]:
    """Bounded scan of chapter titles/subtitle cues for first-person/opinion wording."""
    strong_hit: Optional[tuple[str, str]] = None
    opinion_hits: list[tuple[str, str]] = []
    for chapter in (evidence.get("chapters") or [])[:30]:
        text = _snippet(chapter.get("title"), 200)
        if not text or is_generic_chapter_title(text):
            continue
        match = _DEEP_STRONG_COMMENTARY_RE.search(text)
        if match:
            strong_hit = (match.group(0), "chapter")
            break
        if _DEEP_OPINION_RE.search(text):
            opinion_hits.append((_DEEP_OPINION_RE.search(text).group(0), "chapter"))
    if strong_hit is None:
        transcript = evidence.get("transcript") or {}
        for cue in (transcript.get("cues") or [])[:max_cues]:
            text = _snippet(cue.get("text"), 320)
            if not text:
                continue
            match = _DEEP_STRONG_COMMENTARY_RE.search(text)
            if match:
                strong_hit = (match.group(0), "transcript")
                break
            opinion_match = _DEEP_OPINION_RE.search(text)
            if opinion_match and len(opinion_hits) < 2:
                opinion_hits.append((opinion_match.group(0), "transcript"))
    flags: list[dict] = []
    if strong_hit:
        flags.append({
            "code": "deep_commentary",
            "label": "first-person commentary wording in chapters/subtitles, not raw footage",
            "matched": strong_hit[0],
            "where": strong_hit[1],
        })
    elif len(opinion_hits) >= 2:
        flags.append({
            "code": "deep_commentary",
            "label": "repeated first-person/opinion wording in chapters/subtitles, not raw footage",
            "matched": opinion_hits[0][0],
            "where": opinion_hits[0][1],
        })
    return flags


def match_evidence(
    evidence: dict,
    query_terms: Any,
    *,
    max_matches: int = 5,
    subject_terms: Any = None,
) -> dict:
    """Find chapter titles and subtitle cues that mention any query term.

    Generic chapter labels (Introduction, Intro, Welcome, Conclusion, Outro,
    Recap...) are ignored, as are matches that only hit filler words such as
    "archive" or "footage". ``subject_terms`` is accepted for callers that
    pass subject evidence; chapters still need a substantive query-term hit.
    """
    terms = _compile_terms(query_terms)
    result = {"matches": [], "matched_terms": [], "chapter_hits": 0, "transcript_hits": 0}
    if not terms:
        return result
    substantive_terms = [
        term for term in terms
        if not (set(term) <= (GENERIC_CHAPTER_WORDS | _GENERIC_MATCH_FILLER))
    ]
    chapters = evidence.get("chapters") or []
    transcript = evidence.get("transcript") or {}
    cues = transcript.get("cues") or []
    found: list[dict] = []
    matched_terms: set[str] = set()

    for chapter in chapters:
        text = str(chapter.get("title") or "")
        if is_generic_chapter_title(text):
            continue
        text_s = _sing_seq(text_tokens(text))
        hits = [term for term in substantive_terms if _seq_in(term, text_s)]
        if not hits:
            continue
        result["chapter_hits"] += 1
        for hit in hits:
            matched_terms.add(" ".join(hit))
        found.append({
            "source": "chapter",
            "start": float(chapter.get("start") or 0.0),
            "end": _to_float(chapter.get("end")),
            "text": _snippet(text, 160),
            "terms": [" ".join(hit) for hit in hits],
            "score": round(min(0.9, 0.7 + 0.05 * len(hits)), 2),
        })

    segments: list[dict] = []
    for index, cue in enumerate(cues):
        text = str(cue.get("text") or "")
        text_s = _sing_seq(text_tokens(text))
        hits = [term for term in terms if _seq_in(term, text_s)]
        if not hits:
            continue
        start = float(cue.get("start") or 0.0)
        end = float(cue.get("end") if cue.get("end") is not None else start)
        hit_labels = {" ".join(hit) for hit in hits}
        if segments and segments[-1]["_last"] == index - 1 and start - segments[-1]["end"] <= 2.0:
            segment = segments[-1]
            segment["_last"] = index
            segment["end"] = max(segment["end"], end)
            segment["terms"].update(hit_labels)
            if segment["parts"] and text.startswith(segment["parts"][-1]):
                segment["parts"][-1] = text
            else:
                segment["parts"].append(text)
        else:
            segments.append({
                "_last": index,
                "start": start,
                "end": end,
                "terms": set(hit_labels),
                "parts": [text],
            })
            if len(segments) >= 60:
                break
    result["transcript_hits"] = len(segments)
    for segment in segments:
        for term in segment["terms"]:
            matched_terms.add(term)
        found.append({
            "source": "transcript",
            "start": round(segment["start"], 3),
            "end": round(segment["end"], 3),
            "text": _snippet(" ".join(segment["parts"]), 160),
            "terms": sorted(segment["terms"]),
            "score": round(min(0.95, 0.6 + 0.1 * len(segment["terms"])), 2),
        })

    found.sort(key=lambda item: (-item["score"], item["start"]))
    result["matches"] = found[:max_matches]
    result["matched_terms"] = sorted(matched_terms)
    return result


def _years_in_evidence(evidence: dict) -> set[int]:
    years: set[int] = set()
    parts = [str(evidence.get("description") or "")]
    parts.extend(str(chapter.get("title") or "") for chapter in (evidence.get("chapters") or []))
    transcript = evidence.get("transcript") or {}
    parts.extend(str(cue.get("text") or "") for cue in (transcript.get("cues") or []))
    for part in parts:
        years |= _years_in(part)
    upload_date = str(evidence.get("upload_date") or "")
    if len(upload_date) >= 4 and upload_date[:4].isdigit():
        years.add(int(upload_date[:4]))
    return years


def lookup_video_moments(
    target: Any,
    query_terms: Any,
    ytdlp: Optional[str] = None,
    *,
    subject_terms: Any = None,
    years: Optional[Iterable[int]] = None,
    timeout: int = 45,
    cache_dir: Optional[Any] = None,
    max_matches: int = 5,
    langs: str = "en,en-US,en-GB,en-orig",
) -> dict:
    """Deep lookup: chapters + captions for one YouTube video, matched to terms.

    Returns a compact, JSON-friendly dict. Never raises for network/yt-dlp
    failures: errors come back as {"ok": False, "status": "error", ...}.
    """
    evidence = fetch_video_evidence(target, ytdlp, timeout=timeout, cache_dir=cache_dir, langs=langs)
    if not evidence.get("ok"):
        return {
            "ok": False,
            "video_id": evidence.get("video_id"),
            "cached": bool(evidence.get("cached")),
            "status": "error",
            "error": evidence.get("error") or "deep lookup failed",
            "notes": list(evidence.get("notes") or []),
            "available": False,
            "chapters_count": 0,
            "transcript": None,
            "matches": [],
            "subject_mentioned": False,
            "subject_matches": [],
            "year_confirmed": False,
            "upload_date": None,
            "low_value_flags": [],
        }
    chapters = evidence.get("chapters") or []
    transcript = evidence.get("transcript") or None
    cues = (transcript or {}).get("cues") or []
    available = bool(chapters or cues)
    query_result = match_evidence(evidence, query_terms, max_matches=max_matches, subject_terms=subject_terms)
    subject_result = match_evidence(evidence, subject_terms, max_matches=2) if subject_terms else {"matches": []}
    wanted_years = [int(year) for year in (years or []) if str(year).isdigit()]
    year_confirmed = bool(wanted_years) and all(year in _years_in_evidence(evidence) for year in wanted_years)
    notes = list(evidence.get("notes") or [])
    if not available and "no chapters or subtitles available" not in notes:
        notes.append("no chapters or subtitles available")
    return {
        "ok": True,
        "video_id": evidence.get("video_id"),
        "cached": bool(evidence.get("cached")),
        "status": "ok" if available else "no_data",
        "error": None,
        "notes": notes,
        "available": available,
        "chapters_count": len(chapters),
        "transcript": {
            "language": transcript.get("language"),
            "kind": transcript.get("kind"),
            "cues": len(cues),
        } if transcript else None,
        "matches": query_result["matches"],
        "matched_terms": query_result["matched_terms"],
        "subject_mentioned": bool(subject_result.get("matches")),
        "subject_matches": subject_result.get("matches") or [],
        "year_confirmed": year_confirmed,
        "upload_date": evidence.get("upload_date"),
        "low_value_flags": _scan_deep_commentary(evidence),
    }


def query_terms_for_intent(intent: Intent) -> list[str]:
    """Terms deep mode searches for in chapters/subtitles for this angle."""
    if intent.angle_configured:
        terms = [intent.angle or ""] + list(intent.angle_query_terms)
    elif intent.kind in ("event", "generic") and intent.core_subject:
        terms = [intent.core_subject] + list(intent.soft_tokens) + [intent.subject]
    else:
        terms = [intent.subject]
    terms.extend(" ".join(seq) for seq in intent.alias_phrases)
    out: list[str] = []
    for term in terms:
        cleaned = re.sub(r"\s+", " ", str(term or "")).strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def subject_terms_for_intent(intent: Intent) -> list[str]:
    """Terms that confirm the subject is mentioned in chapters/subtitles."""
    terms: list[str] = []
    if intent.kind in ("event", "generic") and intent.core_subject:
        terms.append(intent.core_subject)
        if intent.subject and intent.subject != intent.core_subject:
            terms.append(intent.subject)
    elif intent.subject:
        terms.append(intent.subject)
    terms.extend(" ".join(seq) for seq in intent.alias_phrases)
    if intent.kind == "event":
        terms.extend(intent.soft_tokens)
    generic_skip = {"world", "final", "match", "season", "league", "cup", "highlight", "video"}
    for tok in intent.subject_tokens:
        if len(tok) >= 4 and tok.isalpha() and tok not in generic_skip and tok not in terms:
            terms.append(tok)
    deduped: list[str] = []
    for term in terms:
        if term and term not in deduped:
            deduped.append(term)
    return deduped


def apply_lookup(result: dict, intent: Intent, lookup: dict) -> dict:
    """Fold a lookup_video_moments() result into a verify_candidate() result."""
    signals = [dict(signal) for signal in (result.get("signals") or [])]
    updated = {
        "confidence": float(result.get("confidence") or 0.0),
        "score": float(result.get("score") or 0.0),
        "signals": signals,
        "deep_delta": 0.0,
    }
    if not lookup or not lookup.get("ok"):
        detail = _snippet((lookup or {}).get("error") or "unknown error", 120)
        signals.append({"code": "deep_unavailable", "label": f"deep check unavailable: {detail}", "weight": 0.0})
        return _resort(updated, result)
    if not lookup.get("available"):
        signals.append({
            "code": "deep_no_data",
            "label": "deep check found no chapters or subtitles",
            "weight": 0.0,
        })
        return _resort(updated, result)

    delta = 0.0
    matches = lookup.get("matches") or []
    chapter_matches = [match for match in matches if match.get("source") == "chapter"]
    transcript_matches = [match for match in matches if match.get("source") == "transcript"]
    if chapter_matches:
        match = chapter_matches[0]
        delta += 0.3
        signals.append({
            "code": "deep_chapter_match",
            "label": f"chapter match at {format_timestamp(match.get('start'))}: \"{_snippet(match.get('text'), 80)}\"",
            "weight": 0.3,
        })
    if transcript_matches:
        match = transcript_matches[0]
        delta += 0.45
        signals.append({
            "code": "deep_transcript_match",
            "label": f"transcript match at {format_timestamp(match.get('start'))}: \"{_snippet(match.get('text'), 80)}\"",
            "weight": 0.45,
        })
    if lookup.get("subject_mentioned"):
        delta += 0.4
        subject_match = (lookup.get("subject_matches") or [{}])[0]
        where = "chapter" if subject_match.get("source") == "chapter" else "transcript"
        signals.append({
            "code": "deep_subject_mention",
            "label": f"subject mentioned in {where} at {format_timestamp(subject_match.get('start'))}",
            "weight": 0.4,
        })
    if lookup.get("year_confirmed") and (intent.years or intent.seasons):
        delta += 0.25
        signals.append({
            "code": "deep_year_confirmed",
            "label": "requested year/season appears in metadata, chapters or transcript",
            "weight": 0.25,
        })
    if intent.angle_configured and not matches:
        # Absence of angle terms in chapters/captions is not contradictory
        # evidence (a correct trailer may have no chapters or captions): keep
        # the confidence neutral and only note the finding.
        signals.append({
            "code": "deep_no_match",
            "label": f"chapters/subtitles exist but never mention '{intent.angle}' terms (soft note, not a penalty)",
            "weight": 0.0,
        })
    low_value_flags = lookup.get("low_value_flags") or []
    trusted_codes = {"news_agency_channel", "archive_institution_channel", "official_channel"}
    trusted_source = any(signal.get("code") in trusted_codes for signal in signals)
    if low_value_flags and _intent_commentary_sensitive(intent) and not trusted_source:
        flag = low_value_flags[0] if isinstance(low_value_flags[0], dict) else {}
        matched = _snippet(flag.get("matched"), 40)
        label = str(flag.get("label") or "first-person/opinion commentary wording in chapters/subtitles")
        delta -= 0.8
        signals.append({
            "code": "deep_commentary",
            "label": f"{label}" + (f" — '{matched}'" if matched else ""),
            "weight": -0.8,
        })
    new_score = round(updated["score"] + delta, 3)
    updated["score"] = new_score
    updated["deep_delta"] = round(delta, 3)
    updated = _resort(updated, result)
    updated["confidence"] = finalize_confidence(new_score, updated["signals"])
    return updated


def _resort(updated: dict, original: dict) -> dict:
    previous = original.get("signals") or []
    order = {
        (signal.get("code"), signal.get("label")): index for index, signal in enumerate(previous)
    }
    indexed = list(enumerate(updated["signals"]))
    indexed.sort(
        key=lambda pair: (
            -abs(pair[1].get("weight") or 0.0),
            order.get((pair[1].get("code"), pair[1].get("label")), len(previous) + pair[0]),
        )
    )
    updated["signals"] = [signal for _, signal in indexed]
    return updated


def summarize_lookup(lookup: dict) -> dict:
    """Compact deep-check record attached to a candidate in find output."""
    return {
        "status": lookup.get("status") or ("error" if not lookup.get("ok") else "ok"),
        "video_id": lookup.get("video_id"),
        "cached": bool(lookup.get("cached")),
        "error": lookup.get("error"),
        "notes": list(lookup.get("notes") or []),
        "chapters": int(lookup.get("chapters_count") or 0),
        "transcript": lookup.get("transcript"),
        "matches": list(lookup.get("matches") or []),
        "subject_mentioned": bool(lookup.get("subject_mentioned")),
        "year_confirmed": bool(lookup.get("year_confirmed")),
        "low_value_flags": list(lookup.get("low_value_flags") or []),
    }

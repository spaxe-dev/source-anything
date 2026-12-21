#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Structured, cautious licence-signal analysis for Source Anything.

Records licence evidence as structured signals instead of bare strings:

- HTML: ``<link rel="license">``, ``<a rel="license">``, ``<meta name="license">``,
  JSON-LD ``license`` (media-level when attached to a ``VideoObject``/``MediaObject``
  node, page-level otherwise), and a low-confidence fallback for Creative Commons
  URLs in visible page text or plain links. Scripts, styles, ``<noscript>``/
  ``<template>`` blocks, comments and non-link attributes are ignored.
- yt-dlp metadata: normalizes Creative Commons / public-domain strings and flags
  generic "Standard YouTube License" text as the platform default ("not detected"),
  never as a reuse licence.
- Open-source API item metadata (Wikimedia, Openverse, Internet Archive, NASA).

Each signal records an SPDX-like identifier (only when unambiguous), scope,
confidence, source, reason, URL and raw text. Signals are evidence for the user to
check, not legal clearance. Nothing here blocks or gates a download: the user decides.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Optional

SCOPES = ("media-level", "page-level", "platform-metadata", "unknown")
CONFIDENCES = ("high", "medium", "low")

NO_SIGNAL_REASON = (
    "No licence signal detected; verify at the source page or with the rights holder. "
    "This is a recorded signal, not clearance."
)

_CC_VERSIONS = ("1.0", "2.0", "2.1", "2.5", "3.0", "4.0")
_CC_TOKENS = ("by", "nc", "sa", "nd")
_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
_CC_URL_IN_TEXT_RE = re.compile(
    r"(?:https?:)?//(?:www\.)?creativecommons\.org/(?:licenses|publicdomain)/[^\s\"'<>)\]},;]+",
    re.IGNORECASE,
)
_STANDARD_YOUTUBE_RE = re.compile(r"\bstandard\s+youtube\s+licen[cs]e\b", re.IGNORECASE)
_PUBLIC_DOMAIN_RE = re.compile(r"\bpublic\s+domain\b", re.IGNORECASE)

_TRACKER_MAX_SIGNALS = 12
_RAW_MAX_LEN = 300

_MEDIA_TYPE_HINTS = (
    "video",
    "movie",
    "clip",
    "mediaobject",
    "audio",
    "episode",
    "podcast",
    "broadcast",
    "trailer",
)
_PAGE_TYPE_HINTS = (
    "webpage",
    "website",
    "creativework",
    "article",
    "blogposting",
    "newsarticle",
    "collectionpage",
    "profilepage",
    "itempage",
    "searchresultspage",
    "aboutpage",
    "faqpage",
)

# --------------------------------------------------------------------------
# SPDX-like normalization
# --------------------------------------------------------------------------


def _cc_match_parts(code: str, version: Optional[str], version_note: Optional[str] = None) -> dict:
    """Build a normalization match dict from a canonical CC code and version."""
    if code == "cc0":
        result = {"spdx": "CC0-1.0", "version": "1.0", "label": "CC0 1.0", "display": "CC0-1.0"}
    elif code == "pdm":
        result = {
            "spdx": "PDM-1.0",
            "version": "1.0",
            "label": "Public Domain Mark 1.0",
            "display": "PDM-1.0",
        }
    else:
        parts = [part.upper() for part in code.split("-")]
        base = "CC-" + "-".join(parts)
        human = "CC " + "-".join(parts)
        if version:
            result = {
                "spdx": f"{base}-{version}",
                "version": version,
                "label": f"{human} {version}",
                "display": f"{base}-{version}",
            }
        else:
            result = {
                "spdx": base,
                "version": None,
                "label": f"{human} (version unspecified)",
                "display": f"{base} (version unspecified)",
            }
    if version_note:
        result["version_note"] = version_note
    return result


def _canonical_cc_code(tokens: list[str]) -> Optional[str]:
    """Return a canonical 'by[-nc][-sa][-nd]' code, or None for invalid tokens."""
    cleaned = [str(token).strip().lower() for token in tokens if str(token).strip()]
    if not cleaned or any(token not in _CC_TOKENS for token in cleaned) or "by" not in cleaned:
        return None
    ordered = ["by"] + [token for token in ("nc", "sa", "nd") if token in cleaned]
    return "-".join(ordered)


def _normalize_version(token: str) -> tuple[Optional[str], Optional[str]]:
    """Normalize a version token; return (version, note) with note for unknown versions."""
    token = str(token or "").strip().lower().lstrip("v")
    if not token:
        return None, None
    if "." not in token:
        if token in ("1", "2", "3", "4"):
            token = token + ".0"
        else:
            return None, f"version '{token}' is not a known Creative Commons version"
    if token in _CC_VERSIONS:
        return token, None
    return None, f"version '{token}' is not a known Creative Commons version"


def _parse_cc_url(url: Optional[str]) -> Optional[dict]:
    """Parse a Creative Commons licence URL into a normalization match, or None."""
    raw = html.unescape(str(url or "")).strip().strip("\"'<>()[] ")
    raw = raw.rstrip(".,;:")
    if not raw:
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    if not re.match(r"(?i)^https?://", raw):
        if re.match(r"(?i)^(?:www\.)?creativecommons\.org/", raw):
            raw = "https://" + raw
        else:
            return None
    try:
        parts = urllib.parse.urlsplit(raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if host not in ("creativecommons.org", "www.creativecommons.org"):
        return None
    path = urllib.parse.unquote(parts.path or "")
    segments = [segment for segment in re.split(r"/+", path) if segment]
    if not segments:
        return None
    head = segments[0].lower()
    if head == "licenses" and len(segments) >= 2:
        code = _canonical_cc_code(re.split(r"[-_\s]+", segments[1].lower()))
        if not code:
            return None
        version: Optional[str] = None
        version_note: Optional[str] = None
        if len(segments) >= 3:
            raw_version = segments[2].lower().strip()
            if re.fullmatch(r"v?\d+(?:\.\d+)?", raw_version):
                version, version_note = _normalize_version(raw_version)
        return _cc_match_parts(code, version, version_note)
    if head == "publicdomain" and len(segments) >= 2:
        kind = segments[1].lower()
        if kind == "zero":
            return _cc_match_parts("cc0", None)
        if kind == "mark":
            return _cc_match_parts("pdm", None)
    return None


def normalize_license_url(url: Optional[str]) -> Optional[dict]:
    """Normalize a Creative Commons licence URL to an SPDX-like identifier match.

    Returns a dict with ``spdx``, ``version``, ``label`` and ``display`` keys, or
    ``None`` when the URL is not a recognized Creative Commons licence URL.
    """
    return _parse_cc_url(url)


def _version_after(text: str, position: int) -> tuple[Optional[str], Optional[str]]:
    tail = text[position : position + 40]
    match = re.match(
        r"^[\s\-_]*,?\s*(?:(?:version|v\.?)\s*)?(\d+(?:\.\d+)?)(?![\d.])",
        tail,
    )
    if not match:
        return None, None
    return _normalize_version(match.group(1))


def normalize_license_text(text: Optional[str]) -> Optional[dict]:
    """Normalize free text (licence names, yt-dlp strings) to an SPDX-like match.

    Only returns an identifier when the text names a Creative Commons licence,
    CC0 or the Public Domain Mark. Ambiguous or unknown strings return ``None``.
    """
    if not text or not isinstance(text, str):
        return None
    cleaned = html.unescape(text)
    cleaned = _DASH_RE.sub("-", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None

    url_match = _CC_URL_IN_TEXT_RE.search(cleaned)
    if url_match:
        parsed = _parse_cc_url(url_match.group(0))
        if parsed:
            return parsed

    low = cleaned.lower()

    if re.search(r"\bcc[\s\-_]?0(?![\d])|\bcreative\s+commons\s+zero\b", low):
        return _cc_match_parts("cc0", None)

    if re.search(r"\bpublic\s+domain\s+mark(?:\s+1\.0)?\b|\bpdm(?:\s*1\.0)?\b", low):
        return _cc_match_parts("pdm", None)

    long_form = re.search(
        r"\bcreative\s+commons\s+attribution"
        r"(?P<extras>(?:[\s\-_]+(?:non[\s\-_]?commercial|share[\s\-_]?alike|no[\s\-_]?deriv(?:atives?|s)?))*)\b",
        low,
    )
    if long_form:
        extras = long_form.group("extras")
        tokens = ["by"]
        if re.search(r"non[\s\-_]?commercial", extras):
            tokens.append("nc")
        if re.search(r"share[\s\-_]?alike", extras):
            tokens.append("sa")
        if re.search(r"no[\s\-_]?deriv", extras):
            tokens.append("nd")
        code = _canonical_cc_code(tokens)
        if code:
            version, version_note = _version_after(low, long_form.end())
            return _cc_match_parts(code, version, version_note)

    short_form = re.search(r"\bcc\b[\s\-_:]*?(?P<code>by(?:[\s\-_]+(?:nc|sa|nd))*)\b", low)
    if short_form:
        code = _canonical_cc_code(re.split(r"[\s\-_]+", short_form.group("code")))
        if code:
            version, version_note = _version_after(low, short_form.end())
            return _cc_match_parts(code, version, version_note)

    commons_short = re.search(
        r"\bcreative\s+commons\s+(?P<code>by(?:[\s\-_]+(?:nc|sa|nd))*)\b"
        r"(?=[\s\-_]*(?:,?\s*(?:version|v\.?))?[\s\-_]*\d|[\s\-_]*licen[cs]e\b|[.,;)\]]|$)",
        low,
    )
    if commons_short:
        code = _canonical_cc_code(re.split(r"[\s\-_]+", commons_short.group("code")))
        if code:
            version, version_note = _version_after(low, commons_short.end())
            return _cc_match_parts(code, version, version_note)

    return None


def normalize_spdx(value: Optional[str]) -> Optional[str]:
    """Return the SPDX-like identifier for a licence URL or text, or None."""
    match = _parse_cc_url(value) or normalize_license_text(value)
    return match.get("spdx") if match else None


def is_standard_youtube_license(text: Optional[str]) -> bool:
    """True for generic platform-default YouTube licence wording."""
    return bool(text and _STANDARD_YOUTUBE_RE.search(_DASH_RE.sub("-", str(text))))


def is_public_domain_claim(text: Optional[str]) -> bool:
    """True for a bare 'public domain' claim (not the Public Domain Mark)."""
    return bool(text and _PUBLIC_DOMAIN_RE.search(str(text)))


def _display_for_spdx(spdx: Optional[str]) -> Optional[str]:
    if not spdx:
        return None
    base_ids = ("CC-BY", "CC-BY-SA", "CC-BY-NC", "CC-BY-ND", "CC-BY-NC-SA", "CC-BY-NC-ND")
    if spdx in base_ids:
        return f"{spdx} (version unspecified)"
    return spdx


def _version_from_spdx(spdx: Optional[str]) -> Optional[str]:
    if not spdx:
        return None
    match = re.search(r"-(\d+\.\d+)$", spdx)
    return match.group(1) if match else None


# --------------------------------------------------------------------------
# Signal records
# --------------------------------------------------------------------------


def _clean_reason(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _clean_raw(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return None
    if len(text) > _RAW_MAX_LEN:
        text = text[: _RAW_MAX_LEN - 1].rstrip() + "…"
    return text


def make_signal(
    *,
    spdx: Optional[str] = None,
    label: Optional[str] = None,
    version: Optional[str] = None,
    display: Optional[str] = None,
    scope: str = "unknown",
    confidence: str = "low",
    source: str = "none",
    reason: str = "",
    url: Optional[str] = None,
    raw: Optional[str] = None,
) -> dict:
    """Create a normalized signal record with validated scope/confidence."""
    if scope not in SCOPES:
        scope = "unknown"
    if confidence not in CONFIDENCES:
        confidence = "low"
    return {
        "spdx": spdx or None,
        "label": label or None,
        "version": version or None,
        "display": display or spdx or label or None,
        "scope": scope,
        "confidence": confidence,
        "source": source or "none",
        "reason": _clean_reason(reason),
        "url": url or None,
        "raw": _clean_raw(raw),
    }


def no_license_signal(
    *,
    source: str = "none",
    reason: str = NO_SIGNAL_REASON,
    scope: str = "unknown",
    confidence: str = "low",
) -> dict:
    """A signal record for the 'nothing detected' case."""
    return make_signal(
        spdx=None,
        label=None,
        scope=scope,
        confidence=confidence,
        source=source,
        reason=reason,
    )


def _has_evidence(signal: Optional[dict]) -> bool:
    if not signal:
        return False
    return bool(
        signal.get("spdx")
        or signal.get("label")
        or signal.get("url")
        or signal.get("source") not in (None, "", "none")
    )


def _same_signal(left: dict, right: dict) -> bool:
    for key in ("spdx", "scope", "confidence", "source"):
        if (left.get(key) or None) != (right.get(key) or None):
            return False
    left_url, right_url = left.get("url") or None, right.get("url") or None
    if left_url and right_url and left_url != right_url:
        return False
    return True


def merge_signals(*groups: Any) -> list[dict]:
    """Merge signal lists/dicts, dropping empty entries and duplicates."""
    merged: list[dict] = []
    for group in groups:
        if group is None:
            continue
        items = group if isinstance(group, (list, tuple)) else [group]
        for item in items:
            if not isinstance(item, dict) or not _has_evidence(item):
                continue
            if any(_same_signal(item, existing) for existing in merged):
                continue
            merged.append(item)
    return merged


def mark_embedded_player_caution(signal: dict) -> dict:
    """Copy a page-level signal, making clear it is not a licence for an embedded player."""
    copied = dict(signal)
    reason = str(copied.get("reason") or "")
    if "embedded player" not in reason.lower() and "embedded video" not in reason.lower():
        copied["reason"] = _clean_reason(
            reason
            + " Recorded as page-level evidence only; it is not a licence for the embedded player "
            "video (e.g. YouTube/Vimeo iframe)."
        )
    return copied


def entry_fields(signal: Optional[dict], extra_signals: Optional[list[dict]] = None) -> dict:
    """Map a primary signal (and optional secondary signals) to manifest fields."""
    if isinstance(signal, dict) and _has_evidence(signal):
        primary = signal
    elif isinstance(signal, dict) and signal.get("reason"):
        primary = no_license_signal(
            source=signal.get("source") or "none",
            reason=signal["reason"],
            scope=signal.get("scope") or "unknown",
            confidence=signal.get("confidence") or "low",
        )
    else:
        primary = no_license_signal()
    listed: list[dict] = []
    if _has_evidence(primary):
        listed.append(primary)
    for extra in extra_signals or []:
        if not isinstance(extra, dict) or not _has_evidence(extra):
            continue
        if any(_same_signal(extra, existing) for existing in listed):
            continue
        listed.append(extra)
    return {
        "license_spdx": primary.get("spdx"),
        "license_label": primary.get("label"),
        "license_display": primary.get("display") or _display_for_spdx(primary.get("spdx")),
        "license_scope": primary.get("scope") or "unknown",
        "license_confidence": primary.get("confidence") or "low",
        "license_source": primary.get("source") or "none",
        "license_reason": primary.get("reason") or NO_SIGNAL_REASON,
        "license_signals": listed,
    }


def signal_from_entry(entry: dict) -> dict:
    """Reconstruct the primary signal from a manifest entry's structured fields."""
    spdx = entry.get("license_spdx")
    label = entry.get("license_label")
    display = entry.get("license_display") or _display_for_spdx(spdx) or label
    source = entry.get("license_source") or "none"
    return make_signal(
        spdx=spdx,
        label=label,
        version=_version_from_spdx(spdx),
        display=display,
        scope=entry.get("license_scope") or "unknown",
        confidence=entry.get("license_confidence") or "low",
        source=source,
        reason=entry.get("license_reason") or NO_SIGNAL_REASON,
        url=entry.get("license_url"),
        raw=None,
    )


def secondary_signals_for_entry(entry: dict) -> list[dict]:
    """Return recorded `license_signals` that differ from the entry's primary signal."""
    listed = entry.get("license_signals")
    if not isinstance(listed, list):
        return []
    primary = signal_from_entry(entry)
    secondary = [
        item
        for item in listed
        if isinstance(item, dict) and _has_evidence(item) and not _same_signal(item, primary)
    ]
    return secondary


def describe_signal(signal: dict) -> str:
    """One-line human summary: normalized identifier, scope and confidence."""
    spdx = signal.get("spdx")
    label = signal.get("label")
    display = signal.get("display") or spdx
    if spdx:
        if label and label != display and "version unspecified" not in str(display).lower():
            head = f"{display} ({label})"
        else:
            head = str(display)
    else:
        head = str(label or "not detected")
    scope = signal.get("scope") or "unknown"
    confidence = signal.get("confidence") or "low"
    return f"{head} — scope: {scope}; confidence: {confidence}"


def _scope_caution(scope: str, embedded_player: bool = False) -> str:
    if scope == "media-level":
        return "Item-level metadata; still verify at the source, not legal clearance."
    if scope == "platform-metadata":
        return "Platform metadata only; verify at the source, not legal clearance."
    if scope == "page-level":
        text = (
            "Page-level signal only: it describes the page and is not proof that media "
            "embedded in it carries that licence."
        )
        if embedded_player:
            text += " This page embeds an external player (e.g. YouTube/Vimeo); do not treat the page signal as the embedded video's licence."
        return text
    return "Scope unclear; verify at the source, not legal clearance."


def _match_reason_suffix(match: Optional[dict], url: Optional[str], text: Optional[str]) -> str:
    if match:
        suffix = f" Normalized to {match.get('display') or match.get('spdx')}"
        if match.get("version_note"):
            suffix += f" ({match['version_note']})"
        if text and url:
            suffix += " from the recorded text/URL"
        elif url:
            suffix += " from the licence URL"
        elif text:
            suffix += " from the recorded text"
        return suffix + "."
    if url and "creativecommons.org" in url.lower():
        return " The Creative Commons URL was not recognized as a supported licence identifier."
    return ""


def _normalize_evidence(
    *,
    text: Optional[str] = None,
    url: Optional[str] = None,
) -> Optional[dict]:
    match = _parse_cc_url(url) if url else None
    if not match and text:
        match = normalize_license_text(text)
    if not match and text and url:
        # If the text was a URL-like string that failed URL parsing, try it too.
        if "creativecommons.org" in text.lower():
            match = _parse_cc_url(text)
    return match


def signal_from_evidence(
    *,
    text: Optional[str] = None,
    url: Optional[str] = None,
    scope: str = "unknown",
    confidence: str = "low",
    source: str = "none",
    reason: str = "",
    raw: Optional[str] = None,
    label: Optional[str] = None,
    embedded_player: bool = False,
) -> dict:
    """Build a signal from URL and/or text evidence with a cautious reason."""
    match = _normalize_evidence(text=text, url=url)
    base_reason = _clean_reason(reason)
    caution = _scope_caution(scope, embedded_player)
    if match:
        final_reason = " ".join(
            part
            for part in (
                base_reason,
                _match_reason_suffix(match, url, text).strip(),
                caution,
            )
            if part
        )
        return make_signal(
            spdx=match.get("spdx"),
            label=match.get("label"),
            version=match.get("version"),
            display=match.get("display"),
            scope=scope,
            confidence=confidence,
            source=source,
            reason=final_reason,
            url=url,
            raw=raw if raw is not None else (text or url),
        )

    extra = ""
    if not match and text and is_public_domain_claim(text):
        label = label or "Public domain (declared; verify)"
        extra = " The text declares public domain; that is a claim, not the Public Domain Mark 1.0 identifier."
    elif not match and url and "creativecommons.org" in url.lower():
        label = label or "Creative Commons licence (not normalized)"
        extra = _match_reason_suffix(None, url, None)
    elif not match:
        if text:
            label = label or re.sub(r"\s+", " ", text).strip()[:120]
        elif url:
            label = label or "Licence/terms link (not normalized)"
    final_reason = " ".join(
        part for part in (base_reason, (extra or _match_reason_suffix(None, url, text)).strip(), caution) if part
    )
    return make_signal(
        spdx=None,
        label=label,
        scope=scope,
        confidence=confidence,
        source=source,
        reason=final_reason,
        url=url,
        raw=raw if raw is not None else (text or url),
    )


# --------------------------------------------------------------------------
# yt-dlp metadata
# --------------------------------------------------------------------------


def _clean_ytdlp_string(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.upper() == "NA":
        return None
    return cleaned


def _standard_youtube_signal(raw: Optional[str], url: Optional[str], reason: str) -> dict:
    return make_signal(
        spdx=None,
        label="standard YouTube licence / not detected",
        display="standard YouTube licence / not detected",
        scope="platform-metadata",
        confidence="medium",
        source="yt-dlp",
        reason=reason,
        url=url,
        raw=raw,
    )


def from_ytdlp(info: Optional[dict]) -> dict:
    """Build a structured signal from yt-dlp info metadata.

    Creative Commons strings are normalized (e.g. YouTube's "Creative Commons
    Attribution license (reuse allowed)" becomes ``CC-BY`` with version
    unspecified). Generic "Standard YouTube License" text — and YouTube items
    whose yt-dlp metadata has no licence field, which means the platform default —
    is recorded as 'standard YouTube licence / not detected', never as a reuse
    licence.
    """
    info = info if isinstance(info, dict) else {}
    raw = _clean_ytdlp_string(info.get("license"))
    url = _clean_ytdlp_string(info.get("license_url"))
    extractor = str(info.get("extractor_key") or info.get("extractor") or "").lower()

    if raw is None and url is None:
        if extractor.startswith("youtube"):
            return _standard_youtube_signal(
                None,
                None,
                "yt-dlp YouTube metadata reports no licence field; YouTube's default is the "
                "standard YouTube licence — not a reuse licence. No Creative Commons licence was "
                "declared; the user is responsible for verifying permitted use.",
            )
        return no_license_signal(
            source="none",
            reason=(
                "No licence metadata in yt-dlp info; verify at the source page and with the "
                "rights holder. This is a recorded signal, not clearance."
            ),
        )

    if raw and is_standard_youtube_license(raw):
        return _standard_youtube_signal(
            raw,
            url,
            "yt-dlp reports a Standard YouTube licence — the platform default, not a reuse "
            "licence. No Creative Commons or other reuse licence was detected; the user is "
            "responsible for verifying permitted use.",
        )

    raw_match = normalize_license_text(raw) if raw else None
    url_match = _parse_cc_url(url) if url else None
    match = None
    conflict_note = ""
    if raw_match and url_match:
        raw_base = re.sub(r"-\d+\.\d+$", "", str(raw_match.get("spdx") or ""))
        url_base = re.sub(r"-\d+\.\d+$", "", str(url_match.get("spdx") or ""))
        if raw_base != url_base:
            match = raw_match
            conflict_note = (
                f" The license_url points to a different licence ({url_match.get('display')}); "
                "metadata conflicts — verify at the source."
            )
        else:
            match = url_match if url_match.get("version") else raw_match
    else:
        match = raw_match or url_match

    if match:
        reason = (
            "yt-dlp platform metadata declares "
            f"{match.get('display') or match.get('spdx')}. This field is platform/uploader "
            "metadata, not verified by Source Anything; check the source page."
            + conflict_note
        )
        return make_signal(
            spdx=match.get("spdx"),
            label=match.get("label"),
            version=match.get("version"),
            display=match.get("display"),
            scope="platform-metadata",
            confidence="low" if conflict_note else "medium",
            source="yt-dlp",
            reason=reason,
            url=url,
            raw=raw or url,
        )

    if raw and is_public_domain_claim(raw):
        return make_signal(
            spdx=None,
            label="Public domain (declared in platform metadata; verify)",
            scope="platform-metadata",
            confidence="low",
            source="yt-dlp",
            reason=(
                "yt-dlp metadata declares public domain, which is a claim rather than the Public "
                "Domain Mark 1.0 identifier; verify at the source."
                + conflict_note
            ),
            url=url,
            raw=raw,
        )

    if raw:
        reason = (
            f"yt-dlp licence string {raw[:160]!r} is not a recognized licence identifier; read it "
            "at the source. Recorded raw only — not a reuse licence determination, not clearance."
        )
    else:
        reason = (
            "yt-dlp metadata contains a licence URL that could not be normalized; open it and "
            "verify at the source. Not legal clearance."
        )
    return make_signal(
        spdx=None,
        label=None,
        scope="platform-metadata",
        confidence="low",
        source="yt-dlp",
        reason=reason + conflict_note,
        url=url,
        raw=raw or url,
    )


# --------------------------------------------------------------------------
# Open-source API metadata
# --------------------------------------------------------------------------

_OPEN_SOURCE_CONFIDENCE = {
    "wikimedia": "high",
    "openverse": "high",
    "archive": "medium",
    "nasa": "low",
}


def from_open_source(source: Optional[str], license_text: Optional[str], license_url: Optional[str]) -> dict:
    """Build a structured signal from a scout / open-archive result."""
    name = str(source or "open").lower()
    text = license_text.strip() if isinstance(license_text, str) and license_text.strip() else None
    url = license_url.strip() if isinstance(license_url, str) and license_url.strip() else None

    if name == "nasa":
        return make_signal(
            spdx=None,
            label="NASA media usage guidelines",
            scope="platform-metadata",
            confidence="low",
            source="open-source:nasa",
            reason=(
                "NASA's generic media usage guidelines are not an item-specific licence; check the "
                "item for third-party or contractor material. Recorded signal, not clearance."
            ),
            url=url,
            raw=text or url,
        )

    if text and text.lower().startswith("unknown") and not url:
        return no_license_signal(
            source="none",
            reason=(
                f"{name} result metadata did not declare a licence; open the source page and "
                "verify. Recorded signal, not clearance."
            ),
        )

    confidence = _OPEN_SOURCE_CONFIDENCE.get(name, "medium")
    reason = f"{name} item metadata"
    match = _normalize_evidence(text=text, url=url)
    if match:
        return make_signal(
            spdx=match.get("spdx"),
            label=match.get("label"),
            version=match.get("version"),
            display=match.get("display"),
            scope="media-level",
            confidence=confidence,
            source=f"open-source:{name}",
            reason=(
                f"{reason} declares {match.get('display') or match.get('spdx')}"
                + (
                    f" ({match['version_note']})"
                    if match.get("version_note")
                    else ""
                )
                + ". Recorded item metadata; verify on the source item page — not legal clearance."
            ),
            url=url,
            raw=text or url,
        )

    if text and is_public_domain_claim(text):
        return make_signal(
            spdx=None,
            label="Public domain (declared in source metadata; verify)",
            scope="media-level",
            confidence="low",
            source=f"open-source:{name}",
            reason=(
                f"{name} item metadata declares public domain; that is a declaration, not the "
                "Public Domain Mark 1.0 identifier. Check the source item page; not clearance."
            ),
            url=url,
            raw=text,
        )

    if text:
        return make_signal(
            spdx=None,
            label=text[:120],
            scope="media-level",
            confidence="low",
            source=f"open-source:{name}",
            reason=(
                f"{name} rights/licence text is free-form and could not be normalized to a known "
                "identifier; read the source item page. Recorded signal, not clearance."
            ),
            url=url,
            raw=text,
        )
    if url:
        return make_signal(
            spdx=None,
            label="Licence URL (not normalized)",
            scope="media-level",
            confidence="low",
            source=f"open-source:{name}",
            reason=(
                f"{name} item metadata has a licence URL that could not be normalized; open it "
                "and verify. Recorded signal, not clearance."
            ),
            url=url,
            raw=url,
        )
    return no_license_signal(
        source="none",
        reason=(
            f"{name} result metadata did not declare a licence; open the source page and verify. "
            "Recorded signal, not clearance."
        ),
    )


def from_loose(text: Optional[str], url: Optional[str]) -> Optional[dict]:
    """Build a low-confidence signal for caller-supplied legacy licence values."""
    text = text.strip() if isinstance(text, str) and text.strip() else None
    url = url.strip() if isinstance(url, str) and url.strip() else None
    if not text and not url:
        return None
    return signal_from_evidence(
        text=text,
        url=url,
        scope="unknown",
        confidence="low",
        source="caller",
        reason="Licence text/URL supplied without page or item context; scope unknown.",
    )


# --------------------------------------------------------------------------
# HTML analysis
# --------------------------------------------------------------------------

_SKIP_TEXT_TAGS = {
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "canvas",
    "math",
    "iframe",
    "object",
    "title",
}
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class _LicenseHTMLParser(HTMLParser):
    """Collect explicit licence markup and visible page text (ignoring scripts etc.)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base_href: Optional[str] = None
        self.evidence: list[dict] = []
        self.plain_anchors: list[dict] = []
        self.visible_runs: list[dict] = []
        self.jsonld_blocks: list[dict] = []
        self._order = 0
        self._skip_counts: dict[str, int] = {}
        self._element_stack: list[tuple[str, bool]] = []
        self._open_anchors: list[dict] = []
        self._jsonld_buf: Optional[list[str]] = None
        self._jsonld_order = 0

    def _next_order(self) -> int:
        self._order += 1
        return self._order

    def _in_skip(self) -> bool:
        return any(count > 0 for count in self._skip_counts.values())

    def _in_footer(self) -> bool:
        return any(is_footer for _, is_footer in self._element_stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        a = {key.lower(): (value or "") for key, value in attrs}
        was_skipped = self._in_skip()

        if tag == "base" and not was_skipped:
            if not self.base_href and a.get("href"):
                self.base_href = a["href"].strip()
            return
        if tag == "link" and not was_skipped:
            rel = a.get("rel", "").lower().split()
            href = (a.get("href") or "").strip()
            if "license" in rel and href:
                self.evidence.append(
                    {"kind": "link-rel-license", "href": href, "order": self._next_order()}
                )
            return
        if tag == "meta" and not was_skipped:
            for attr_name in ("name", "property", "itemprop"):
                if (a.get(attr_name) or "").strip().lower() == "license":
                    content = (a.get("content") or a.get("value") or "").strip()
                    if content:
                        self.evidence.append(
                            {
                                "kind": "meta-license",
                                "attr": attr_name,
                                "content": content,
                                "order": self._next_order(),
                            }
                        )
                    break
            return
        if tag == "a" and not was_skipped:
            self._open_anchors.append(
                {
                    "href": (a.get("href") or "").strip(),
                    "rel": a.get("rel", "").lower().split(),
                    "title": (a.get("title") or "").strip(),
                    "text_parts": [],
                    "order": self._next_order(),
                    "in_footer": self._in_footer(),
                }
            )
            return

        if tag in _SKIP_TEXT_TAGS and tag not in _VOID_TAGS:
            self._skip_counts[tag] = self._skip_counts.get(tag, 0) + 1
        if tag == "script" and not was_skipped:
            script_type = a.get("type", "").lower()
            if "ld+json" in script_type:
                self._jsonld_buf = []
                self._jsonld_order = self._next_order()
        if not was_skipped and tag not in _VOID_TAGS:
            role_tokens = a.get("role", "").lower().split()
            starts_footer = tag == "footer" or "contentinfo" in role_tokens
            self._element_stack.append((tag, starts_footer))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        # Self-closing tags (e.g. <svg/>) must not leave a skip/footer entry open.
        lower = tag.lower()
        if lower in ("link", "meta", "base"):
            self.handle_starttag(tag, attrs)
            return
        if lower in _VOID_TAGS:
            return
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "script" and self._jsonld_buf is not None:
            self.jsonld_blocks.append(
                {"text": "".join(self._jsonld_buf), "order": self._jsonld_order}
            )
            self._jsonld_buf = None
        if tag == "a" and self._open_anchors:
            anchor = self._open_anchors.pop()
            text = re.sub(r"\s+", " ", "".join(anchor["text_parts"])).strip()
            if "license" in anchor["rel"]:
                if anchor["href"] or text or anchor["title"]:
                    self.evidence.append(
                        {
                            "kind": "a-rel-license",
                            "href": anchor["href"],
                            "text": text or anchor["title"],
                            "order": anchor["order"],
                        }
                    )
            elif anchor["href"]:
                anchor["text"] = text or anchor["title"]
                self.plain_anchors.append(anchor)
        if tag in _SKIP_TEXT_TAGS:
            count = self._skip_counts.get(tag, 0)
            if count > 0:
                self._skip_counts[tag] = count - 1
        if self._element_stack:
            for index in range(len(self._element_stack) - 1, -1, -1):
                if self._element_stack[index][0] == tag:
                    del self._element_stack[index:]
                    break

    def handle_data(self, data: str) -> None:
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return
        if self._in_skip():
            return
        if self._open_anchors and data:
            for anchor in self._open_anchors:
                anchor["text_parts"].append(data)
        if data and data.strip():
            self.visible_runs.append(
                {
                    "text": data,
                    "in_footer": self._in_footer(),
                    "order": self._next_order(),
                }
            )


def _resolve_url(raw: str, base_url: str) -> Optional[str]:
    raw = html.unescape(str(raw or "")).strip().strip("\"'")
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
        return None
    if re.match(r"(?i)^(?:www\.)?creativecommons\.org/", raw):
        raw = "https://" + raw
    if raw.startswith("//"):
        scheme = "https:" if (base_url or "").lower().startswith("https") else "http:"
        raw = scheme + raw
    try:
        absolute = urllib.parse.urljoin(base_url or "", raw)
        parts = urllib.parse.urlsplit(absolute)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return absolute


def _is_cc_license_url(url: Optional[str]) -> bool:
    if not url:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if host not in ("creativecommons.org", "www.creativecommons.org"):
        return False
    path = parts.path.lower().lstrip("/")
    return path.startswith("licenses/") or path.startswith("publicdomain/")


def _jsonld_types(node: dict) -> list[str]:
    raw = node.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return [str(value).lower() for value in values if value]


def _jsonld_scope(node: dict) -> str:
    types = _jsonld_types(node)
    if any(any(hint in value for hint in _MEDIA_TYPE_HINTS) for value in types):
        return "media-level"
    if any(any(hint in value for hint in _PAGE_TYPE_HINTS) for value in types):
        return "page-level"
    if node.get("contentUrl") or node.get("embedUrl"):
        return "media-level"
    return "unknown"


def _jsonld_license_values(value: Any) -> list[tuple[Optional[str], Optional[str], str]]:
    """Return (url, text, raw) tuples from a JSON-LD license value."""
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if re.match(r"(?i)^(?:https?:)?//", raw) or re.match(
            r"(?i)^(?:www\.)?creativecommons\.org/", raw
        ):
            return [(raw, None, raw)]
        return [(None, raw, raw)]
    if isinstance(value, list):
        results: list[tuple[Optional[str], Optional[str], str]] = []
        for item in value:
            results.extend(_jsonld_license_values(item))
        return results
    if isinstance(value, dict):
        raw_url = value.get("url") or value.get("@id") or value.get("sameAs")
        if isinstance(raw_url, dict):
            raw_url = raw_url.get("@id") or raw_url.get("url")
        url = raw_url if isinstance(raw_url, str) and raw_url.strip() else None
        raw_name = value.get("name") or value.get("alternateName")
        name = raw_name if isinstance(raw_name, str) and raw_name.strip() else None
        if not url and not name:
            return []
        raw = name or url or ""
        return [(url, name, raw)]
    return []


def _walk_jsonld(node: Any, order: int, out: list[dict]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_jsonld(item, order, out)
        return
    if not isinstance(node, dict):
        return
    if "license" in node:
        scope = _jsonld_scope(node)
        for url, text, raw in _jsonld_license_values(node.get("license")):
            out.append(
                {
                    "kind": "json-ld",
                    "scope": scope,
                    "url": url,
                    "text": text,
                    "raw": raw,
                    "order": order,
                }
            )
    for key, value in node.items():
        if key == "license":
            continue
        if isinstance(value, (dict, list)):
            _walk_jsonld(value, order, out)


def _priority(signal: dict) -> int:
    source = str(signal.get("source") or "")
    if source == "json-ld:video":
        return 100
    if source == "link:rel=license":
        return 70
    if source.startswith("meta:"):
        return 65
    if source == "a:rel=license":
        return 60
    if source == "json-ld:page":
        return 55
    if source == "json-ld":
        return 50
    if source == "page-link":
        return 20
    if source == "page-text":
        return 10
    return 0


def _build_link_like(
    *,
    raw_url: str,
    text: Optional[str],
    base_url: str,
    scope: str,
    confidence: str,
    source: str,
    label_prefix: str,
    embedded_player: bool,
) -> Optional[dict]:
    resolved = _resolve_url(raw_url, base_url) if raw_url else None
    if not raw_url and not text:
        return None
    if raw_url and not resolved and ("creativecommons.org" in raw_url.lower()):
        resolved = raw_url.strip()
    if not resolved and not text:
        return None
    reason = f"{label_prefix}"
    if resolved and not _is_cc_license_url(resolved) and not _parse_cc_url(resolved):
        reason += " links to a licence/terms page."
    else:
        reason += "."
    return signal_from_evidence(
        text=text,
        url=resolved,
        scope=scope,
        confidence=confidence,
        source=source,
        reason=reason,
        raw=text or raw_url,
        embedded_player=embedded_player,
    )


def analyze_html(html_text: str, base_url: str = "", *, embedded_player: bool = False) -> dict:
    """Analyze HTML for licence evidence.

    Returns ``{"license": primary_signal | None, "license_url": str | None,
    "signals": [signal, ...]}``. Explicit media-level JSON-LD wins over explicit
    page-level markup, which wins over page-text/footer fallbacks. Scripts, styles,
    templates, comments and non-link attributes do not contribute evidence.
    """
    parser = _LicenseHTMLParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield what was parsed
        pass

    base = urllib.parse.urljoin(base_url, parser.base_href) if parser.base_href else base_url
    raw_evidence: list[dict] = list(parser.evidence)

    for block in parser.jsonld_blocks:
        text = (block.get("text") or "").strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            continue
        _walk_jsonld(data, block.get("order", 0), raw_evidence)

    signals: list[dict] = []

    for item in raw_evidence:
        kind = item["kind"]
        order = item.get("order", 0)
        if kind == "link-rel-license":
            signal = _build_link_like(
                raw_url=item.get("href") or "",
                text=None,
                base_url=base,
                scope="page-level",
                confidence="medium",
                source="link:rel=license",
                label_prefix='Explicit <link rel="license"> markup on the page',
                embedded_player=embedded_player,
            )
        elif kind == "a-rel-license":
            href = item.get("href") or ""
            resolved = _resolve_url(href, base) if href else None
            cc_href = href if "creativecommons.org" in href.lower() else None
            if resolved or cc_href or item.get("text"):
                signal = signal_from_evidence(
                    text=item.get("text") or None,
                    url=resolved or cc_href,
                    scope="page-level",
                    confidence="medium",
                    source="a:rel=license",
                    reason=(
                        'Explicit <a rel="license"> link on the page. Page-level signal: it may describe '
                        "the page or another work, not necessarily embedded media."
                    ),
                    raw=item.get("text") or href,
                    embedded_player=embedded_player,
                )
            else:
                signal = None
        elif kind == "meta-license":
            content = item.get("content") or ""
            attr = item.get("attr") or "name"
            resolved = _resolve_url(content, base) if re.match(r"(?i)^(?:https?:)?//", content) or content.startswith("/") else None
            if not resolved and re.match(r"(?i)^(?:www\.)?creativecommons\.org/", content):
                resolved = "https://" + content
            signal = signal_from_evidence(
                text=content,
                url=resolved,
                scope="page-level",
                confidence="medium",
                source=f"meta:{attr}=license",
                reason=(
                    f'Explicit <meta {attr}="license"> page-level metadata; it describes the page, '
                    "not necessarily media embedded in it."
                ),
                raw=content,
                embedded_player=embedded_player,
            )
        elif kind == "json-ld":
            scope = item.get("scope") or "unknown"
            if scope == "media-level":
                source = "json-ld:video"
                confidence = "high"
                label_prefix = (
                    "JSON-LD license attached to a VideoObject/MediaObject node (media-level metadata)."
                )
            elif scope == "page-level":
                source = "json-ld:page"
                confidence = "medium"
                label_prefix = (
                    "JSON-LD license on a page-level node (WebPage/CreativeWork); page-level only."
                )
            else:
                source = "json-ld"
                confidence = "low"
                label_prefix = (
                    "JSON-LD license on a node with unclear scope; not necessarily the media or the page."
                )
            raw_url = item.get("url")
            resolved = _resolve_url(raw_url, base) if raw_url else None
            signal = signal_from_evidence(
                text=item.get("text"),
                url=resolved or raw_url,
                scope=scope,
                confidence=confidence,
                source=source,
                reason=label_prefix,
                raw=item.get("raw"),
                embedded_player=embedded_player,
            )
        else:
            signal = None
        if signal:
            signals.append(signal)

    # Fallback: plain <a href> links to Creative Commons licence URLs (no rel=license).
    for anchor in parser.plain_anchors:
        href = anchor.get("href") or ""
        resolved = _resolve_url(href, base)
        if not resolved or not _is_cc_license_url(resolved):
            continue
        where = "in the page footer" if anchor.get("in_footer") else "on the page"
        signals.append(
            signal_from_evidence(
                text=anchor.get("text") or None,
                url=resolved,
                scope="page-level",
                confidence="low",
                source="page-link",
                reason=(
                    f"Plain Creative Commons link {where} without rel=\"license\"; fallback "
                    "page-level signal, possibly template/footer text."
                ),
                raw=anchor.get("text") or href,
                embedded_player=embedded_player,
            )
        )

    # Fallback: Creative Commons URLs in visible page text (never scripts/styles).
    for run in parser.visible_runs:
        text = run.get("text") or ""
        if "creativecommons.org" not in text.lower():
            continue
        for match in _CC_URL_IN_TEXT_RE.finditer(html.unescape(text)):
            url = match.group(0).rstrip(".,;:\"'")
            where = "footer text" if run.get("in_footer") else "visible page text"
            signals.append(
                signal_from_evidence(
                    url=url,
                    scope="page-level",
                    confidence="low",
                    source="page-text",
                    reason=(
                        f"Creative Commons URL found in {where}; fallback page-level text signal, "
                        "possibly template text."
                    ),
                    raw=url,
                    embedded_player=embedded_player,
                )
            )

    # Stable sort by evidence strength keeps document order within a tier.
    signals.sort(key=lambda item: -_priority(item))

    deduped: list[dict] = []
    seen_keys: set[tuple] = set()
    for signal in signals:
        key = (signal.get("spdx"), signal.get("url") or "", signal.get("scope"))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(signal)
        if len(deduped) >= _TRACKER_MAX_SIGNALS:
            break

    primary = deduped[0] if deduped else None
    license_url: Optional[str] = None
    if primary:
        if primary.get("url"):
            license_url = primary["url"]
        elif primary.get("spdx"):
            for other in deduped[1:]:
                if other.get("url") and other.get("spdx") == primary.get("spdx"):
                    license_url = other["url"]
                    break
    return {"license": primary, "license_url": license_url, "signals": deduped}

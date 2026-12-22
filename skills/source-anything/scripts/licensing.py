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
RIGHTS_BASES = ("underlying-work", "uploader-platform", "page", "unknown")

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
_PUBLIC_DOMAIN_STATEMENT_RE = re.compile(
    r"\bpublic\s+domain\b(?!\s+mark\b)",
    re.IGNORECASE,
)
_NEGATIVE_RIGHTS_CONTEXT_RE = re.compile(
    r"\b(?:not|never|no\s+longer|unknown|unclear|uncertain|unverified|whether|if|unless|"
    r"determine|verify|check|possible|possibly|may\s+be|may\s+not|could\s+be|assuming)\b",
    re.IGNORECASE,
)
_NEGATIVE_RIGHTS_FOLLOW_RE = re.compile(
    r"^\s*(?:status\s+)?(?:is\s+|are\s+)?(?:unknown|unclear|uncertain|not\s+evaluated|"
    r"not\s+determined|may\s+not|not\s+verified)",
    re.IGNORECASE,
)
_CC_TEXT_CUE_RE = re.compile(
    r"\b(?:licen[cs]ed|licen[cs]e|creative\s+commons|cc[\s\-_]*by|cc0|public\s+domain\s+mark)\b",
    re.IGNORECASE,
)
_RIGHTS_STATEMENT_PATTERNS = (
    (
        re.compile(r"\bno\s+known\s+restrictions\s+on\s+publication\b", re.IGNORECASE),
        "No known restrictions on publication",
    ),
    (
        re.compile(
            r"\bno\s+known\s+u\.?\s?s\.?\s+copyright\s+(?:protection|restrictions?)\b|"
            r"\blibrary\s+of\s+congress\s+is\s+not\s+aware\s+of\s+any\s+u\.?\s?s\.?\s+"
            r"copyright\s+protection\b",
            re.IGNORECASE,
        ),
        "No known U.S. copyright restrictions",
    ),
    (
        re.compile(r"\bno\s+known\s+copyright\s+restrictions?\b", re.IGNORECASE),
        "No known copyright restrictions",
    ),
    (
        re.compile(r"\bfree\s+to\s+use\s+and\s+reuse\b", re.IGNORECASE),
        "Free to use and reuse",
    ),
)
_WIKIMEDIA_HOST_SUFFIXES = (
    ".wikimedia.org",
    ".wikipedia.org",
    ".wikisource.org",
    ".wiktionary.org",
    ".wikiquote.org",
    ".wikibooks.org",
    ".wikinews.org",
    ".wikiversity.org",
    ".wikivoyage.org",
    ".wikidata.org",
)
_LOC_HOST_SUFFIXES = (".loc.gov",)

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


def _hostname(url: Optional[str]) -> str:
    if not url:
        return ""
    try:
        return (urllib.parse.urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _is_wikimedia_host(host: str) -> bool:
    return host in ("wikimedia.org", "www.wikimedia.org") or any(
        host.endswith(suffix) for suffix in _WIKIMEDIA_HOST_SUFFIXES
    )


def _is_loc_host(host: str) -> bool:
    return host == "loc.gov" or any(host.endswith(suffix) for suffix in _LOC_HOST_SUFFIXES)


def _sentence_around(text: str, start: int, end: int) -> str:
    """Return the sentence-like fragment around a match, bounded for raw evidence."""
    left = 0
    for mark in (". ", "; ", "! ", "? ", "\n"):
        found = text.rfind(mark, 0, start)
        if found != -1 and found + len(mark) > left:
            left = found + len(mark)
    right = len(text)
    for mark in (". ", "; ", "! ", "? ", "\n"):
        found = text.find(mark, end)
        if found != -1 and found + len(mark) < right:
            right = found + len(mark)
    fragment = re.sub(r"\s+", " ", text[left:right]).strip()
    return fragment[: _RAW_MAX_LEN - 1].rstrip() + "…" if len(fragment) > _RAW_MAX_LEN else fragment


def _match_is_negated(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 48) : start]
    if _NEGATIVE_RIGHTS_CONTEXT_RE.search(before):
        return True
    after = text[end : end + 32]
    return bool(_NEGATIVE_RIGHTS_FOLLOW_RE.search(after))


def _extract_rights_statement_matches(text: str) -> list[dict]:
    """Find explicit licence/rights statements in one text block."""
    if not text or not str(text).strip():
        return []
    cleaned = re.sub(r"\s+", " ", html.unescape(str(text))).strip()
    if not cleaned:
        return []
    results: list[dict] = []
    seen_labels: set[str] = set()

    has_cc_url = "creativecommons.org" in cleaned.lower()
    if not has_cc_url and _CC_TEXT_CUE_RE.search(cleaned):
        match = normalize_license_text(cleaned)
        if match:
            cue = _CC_TEXT_CUE_RE.search(cleaned)
            raw = (
                _sentence_around(cleaned, cue.start(), cue.end())
                if cue
                else _clean_raw(cleaned)
            )
            results.append({"kind": "license", "match": match, "raw": raw or _clean_raw(cleaned)})
            seen_labels.add(str(match.get("spdx") or ""))

    for regex, label in _RIGHTS_STATEMENT_PATTERNS:
        for found in regex.finditer(cleaned):
            if _match_is_negated(cleaned, found.start(), found.end()):
                continue
            if label in seen_labels:
                continue
            seen_labels.add(label)
            results.append(
                {
                    "kind": "statement",
                    "label": label,
                    "raw": _sentence_around(cleaned, found.start(), found.end()),
                }
            )

    license_matches = [item for item in results if item.get("kind") == "license"]
    has_pdm = any(
        str((item.get("match") or {}).get("spdx") or "") == "PDM-1.0" for item in license_matches
    )
    if not has_pdm and "Public domain" not in seen_labels:
        for found in _PUBLIC_DOMAIN_STATEMENT_RE.finditer(cleaned):
            if _match_is_negated(cleaned, found.start(), found.end()):
                continue
            before = cleaned[max(0, found.start() - 24) : found.start()].lower()
            if "not" in before.split() or "whether" in before or "if" in before.split():
                continue
            if "public domain" in seen_labels:
                break
            seen_labels.add("Public domain")
            results.append(
                {
                    "kind": "statement",
                    "label": "Public domain",
                    "raw": _sentence_around(cleaned, found.start(), found.end()),
                }
            )
            break
    return results


def _statement_label(base: str, *, pd_phrase: str, rights_phrase: str) -> str:
    if base == "Public domain":
        return f"Public domain ({pd_phrase}; verify)"
    return f"{base} ({rights_phrase}; verify)"


def _statement_signals(
    text: str,
    *,
    source: str,
    confidence: str,
    rights_basis: str,
    context_label: str,
    pd_phrase: str,
    rights_phrase: str,
) -> list[dict]:
    """Convert explicit rights/licence statements in a text block into signals."""
    signals: list[dict] = []
    for item in _extract_rights_statement_matches(text):
        if item.get("kind") == "license":
            match = item.get("match") or {}
            basis_note = (
                "Source-page rights evidence for the underlying work, recorded separately from any "
                "player/platform licence; not legal clearance."
                if rights_basis == "underlying-work"
                else "Recorded separately from any player/platform licence; not legal clearance."
            )
            reason = " ".join(
                part
                for part in (
                    f"{context_label} declares {match.get('display') or match.get('spdx')}.",
                    basis_note,
                    _scope_caution("page-level", False),
                )
                if part
            )
            signals.append(
                make_signal(
                    spdx=match.get("spdx"),
                    label=match.get("label"),
                    version=match.get("version"),
                    display=match.get("display"),
                    scope="page-level",
                    confidence=confidence,
                    source=source,
                    reason=reason,
                    raw=item.get("raw"),
                    rights_basis=rights_basis,
                )
            )
            continue
        base = str(item.get("label") or "Rights statement")
        label = _statement_label(base, pd_phrase=pd_phrase, rights_phrase=rights_phrase)
        raw = item.get("raw") or base
        reason = (
            f"{context_label}: {raw} Recorded as page-level source-page rights evidence "
            + ("for the underlying work, separate from any uploader/platform licence" if rights_basis == "underlying-work" else "separate from any uploader/platform licence")
            + "; not legal clearance. Verify at the source."
        )
        signals.append(
            make_signal(
                spdx=None,
                label=label,
                scope="page-level",
                confidence=confidence,
                source=source,
                reason=reason,
                raw=raw,
                rights_basis=rights_basis,
            )
        )
    return signals


def rights_signals_from_text(
    text: Optional[str],
    *,
    source: str = "page-rights",
    confidence: str = "medium",
    rights_basis: str = "underlying-work",
    context_label: str = "Uploader-provided description",
    pd_phrase: str = "declared in uploader description",
    rights_phrase: str = "declared in uploader description",
) -> list[dict]:
    """Parse explicit rights statements from description-like free text.

    Used for yt-dlp uploader descriptions and the enrichment hooks so a
    source-page/LOC/public-domain statement is recorded next to platform
    metadata instead of being lost. It never upgrades a signal to media-level
    and never overwrites the platform licence by itself.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    return _statement_signals(
        text,
        source=source,
        confidence=confidence,
        rights_basis=rights_basis,
        context_label=context_label,
        pd_phrase=pd_phrase,
        rights_phrase=rights_phrase,
    )


def secondary_summary(signal: dict) -> str:
    """Compact one-line summary for a secondary signal in legacy/UI output."""
    head = describe_signal(signal)
    source = signal.get("source") or "unknown"
    basis = signal.get("rights_basis") or "unknown"
    if basis == "underlying-work":
        tail = "source-page rights for the underlying work, separate from the uploader/platform licence"
    elif basis == "uploader-platform":
        tail = "uploader/platform metadata"
    elif basis == "page":
        tail = "page-level evidence, not necessarily the embedded media's licence"
    else:
        tail = "scope unclear"
    return f"{head}; source: {source}; {tail}"


def rights_basis_label(basis: Optional[str]) -> str:
    """Human-readable label for a signal's rights basis."""
    return {
        "underlying-work": "source-page rights for the underlying work (not the uploader/platform licence)",
        "uploader-platform": "uploader/platform licence metadata",
        "page": "page-level evidence (not necessarily the media's licence)",
        "unknown": "scope unclear",
    }.get(str(basis or "unknown"), "scope unclear")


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
    rights_basis: str = "unknown",
) -> dict:
    """Create a normalized signal record with validated scope/confidence/basis."""
    if scope not in SCOPES:
        scope = "unknown"
    if confidence not in CONFIDENCES:
        confidence = "low"
    if rights_basis not in RIGHTS_BASES:
        rights_basis = "unknown"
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
        "rights_basis": rights_basis,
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
    if not (left.get("spdx") or right.get("spdx")):
        if (left.get("label") or None) != (right.get("label") or None):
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
        "license_rights_basis": primary.get("rights_basis") or "unknown",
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
        rights_basis=entry.get("license_rights_basis") or "unknown",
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
    rights_basis: str = "unknown",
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
            rights_basis=rights_basis,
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
        rights_basis=rights_basis,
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
        rights_basis="uploader-platform",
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
            rights_basis="uploader-platform",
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
            rights_basis="uploader-platform",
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
        rights_basis="uploader-platform",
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
            rights_basis="underlying-work",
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
            rights_basis="underlying-work",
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
            rights_basis="underlying-work",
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
            rights_basis="underlying-work",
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
            rights_basis="underlying-work",
        )
    return no_license_signal(
        source="none",
        reason=(
            f"{name} result metadata did not declare a licence; open the source page and verify. "
            "Recorded signal, not clearance."
        ),
    )


# --------------------------------------------------------------------------
# Wikimedia Commons file-page metadata (extmetadata)
# --------------------------------------------------------------------------


def _clean_meta_text(value: Any, limit: Optional[int] = 300) -> Optional[str]:
    """Flatten and strip HTML from a MediaWiki extmetadata value safely."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, (list, tuple)):
        value = ", ".join(
            part for part in (_clean_meta_text(item, None) for item in value) if part
        )
    if not isinstance(value, str):
        value = str(value)
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", value)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _commons_file_page_url(filename: str) -> Optional[str]:
    name = urllib.parse.unquote(str(filename or "").strip()).replace(" ", "_").lstrip("/")
    if not name or "/" in name:
        return None
    quoted = urllib.parse.quote(name, safe="()_,!$&'()*+,;=:@")
    return "https://commons.wikimedia.org/wiki/File:" + quoted


def commons_file_page_from_upload_url(url: Any) -> Optional[str]:
    """Derive the Commons ``File:`` page URL from an upload.wikimedia.org URL.

    Handles direct originals (``/wikipedia/commons/a/ab/Name.webm``) and
    thumbnail paths (``/wikipedia/commons/thumb/a/ab/Name.webm/640px-Name.webm``),
    including percent-encoded file names. Other wikis/CDNs return ``None``.
    """
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().strip(".")
    if host != "upload.wikimedia.org":
        return None
    segments = [segment for segment in (parts.path or "").split("/") if segment]
    if len(segments) < 5:
        return None
    if segments[0].lower() != "wikipedia" or segments[1].lower() != "commons":
        return None
    rest = segments[2:]
    if rest[0].lower() == "thumb":
        if len(rest) < 4:
            return None
        raw_name = rest[3]
    else:
        if len(rest) < 3:
            return None
        raw_name = rest[2]
    filename = urllib.parse.unquote(raw_name).strip()
    if not filename:
        return None
    return _commons_file_page_url(filename)


def normalize_commons_file_page(url: Any) -> Optional[str]:
    """Return the canonical Commons ``File:`` page URL for a Commons file-page URL."""
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().strip(".")
    if host not in ("commons.wikimedia.org", "commons.m.wikimedia.org"):
        return None
    path = parts.path or ""
    raw_title: Optional[str] = None
    if path.lower().startswith("/wiki/"):
        raw_title = urllib.parse.unquote(path[len("/wiki/") :])
    elif path.lower().rstrip("/") in ("/w/index.php", "/index.php"):
        query = urllib.parse.parse_qs(parts.query or "")
        for key in ("title", "page"):
            values = query.get(key) or []
            if values:
                raw_title = urllib.parse.unquote(values[0])
                break
    if not raw_title or not raw_title.lower().startswith("file:"):
        return None
    filename = raw_title[5:].strip()
    if not filename:
        return None
    return _commons_file_page_url(filename)


def commons_file_title_from_page_url(url: Any) -> Optional[str]:
    """Return a MediaWiki ``File:Name`` title for a Commons file page or upload URL."""
    page = normalize_commons_file_page(url) or commons_file_page_from_upload_url(url)
    if not page:
        return None
    try:
        path = urllib.parse.urlsplit(page).path or ""
    except ValueError:
        return None
    raw = urllib.parse.unquote(path[len("/wiki/") :])
    if not raw.lower().startswith("file:"):
        return None
    filename = raw[5:].replace("_", " ").strip()
    return f"File:{filename}" if filename else None


def commons_file_page_from_title(title: Any) -> Optional[str]:
    text = str(title or "").strip()
    if text.lower().startswith("file:"):
        text = text[5:]
    text = text.strip()
    if not text:
        return None
    return _commons_file_page_url(text)


def _extmetadata_value(meta: dict, key: str, limit: Optional[int] = 300) -> Optional[str]:
    if not isinstance(meta, dict):
        return None
    return _clean_meta_text(meta.get(key), limit)


def _extmetadata_url(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    text = value.strip()
    if text.startswith("//"):
        text = "https:" + text
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return text


def _looks_like_url_text(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    return bool(
        re.match(r"^(?:https?:)?//\S+$", text, re.I)
        or re.match(r"^www\.\S+$", text, re.I)
        or re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?$", text, re.I)
    )


def _creator_from_credit(credit: Optional[str]) -> Optional[str]:
    text = str(credit or "").strip()
    if not text:
        return None
    patterns = (
        r"(?i)\bthis file (?:is |was )?from (?:the )?(.+?)(?=\s*(?:,|;|\(|\bwhich\b|\bwho\b|\bthat\b|\band\s+(?:released|has|have|is|was)\b|$))",
        r"(?i)\b(?:courtesy of|credit:\s*|source:\s*|from)\s*(?:the\s+)?(.+?)(?=\s*(?:,|;|\.|\(|$))",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        candidate = match.group(1).strip(" .,:;")
        if (
            candidate
            and len(candidate) <= 120
            and not _looks_like_url_text(candidate)
            and not candidate.lower().startswith(("this file", "to the uploader"))
        ):
            return candidate
    stripped = text.strip(" .,:;")
    if (
        len(stripped) <= 80
        and not _looks_like_url_text(stripped)
        and not stripped.lower().startswith(("this file", "to the uploader"))
    ):
        return stripped
    return None


def _readable_creator(artist: Optional[str], credit: Optional[str]) -> Optional[str]:
    """Prefer a readable Artist name; fall back to a parsed Credit when Artist is a URL."""
    if artist and not _looks_like_url_text(artist):
        return artist
    from_credit = _creator_from_credit(credit)
    if from_credit:
        return from_credit
    if credit and len(credit) <= 120 and not _looks_like_url_text(credit):
        return credit
    return None


def parse_commons_extmetadata(
    extmetadata: Any,
    *,
    page_url: Optional[str] = None,
    page_title: Optional[str] = None,
) -> dict:
    """Parse MediaWiki Commons ``extmetadata`` into rights evidence and creator facts.

    Returns parsed fields plus a page-level/underlying-work signal built from
    ``LicenseShortName``/``UsageTerms``/``LicenseUrl`` and ``Copyrighted``.
    Artist/Credit are stripped of HTML for attribution; they are not a licence.
    This is recorded evidence, never clearance.
    """
    meta = extmetadata if isinstance(extmetadata, dict) else {}
    license_short = _extmetadata_value(meta, "LicenseShortName", 200)
    usage_terms = _extmetadata_value(meta, "UsageTerms", 300)
    copyrighted = _extmetadata_value(meta, "Copyrighted", 40)
    artist = _extmetadata_value(meta, "Artist", 200)
    credit = _extmetadata_value(meta, "Credit", 200)
    description = _extmetadata_value(meta, "ImageDescription", 300)
    date_value = _extmetadata_value(meta, "DateTimeOriginal", 80)
    license_url = _extmetadata_url(_extmetadata_value(meta, "LicenseUrl", 500))
    creator = _readable_creator(artist, credit)

    evidence_bits: list[str] = []
    if license_short:
        evidence_bits.append(f'LicenseShortName "{license_short}"')
    if usage_terms:
        evidence_bits.append(f'UsageTerms "{usage_terms}"')
    if copyrighted:
        evidence_bits.append(f'Copyrighted "{copyrighted}"')
    if artist:
        evidence_bits.append(f'Artist "{artist}"')
    if credit:
        evidence_bits.append(f'Credit "{credit}"')
    evidence = "; ".join(evidence_bits) or "no licence fields present"

    license_text = license_short or usage_terms
    copyrighted_false = str(copyrighted or "").strip().lower() in ("false", "no", "0")
    pd_claim = bool(license_text and is_public_domain_claim(license_text)) or (
        copyrighted_false and not license_text
    )

    signal: Optional[dict] = None
    signals: list[dict] = []
    if license_text or license_url or copyrighted_false:
        reason = (
            f"Wikimedia Commons page metadata (extmetadata): {evidence}. "
            "Page-level source-page rights evidence for the underlying work, recorded separately "
            "from any player/platform licence; not legal clearance. Verify at the source."
        )
        match = _normalize_evidence(text=license_text, url=license_url)
        if match:
            confidence = "high"
        elif pd_claim:
            confidence = "high" if license_text else "medium"
        elif license_text or license_url:
            confidence = "medium"
        else:
            confidence = "low"
        if license_text or license_url:
            pd_label = (
                "Public domain (declared on Wikimedia Commons page; verify)"
                if pd_claim and not match
                else None
            )
            signal = signal_from_evidence(
                text=license_text,
                url=license_url,
                scope="page-level",
                confidence=confidence,
                source="wikimedia:extmetadata",
                reason=reason,
                raw=evidence,
                label=pd_label,
                rights_basis="underlying-work",
            )
        else:
            signal = make_signal(
                spdx=None,
                label="Public domain (declared on Wikimedia Commons page; verify)",
                scope="page-level",
                confidence=confidence,
                source="wikimedia:extmetadata",
                reason=reason,
                raw=evidence,
                rights_basis="underlying-work",
            )
        signals.append(signal)

    return {
        "page_url": page_url,
        "page_title": page_title,
        "license_short_name": license_short,
        "usage_terms": usage_terms,
        "copyrighted": copyrighted,
        "artist": artist,
        "credit": credit,
        "creator": creator,
        "description": description,
        "date": date_value,
        "license_url": license_url,
        "signal": signal,
        "signals": signals,
        "evidence": evidence if evidence_bits else None,
    }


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
        rights_basis="unknown",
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
        self.meta_descriptions: list[dict] = []
        self.jsonld_blocks: list[dict] = []
        self._order = 0
        self._skip_counts: dict[str, int] = {}
        self._element_stack: list[tuple[str, bool, bool, bool]] = []
        self._open_anchors: list[dict] = []
        self._jsonld_buf: Optional[list[str]] = None
        self._jsonld_order = 0

    def _next_order(self) -> int:
        self._order += 1
        return self._order

    def _in_skip(self) -> bool:
        return any(count > 0 for count in self._skip_counts.values())

    def _in_footer(self) -> bool:
        return any(item[1] for item in self._element_stack)

    def _in_wikimedia_template(self) -> bool:
        return any(item[2] for item in self._element_stack)

    def _in_rights_section(self) -> bool:
        return any(item[3] for item in self._element_stack)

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
            found_license = False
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
                    found_license = True
                    break
            if not found_license:
                for attr_name in ("name", "property"):
                    if (a.get(attr_name) or "").strip().lower() in (
                        "description",
                        "og:description",
                        "twitter:description",
                    ):
                        content = (a.get("content") or a.get("value") or "").strip()
                        if content:
                            self.meta_descriptions.append(
                                {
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
                    "wikimedia_template": self._in_wikimedia_template(),
                    "rights_section": self._in_rights_section(),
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
            classes = (a.get("class") or "").lower().split()
            ident = (a.get("id") or "").lower()
            in_template = any("licensetpl" in token for token in classes) or "licensetpl" in ident
            rightsish = (
                any(
                    token == "rights"
                    or token.startswith("rights")
                    or token in ("item-rights", "rights-access", "rights-statement", "copyright")
                    for token in classes
                )
                or ident.startswith("rights")
                or "rights" in ident.split("-")
            )
            self._element_stack.append(
                (
                    tag,
                    starts_footer,
                    self._in_wikimedia_template() or in_template,
                    self._in_rights_section() or rightsish,
                )
            )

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
            license_anchor = any(
                "creativecommons.org" in str(anchor.get("href") or "").lower()
                for anchor in self._open_anchors
            )
            self.visible_runs.append(
                {
                    "text": data,
                    "in_footer": self._in_footer(),
                    "wikimedia_template": self._in_wikimedia_template(),
                    "rights_section": self._in_rights_section(),
                    "license_anchor": license_anchor,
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
    if source == "page-rights" and str(signal.get("confidence") or "") == "low":
        return 5
    if source == "json-ld:video":
        return 100
    if source == "wikimedia:license-template":
        return 82
    if source == "loc:rights-statement":
        return 78
    if source == "wikimedia:page-rights":
        return 72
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
    if source == "page-rights":
        return 45
    if source == "yt-dlp:description":
        return 40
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
    rights_basis: str = "page",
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
        rights_basis=rights_basis,
    )


def _visible_text_chunks(parser: _LicenseHTMLParser) -> list[dict]:
    """Join adjacent visible text runs that share footer/template/rights context."""
    chunks: list[dict] = []
    for run in parser.visible_runs:
        text = html.unescape(str(run.get("text") or ""))
        if not text.strip():
            continue
        flags = (
            bool(run.get("in_footer")),
            bool(run.get("wikimedia_template")),
            bool(run.get("rights_section")),
            bool(run.get("license_anchor")),
        )
        if chunks and chunks[-1]["flags"] == flags:
            chunks[-1]["text"] = chunks[-1]["text"] + " " + text
        else:
            chunks.append({"text": text, "flags": flags})
    return chunks


def _page_rights_signals(
    parser: _LicenseHTMLParser,
    base: str,
    *,
    embedded_player: bool,
) -> list[dict]:
    """Parse Wikimedia/LOC/generic source-page rights statements and templates."""
    host = _hostname(base)
    wikimedia_page = _is_wikimedia_host(host)
    loc_page = _is_loc_host(host)
    signals: list[dict] = []

    for chunk in _visible_text_chunks(parser):
        text = chunk["text"]
        in_footer, in_template, in_rights_section, license_anchor = chunk["flags"]
        if license_anchor and not in_template:
            # Link text of a Creative Commons anchor is already handled by the
            # explicit/plain anchor pass; do not duplicate it as page text.
            continue
        if in_template:
            source = "wikimedia:license-template"
            confidence = "high"
            context_label = "Wikimedia Commons license template on the source page"
            pd_phrase = "declared on Wikimedia Commons page"
            rights_phrase = "declared on Wikimedia Commons page"
            rights_basis = "underlying-work"
        elif loc_page and not in_footer:
            source = "loc:rights-statement"
            confidence = "high"
            context_label = "Library of Congress rights statement on the source page"
            pd_phrase = "declared on Library of Congress page"
            rights_phrase = "Library of Congress rights statement"
            rights_basis = "underlying-work"
        elif wikimedia_page and not in_footer:
            source = "wikimedia:page-rights"
            confidence = "high" if host == "commons.wikimedia.org" else "medium"
            context_label = "Wikimedia Commons page rights statement"
            pd_phrase = "declared on Wikimedia Commons page"
            rights_phrase = "declared on Wikimedia Commons page"
            rights_basis = "underlying-work"
        else:
            source = "page-rights"
            confidence = "low" if in_footer else "medium"
            context_label = (
                "Page footer rights statement"
                if in_footer
                else "Visible page rights statement"
            )
            pd_phrase = "declared on source page"
            rights_phrase = "declared on source page"
            rights_basis = "underlying-work"
        produced = _statement_signals(
            text,
            source=source,
            confidence=confidence,
            rights_basis=rights_basis,
            context_label=context_label,
            pd_phrase=pd_phrase,
            rights_phrase=rights_phrase,
        )
        for signal in produced:
            if embedded_player:
                signal = mark_embedded_player_caution(signal)
            signals.append(signal)

    for meta in parser.meta_descriptions:
        content = html.unescape(str(meta.get("content") or "")).strip()
        if not content:
            continue
        if loc_page:
            source = "loc:rights-statement"
            confidence = "medium"
            context_label = "Library of Congress page description metadata"
            pd_phrase = "declared in Library of Congress page description"
            rights_phrase = "Library of Congress page description"
        else:
            source = "page-rights"
            confidence = "medium"
            context_label = "Page description metadata"
            pd_phrase = "declared in page description"
            rights_phrase = "declared in page description"
        for signal in _statement_signals(
            content,
            source=source,
            confidence=confidence,
            rights_basis="underlying-work",
            context_label=context_label,
            pd_phrase=pd_phrase,
            rights_phrase=rights_phrase,
        ):
            if embedded_player:
                signal = mark_embedded_player_caution(signal)
            signals.append(signal)
    return signals


def analyze_html(html_text: str, base_url: str = "", *, embedded_player: bool = False) -> dict:
    """Analyze HTML for licence evidence.

    Returns ``{"license": primary_signal | None, "license_url": str | None,
    "signals": [signal, ...]}``. Explicit media-level JSON-LD wins over explicit
    source-page rights evidence (Wikimedia Commons templates, Library of Congress
    rights statements), then page-level markup, which wins over page-text/footer
    fallbacks. Scripts, styles, templates, comments and non-link attributes do not
    contribute evidence. Source-page rights statements keep ``scope: page-level``
    and record a ``rights_basis`` distinguishing underlying-work rights from
    uploader/platform metadata.
    """
    parser = _LicenseHTMLParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should still yield what was parsed
        pass

    base = urllib.parse.urljoin(base_url, parser.base_href) if parser.base_href else base_url
    host = _hostname(base)
    wikimedia_page = _is_wikimedia_host(host)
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
                rights_basis="page",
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
                    rights_basis="page",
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
                rights_basis="page",
            )
        elif kind == "json-ld":
            scope = item.get("scope") or "unknown"
            if scope == "media-level":
                source = "json-ld:video"
                confidence = "high"
                rights_basis = "underlying-work"
                label_prefix = (
                    "JSON-LD license attached to a VideoObject/MediaObject node (media-level metadata)."
                )
            elif scope == "page-level":
                source = "json-ld:page"
                confidence = "medium"
                rights_basis = "page"
                label_prefix = (
                    "JSON-LD license on a page-level node (WebPage/CreativeWork); page-level only."
                )
            else:
                source = "json-ld"
                confidence = "low"
                rights_basis = "unknown"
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
                rights_basis=rights_basis,
            )
        else:
            signal = None
        if signal:
            signals.append(signal)

    # Source-page rights statements: Wikimedia Commons templates, Library of
    # Congress rights statements and generic page rights text.
    signals.extend(_page_rights_signals(parser, base, embedded_player=embedded_player))

    # Fallback: plain <a href> links to Creative Commons licence URLs (no rel=license).
    for anchor in parser.plain_anchors:
        href = anchor.get("href") or ""
        resolved = _resolve_url(href, base)
        if not resolved or not _is_cc_license_url(resolved):
            continue
        where = "in the page footer" if anchor.get("in_footer") else "on the page"
        is_template = bool(anchor.get("wikimedia_template"))
        if is_template:
            source = "wikimedia:license-template"
            confidence = "high"
            reason = (
                "Creative Commons licence link inside a Wikimedia Commons license template on the "
                "source page. Page-level source-page rights evidence for the underlying work, "
                "recorded separately from any player/platform licence."
            )
            rights_basis = "underlying-work"
        elif wikimedia_page and not anchor.get("in_footer"):
            source = "wikimedia:page-rights"
            confidence = "high" if host == "commons.wikimedia.org" else "medium"
            reason = (
                "Creative Commons licence link on a Wikimedia Commons page. Page-level source-page "
                "rights evidence, recorded separately from any player/platform licence."
            )
            rights_basis = "underlying-work"
        else:
            source = "page-link"
            confidence = "low"
            reason = (
                f"Plain Creative Commons link {where} without rel=\"license\"; fallback "
                "page-level signal, possibly template/footer text."
            )
            rights_basis = "page"
        signals.append(
            signal_from_evidence(
                text=anchor.get("text") or None,
                url=resolved,
                scope="page-level",
                confidence=confidence,
                source=source,
                reason=reason,
                raw=anchor.get("text") or href,
                embedded_player=embedded_player,
                rights_basis=rights_basis,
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
                    rights_basis="page",
                )
            )

    # Stable sort by evidence strength keeps document order within a tier.
    signals.sort(key=lambda item: -_priority(item))

    deduped: list[dict] = []
    for signal in signals:
        duplicate: Optional[dict] = None
        signal_key = signal.get("spdx") or signal.get("label") or ""
        for existing in deduped:
            if existing.get("scope") != signal.get("scope"):
                continue
            if (existing.get("spdx") or existing.get("label") or "") != signal_key:
                continue
            existing_url = existing.get("url") or ""
            signal_url = signal.get("url") or ""
            if existing_url and signal_url and existing_url != signal_url:
                continue
            duplicate = existing
            break
        if duplicate is not None:
            if not duplicate.get("url") and signal.get("url"):
                duplicate["url"] = signal["url"]
            continue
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

#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Offline and live evaluation harness for Source Anything.

Offline mode (default, no network):
    Scores supplied mock candidate results from evals/fixtures/offline_results.json
    with a small pluggable scorer and writes a JSON + Markdown report.

Live mode (opt-in, network):
    Runs the bundled sa.py find CLI (metadata only, no downloads) on a bounded
    subset of cases with strict limits, then scores the actual results.

Both modes accept --check-fixtures, which runs sa.py inspect/download against a
loopback HTTP server (static page, JS-config page, iframe page, empty page,
direct MP4, section download via a fake yt-dlp on POSIX) and scores those
behaviour cases from the real CLI output.

Source Anything grants no licence to any media. This harness never downloads
third-party media in live mode.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
SA = ROOT / "skills" / "source-anything" / "scripts" / "sa.py"
DEFAULT_CASES = ROOT / "evals" / "cases.jsonl"
DEFAULT_FIXTURES = ROOT / "evals" / "fixtures" / "offline_results.json"
DEFAULT_OUT_OFFLINE = ROOT / "evals" / "report.md"
DEFAULT_JSON_OFFLINE = ROOT / "evals" / "report.json"
DEFAULT_OUT_LIVE = ROOT / "evals" / "live-report.md"
DEFAULT_JSON_LIVE = ROOT / "evals" / "live-report.json"

ENTITY_FIND_BEHAVIORS = {"find_plain", "find_grouped", "find_best_shots_auto", "find_open_only"}
NO_RESULT_BEHAVIOR = "no_result_graceful"
BEHAVIOR_ONLY = {
    "embedded_static",
    "embedded_js",
    "embedded_iframe",
    "embedded_empty",
    "direct_download",
    "section_download",
    "section_missing_tools",
}
REQUIRED_CASE_KEYS = (
    "id",
    "category",
    "request",
    "subject",
    "expected_entity",
    "aliases",
    "forbidden_terms",
    "expected_sources",
    "expected_behavior",
    "live_needed",
)
FIXTURE_CHECK_IDS = {
    "page_static": "page-static-html-video",
    "page_js": "page-js-embedded-player",
    "page_iframe": "page-iframe-player",
    "page_empty": "page-empty-no-media",
    "page_rights": "page-rights-statement-licence",
    "download_direct": "download-direct-mp4",
    "download_section": "download-section-ytdlp",
    "section_missing_tools": "download-section-missing-tools",
}


# --------------------------------------------------------------------------
# dataset + helpers
# --------------------------------------------------------------------------

def load_cases(path: Path) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    seen: set = set()
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                case = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
            if not isinstance(case, dict):
                raise ValueError(f"{path}:{line_no}: case must be a JSON object")
            missing = [key for key in REQUIRED_CASE_KEYS if key not in case]
            if missing:
                raise ValueError(f"{path}:{line_no}: missing keys: {', '.join(missing)}")
            case_id = case["id"]
            if case_id in seen:
                raise ValueError(f"{path}:{line_no}: duplicate id {case_id!r}")
            seen.add(case_id)
            cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases found")
    return cases


def load_fixtures(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        doc = json.load(handle)
    if isinstance(doc, dict) and isinstance(doc.get("results"), dict):
        return doc
    if isinstance(doc, dict):
        return {"schema": 0, "note": "", "results": doc}
    raise ValueError(f"{path}: fixture file must be a JSON object or have a 'results' object")


def normalize_text(text: Any) -> str:
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.casefold()
    value = (
        value.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    value = re.sub(r"[\u2010-\u2015]", "-", value)
    return re.sub(r"\s+", " ", value).strip()


@functools.lru_cache(maxsize=4096)
def term_pattern(term: str) -> Optional[re.Pattern]:
    norm = normalize_text(term)
    if not norm:
        return None
    body = r"\s+".join(re.escape(part) for part in norm.split(" "))
    prefix = r"(?<![a-z0-9])" if (norm[0].isascii() and norm[0].isalnum()) else ""
    suffix = r"(?![a-z0-9])" if (norm[-1].isascii() and norm[-1].isalnum()) else ""
    return re.compile(prefix + body + suffix, re.IGNORECASE)


def term_matches(normalized_text: str, term: str) -> bool:
    pattern = term_pattern(term)
    return bool(pattern and pattern.search(normalized_text))


def candidate_text(candidate: Dict[str, Any]) -> str:
    return normalize_text(" ".join([str(candidate.get("title") or ""), str(candidate.get("snippet") or "")]))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


GENERATED_REPORT_PATHS = {
    "evals/report.md",
    "evals/report.json",
    "evals/live-report.md",
    "evals/live-report.json",
    "evals/ci-report.md",
    "evals/ci-report.json",
}


def code_dirty_lines(porcelain_text: str) -> List[str]:
    """Return changed paths that are not generated eval report outputs."""
    changed: List[str] = []
    for line in porcelain_text.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip() if len(line) > 3 else line.strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        if path in GENERATED_REPORT_PATHS:
            continue
        changed.append(path)
    return changed


def git_info() -> Tuple[str, Optional[bool]]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10, cwd=str(ROOT)
        )
        if commit.returncode != 0:
            return "unknown", None
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(ROOT),
        )
        # Regenerating a tracked baseline report is not a code change, so it does
        # not make the code commit "dirty" in the report header.
        return commit.stdout.strip() or "unknown", bool(code_dirty_lines(dirty.stdout))
    except Exception:  # noqa: BLE001
        return "unknown", None


# --------------------------------------------------------------------------
# pluggable scorers
# --------------------------------------------------------------------------

class HeuristicEntityScorer:
    """Keyword/alias scorer with a forbidden-term veto.

    A candidate is:
      * wrong_entity: a forbidden term appears and the exact expected entity
        phrase does NOT appear (so legitimate head-to-head titles survive);
      * usable: an accepted alias appears and it is not wrong_entity.

    This is a deliberately small heuristic, not a judge of visual quality.
    """

    name = "heuristic-keyword-v1"

    def score(self, case: Dict[str, Any], candidate: Dict[str, Any]) -> Dict[str, Any]:
        text = candidate_text(candidate)
        entity = str(case.get("expected_entity") or "")
        exact = bool(entity) and term_matches(text, entity)
        forbidden_hit = next((term for term in case.get("forbidden_terms") or [] if term_matches(text, term)), None)
        if forbidden_hit and not exact:
            return {"usable": False, "wrong_entity": True, "reason": f"forbidden term: {forbidden_hit}"}
        alias_hit = next((alias for alias in case.get("aliases") or [] if term_matches(text, alias)), None)
        if alias_hit:
            return {"usable": True, "wrong_entity": False, "reason": f"alias: {alias_hit}"}
        return {"usable": False, "wrong_entity": False, "reason": "no alias match"}


class PluginScorer:
    """Wrap a user-supplied score_candidate(case, candidate) callable."""

    def __init__(self, func: Callable[[Dict[str, Any], Dict[str, Any]], Any], name: str) -> None:
        self.func = func
        self.name = name

    def score(self, case: Dict[str, Any], candidate: Dict[str, Any]) -> Dict[str, Any]:
        raw = self.func(case, candidate)
        if isinstance(raw, bool):
            return {"usable": raw, "wrong_entity": False, "reason": "plugin returned bool"}
        if isinstance(raw, dict):
            return {
                "usable": bool(raw.get("usable")),
                "wrong_entity": bool(raw.get("wrong_entity")),
                "reason": str(raw.get("reason") or "plugin result")[:240],
            }
        raise TypeError("scorer plugin must return a dict or bool, got " + type(raw).__name__)


def load_scorer(spec: Optional[str]) -> Any:
    if not spec or spec in ("heuristic", "default", "heuristic-keyword-v1"):
        return HeuristicEntityScorer()
    path_part = spec
    func_name = "score_candidate"
    candidate_path = Path(spec).expanduser()
    if not candidate_path.is_file() and ":" in spec:
        path_part, func_name = spec.rsplit(":", 1)
        candidate_path = Path(path_part).expanduser()
    if not candidate_path.is_file():
        raise SystemExit(f"scorer plugin not found: {spec}")
    module_name = "sa_eval_scorer_plugin_" + hashlib.sha1(str(candidate_path.resolve()).encode("utf-8")).hexdigest()[:8]
    module_spec = importlib.util.spec_from_file_location(module_name, str(candidate_path))
    if module_spec is None or module_spec.loader is None:
        raise SystemExit(f"could not load scorer plugin: {candidate_path}")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    func = getattr(module, func_name, None)
    if not callable(func):
        raise SystemExit(f"scorer plugin {candidate_path} has no callable {func_name!r}")
    return PluginScorer(func, name=f"plugin:{candidate_path.name}:{func_name}")


# --------------------------------------------------------------------------
# payload parsing + behaviour checks
# --------------------------------------------------------------------------

_CANDIDATE_PASSTHROUGH_KEYS = (
    "height",
    "width",
    "resolution",
    "formats",
    "confidence",
    "score",
    "signals",
    "duration",
    "views",
    "verified",
    "license",
    "license_url",
    "license_spdx",
    "license_label",
    "license_display",
    "license_scope",
    "license_confidence",
    "license_reason",
    "license_source",
    "license_rights_basis",
)


def _copy_candidate_fields(mapped: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    for key in _CANDIDATE_PASSTHROUGH_KEYS:
        if key in item and item[key] is not None:
            mapped[key] = item[key]
    return mapped


def candidates_from_find_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flatten a sa.py find JSON payload into display order.

    Shot-angle groups are interleaved round-robin (rank 1 of each angle, then
    rank 2, ...) so a top-3 judgement sees the best hit from different angles
    rather than three hits from the first angle. Open-source results follow.
    Candidate fields such as height/resolution, confidence and licence signals
    are passed through when the CLI exposes them.
    """
    groups: List[List[Dict[str, Any]]] = []
    for angle in payload.get("angles") or []:
        group: List[Dict[str, Any]] = []
        for item in angle.get("candidates") or []:
            mapped = {
                "title": item.get("title") or "",
                "snippet": "",
                "source": "youtube",
                "kind": "video",
                "angle": angle.get("name"),
                "channel": item.get("channel") or "",
                "url": item.get("url") or "",
            }
            group.append(_copy_candidate_fields(mapped, item))
        if group:
            groups.append(group)
    flattened: List[Dict[str, Any]] = []
    position = 0
    while any(position < len(group) for group in groups):
        for group in groups:
            if position < len(group):
                flattened.append(group[position])
        position += 1
    open_payload = payload.get("open") or {}
    for item in open_payload.get("results") or []:
        snippet = " ".join(
            str(value) for value in (item.get("author"), item.get("provider"), item.get("license")) if value
        )
        mapped = {
            "title": item.get("title") or "",
            "snippet": snippet,
            "source": item.get("source") or "open",
            "kind": item.get("kind") or "",
            "angle": None,
            "channel": item.get("author") or "",
            "url": item.get("page_url") or item.get("media_url") or "",
        }
        flattened.append(_copy_candidate_fields(mapped, item))
    return flattened


def observed_from_find_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    observed: Dict[str, Any] = {
        "subject": payload.get("subject"),
        "pack": payload.get("pack"),
        "angle_names": [angle.get("name") for angle in payload.get("angles") or []],
        "sources": payload.get("sources"),
        "youtube_searched": payload.get("youtube_searched"),
        "open_searched": payload.get("open_searched"),
    }
    research = payload.get("research")
    if isinstance(research, dict):
        entity = research.get("entity") if isinstance(research.get("entity"), dict) else {}
        observed["research_entity"] = {
            "name": entity.get("name"),
            "description": entity.get("description"),
            "summary": entity.get("summary"),
            "resolved": bool(entity.get("resolved")),
            "subject": entity.get("subject"),
            "official_website": entity.get("official_website"),
        }
        research_candidates: List[Dict[str, Any]] = []
        for cand in research.get("candidates") or []:
            if not isinstance(cand, dict):
                continue
            research_candidates.append(
                {
                    "title": cand.get("title") or "",
                    "url": cand.get("url") or "",
                    "kind": cand.get("kind") or "",
                    "category": cand.get("category") or "",
                    "confidence": cand.get("confidence"),
                    "reason": cand.get("reason") or "",
                    "found_on": cand.get("found_on") or "",
                    "official": bool(cand.get("official")),
                    "downloadable": bool(cand.get("downloadable")),
                }
            )
        observed["research_candidates"] = research_candidates
    return observed


def check_find_behavior(case: Dict[str, Any], result: Dict[str, Any]) -> Tuple[bool, str]:
    if result.get("status") != "ok" or result.get("exit_code") != 0:
        return False, f"CLI status={result.get('status')} exit_code={result.get('exit_code')}"
    observed = result.get("observed") or {}
    if "expected_subject" in case and observed.get("subject") != case["expected_subject"]:
        return False, f"subject {observed.get('subject')!r} != expected {case['expected_subject']!r}"
    if "expected_pack" in case and observed.get("pack") != case["expected_pack"]:
        return False, f"pack {observed.get('pack')!r} != expected {case['expected_pack']!r}"
    expected_angles = case.get("expected_angles") or []
    angle_names = observed.get("angle_names")
    if expected_angles:
        if not isinstance(angle_names, list):
            return False, "angle names missing from output"
        missing = [name for name in expected_angles if name not in angle_names]
        if missing:
            return False, f"missing angle(s): {', '.join(missing)}"
    return True, ""


def subset_match(expected: Dict[str, Any], observed: Dict[str, Any]) -> Tuple[bool, str]:
    for key, expected_value in expected.items():
        if key not in observed:
            return False, f"missing observed key '{key}'"
        actual = observed[key]
        if isinstance(expected_value, list):
            actual_list = actual if isinstance(actual, list) else []
            for item in expected_value:
                found = any(
                    item == entry or (isinstance(item, str) and isinstance(entry, str) and item in entry)
                    for entry in actual_list
                )
                if not found:
                    return False, f"{key}: expected {item!r} in {actual_list!r}"
        elif isinstance(expected_value, bool) or isinstance(actual, bool):
            if expected_value is not actual and expected_value != actual:
                return False, f"{key}: expected {expected_value!r}, got {actual!r}"
        elif expected_value != actual:
            return False, f"{key}: expected {expected_value!r}, got {actual!r}"
    return True, ""


_LICENSE_CC_BY_RE = re.compile(
    r"\bcc[\s\-_]?by\b|\bcreative\s+commons\s+attribution\b|\bcc[\s\-_]?by[\s\-_](?:sa|nc|nd)\b",
    re.IGNORECASE,
)
_LICENSE_OPEN_RE = re.compile(
    r"\b(?:cc0|cc[\s\-_]?0|public\s+domain\s+mark|pdm(?:[\s\-_]?1\.0)?|public\s+domain|"
    r"no\s+known\s+(?:copyright\s+)?restrictions(?:\s+on\s+publication)?|free\s+to\s+use\s+and\s+reuse)\b",
    re.IGNORECASE,
)
_LICENSE_PLATFORM_RE = re.compile(
    r"\bstandard\s+youtube\b|\byoutube\s+licen[cs]e\b|\bnot\s+detected\b",
    re.IGNORECASE,
)
_LICENSE_UNKNOWN_RE = re.compile(
    r"^(?:unknown|not detected|n/?a|none)$|unknown\s*[-—]|check the (?:source|item) page|not recorded",
    re.IGNORECASE,
)


def candidate_height(candidate: Dict[str, Any]) -> Optional[int]:
    """Best available vertical resolution from candidate metadata, or None."""
    if not isinstance(candidate, dict):
        return None
    for key in ("height", "video_height", "max_height"):
        value = candidate.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    resolution = candidate.get("resolution")
    if isinstance(resolution, str):
        match = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", resolution)
        if match:
            return int(match.group(2))
        match = re.search(r"(\d{3,4})\s*[pP]\b", resolution)
        if match:
            return int(match.group(1))
    formats = candidate.get("formats")
    heights: List[int] = []
    if isinstance(formats, list):
        for item in formats:
            if not isinstance(item, dict):
                continue
            for key in ("height", "max_height"):
                value = item.get(key)
                if isinstance(value, (int, float)) and value > 0:
                    heights.append(int(value))
    if heights:
        return max(heights)
    return None


def candidate_license_info(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """Classify a candidate's recorded licence signal without judging clearance.

    Classes: open (CC0/PDM/public domain/no-known-restrictions), conditional
    (CC BY family), platform (standard YouTube/not detected), other (recognized
    non-CC terms) or unknown.
    """
    if not isinstance(candidate, dict):
        candidate = {}
    spdx = str(candidate.get("license_spdx") or "").strip()
    label = str(candidate.get("license_label") or candidate.get("license") or "").strip()
    raw_parts = [
        candidate.get("license"),
        candidate.get("license_label"),
        candidate.get("license_display"),
        candidate.get("license_spdx"),
    ]
    raw = " ".join(str(part) for part in raw_parts if part).strip()
    source = str(candidate.get("license_source") or "").strip()
    confidence = str(candidate.get("license_confidence") or "").strip()
    combined = normalize_text(" ".join([spdx, label, raw]))
    spdx_upper = spdx.upper()
    if spdx_upper in ("CC0-1.0", "PDM-1.0"):
        license_class = "open"
    elif spdx_upper.startswith("CC-BY"):
        license_class = "conditional"
    elif _LICENSE_PLATFORM_RE.search(combined):
        license_class = "platform"
    elif _LICENSE_CC_BY_RE.search(combined):
        license_class = "conditional"
    elif _LICENSE_OPEN_RE.search(combined):
        license_class = "open"
    elif not combined or _LICENSE_UNKNOWN_RE.search(normalize_text(raw or label)) or source.lower() in ("", "none"):
        license_class = "unknown"
    else:
        license_class = "other"
    return {
        "class": license_class,
        "known": license_class in ("open", "conditional"),
        "spdx": spdx or None,
        "label": label or None,
        "source": source or None,
        "confidence": confidence or None,
    }


def candidate_quality(case: Dict[str, Any], candidate: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate case-level resolution/content quality constraints for one candidate."""
    min_height = case.get("min_height")
    height = candidate_height(candidate)
    low_resolution = bool(min_height and height is not None and height < int(min_height))
    height_unknown = bool(min_height and height is None)
    text = candidate_text(candidate)
    quality_terms = [
        term for term in (case.get("quality_forbidden_terms") or []) if term_matches(text, term)
    ]
    reasons: List[str] = []
    if low_resolution:
        reasons.append(f"height {height} < min_height {min_height}")
    if quality_terms:
        reasons.append("quality term: " + ", ".join(quality_terms))
    if height_unknown:
        reasons.append("height unknown")
    return {
        "ok": not low_resolution and not quality_terms,
        "height": height,
        "low_resolution": low_resolution,
        "height_unknown": height_unknown,
        "quality_terms": quality_terms,
        "reason": "; ".join(reasons),
    }


def candidate_confidence(candidate: Dict[str, Any]) -> Optional[float]:
    value = candidate.get("confidence") if isinstance(candidate, dict) else None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _is_homepage_url(url: Any) -> bool:
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and parts.path.strip("/") == "" and not parts.query


def evaluate_research_guard(
    guard: Dict[str, Any], observed: Dict[str, Any]
) -> Tuple[bool, str, Dict[str, Any]]:
    """Check research entity resolution and research candidates against a case guard."""
    forbidden = [str(term) for term in (guard.get("forbidden_terms") or []) if str(term).strip()]
    required = [str(term) for term in (guard.get("require_subject_terms") or []) if str(term).strip()]
    entity = observed.get("research_entity")
    entity = entity if isinstance(entity, dict) else {}
    raw_candidates = observed.get("research_candidates")
    candidates = [item for item in raw_candidates if isinstance(item, dict)] if isinstance(raw_candidates, list) else []
    entity_name = str(entity.get("name") or "")
    entity_description = str(entity.get("description") or "")
    entity_summary = str(entity.get("summary") or "")
    entity_text = normalize_text(" ".join([entity_name, entity_description, entity_summary]))
    entity_resolved = bool(entity.get("resolved"))
    details = {
        "entity": {"name": entity_name or None, "resolved": entity_resolved},
        "candidate_count": len(candidates),
    }
    for term in forbidden:
        if entity_text and term_matches(entity_text, term):
            return (
                False,
                f"research entity matched forbidden term {term!r}: {entity_name or entity_description}",
                details,
            )
    if guard.get("forbid_entity_resolution") and entity_resolved and entity_text.strip():
        return False, f"generic/event query resolved to an entity: {entity_name or entity_description}", details
    if entity_resolved and required and entity_text.strip():
        if not any(term_matches(entity_text, term) for term in required):
            return (
                False,
                f"research entity does not match subject terms {required}: {entity_name or entity_description}",
                details,
            )
    for candidate in candidates:
        title = str(candidate.get("title") or "")
        found_on = str(candidate.get("found_on") or "")
        url = str(candidate.get("url") or "")
        cand_text = normalize_text(
            " ".join([title, str(candidate.get("reason") or ""), found_on, url])
        )
        for term in forbidden:
            if term_matches(cand_text, term):
                return (
                    False,
                    f"research candidate matched forbidden term {term!r}: {title or url}",
                    details,
                )
        if candidate.get("downloadable"):
            if guard.get("forbid_homepage_media") and _is_homepage_url(found_on) and not candidate.get("official"):
                return (
                    False,
                    f"downloadable research candidate came from a non-official homepage: {found_on or url}",
                    details,
                )
            if required and not any(term_matches(cand_text, term) for term in required):
                return (
                    False,
                    f"downloadable research candidate does not match subject terms {required}: {title or url}",
                    details,
                )
    return True, "", details


def evaluate_case(case: Dict[str, Any], result: Dict[str, Any], scorer: Any) -> Dict[str, Any]:
    behavior = case["expected_behavior"]
    errors = list(result.get("errors") or [])
    row: Dict[str, Any] = {
        "id": case["id"],
        "category": case["category"],
        "expected_behavior": behavior,
        "status": result.get("status"),
        "exit_code": result.get("exit_code"),
        "latency_ms": result.get("latency_ms"),
        "error_count": len(errors),
        "errors": errors,
        "top3_usable": None,
        "wrong_entity_top3": None,
        "no_result_graceful": None,
        "behavior_ok": False,
        "behavior_reason": "",
        "research_guard_ok": None,
        "license_order_ok": None,
        "quality_ok": None,
        "auto_download_gate_ok": None,
    }
    if behavior in ENTITY_FIND_BEHAVIORS or behavior == NO_RESULT_BEHAVIOR:
        candidates = list(result.get("candidates") or [])
        scored: List[Dict[str, Any]] = []
        for candidate in candidates:
            verdict = scorer.score(case, candidate)
            quality = candidate_quality(case, candidate)
            license_info = candidate_license_info(candidate)
            scored.append(
                {
                    "title": candidate.get("title") or "",
                    "source": candidate.get("source") or "",
                    "kind": candidate.get("kind") or "",
                    "angle": candidate.get("angle"),
                    "url": candidate.get("url") or "",
                    "usable": bool(verdict.get("usable")),
                    "wrong_entity": bool(verdict.get("wrong_entity")),
                    "reason": verdict.get("reason") or "",
                    "confidence": candidate_confidence(candidate),
                    "height": quality["height"],
                    "license_class": license_info["class"],
                    "license_known": license_info["known"],
                    "license_label": license_info["label"],
                    "license_source": license_info["source"],
                    "license_confidence": license_info["confidence"],
                    "quality_ok": quality["ok"],
                    "low_resolution": quality["low_resolution"],
                    "quality_terms": quality["quality_terms"],
                    "quality_reason": quality["reason"],
                }
            )
        top3 = scored[:3]
        usable_top3 = sum(1 for item in top3 if item["usable"])
        wrong_top3 = sum(1 for item in top3 if item["wrong_entity"])
        row["usable_top3_count"] = usable_top3
        row["wrong_entity_top3_count"] = wrong_top3
        row["usable_total"] = sum(1 for item in scored if item["usable"])
        row["wrong_entity_total"] = sum(1 for item in scored if item["wrong_entity"])
        row["candidate_count"] = len(scored)
        row["top3"] = top3

        # Research entity / research candidate guard.
        guard = case.get("research_guard")
        if isinstance(guard, dict):
            guard_ok, guard_reason, guard_details = evaluate_research_guard(guard, result.get("observed") or {})
            row["research_guard_ok"] = guard_ok
            row["research_guard_reason"] = guard_reason
            row["research_entity"] = guard_details.get("entity")
            row["research_candidate_count"] = guard_details.get("candidate_count")

        # Licence-aware ordering / top-licence checks.
        license_rules = case.get("licence_ordering")
        if isinstance(license_rules, dict):
            expected_top = str(license_rules.get("expected_top") or "known")
            accepted = {"open"} if expected_top == "open" else {"open", "conditional"}
            order_ok = bool(scored) and scored[0]["license_class"] in accepted
            order_reason = ""
            known_indices = [index for index, item in enumerate(scored) if item["license_known"]]
            if not scored:
                order_ok = False
                order_reason = "no candidates to evaluate licence ordering"
            elif not known_indices and expected_top in ("known", "open"):
                order_ok = False
                order_reason = "no open/CC licensed candidate found in the result list"
            elif not order_ok:
                order_reason = (
                    f"top candidate licence class {scored[0]['license_class']!r} does not satisfy "
                    f"expected_top={expected_top!r}"
                )
            elif known_indices and known_indices[0] > 0:
                first_known = known_indices[0]
                offenders = [item for item in scored[:first_known] if not item["license_known"]]
                if offenders:
                    order_ok = False
                    order_reason = (
                        f"{offenders[0]['license_class']}-licence candidate ranked above a known open/CC candidate"
                    )
            row["license_order_ok"] = order_ok
            row["license_order_reason"] = order_reason
            row["license_top_class"] = scored[0]["license_class"] if scored else None

        # Resolution / quality content checks.
        quality_constrained = bool(
            case.get("require_top_quality") or case.get("min_height") or case.get("quality_forbidden_terms")
        )
        if quality_constrained and top3:
            top_item = top3[0]
            row["top_pick_quality_ok"] = bool(top_item["quality_ok"] and not top_item["wrong_entity"])
            row["top_pick_height"] = top_item["height"]
            row["top_pick_quality_reason"] = (
                top_item["quality_reason"]
                if not top_item["quality_ok"]
                else ("wrong entity" if top_item["wrong_entity"] else "")
            )
            row["low_quality_top3_count"] = sum(1 for item in top3 if not item["quality_ok"])
            if case.get("require_top_quality"):
                row["quality_ok"] = row["top_pick_quality_ok"]
                row["quality_reason"] = row["top_pick_quality_reason"]

        # Confidence calibration / auto-download gating.
        gate_expectation = case.get("auto_download_expectation")
        if isinstance(gate_expectation, str) and gate_expectation in ("allow", "block"):
            try:
                min_confidence = float(case.get("min_confidence", 0.0))
            except (TypeError, ValueError):
                min_confidence = 0.0
            eligible = [
                item
                for item in scored
                if item["usable"]
                and not item["wrong_entity"]
                and item["quality_ok"]
                and item["confidence"] is not None
                and float(item["confidence"]) + 1e-9 >= min_confidence
            ]
            selected = eligible[0] if eligible else None
            row["auto_download_min_confidence"] = min_confidence
            row["auto_download_selected"] = (
                {"title": selected["title"], "confidence": selected["confidence"]}
                if selected
                else None
            )
            gate_ok = selected is not None if gate_expectation == "allow" else selected is None
            row["auto_download_gate_ok"] = gate_ok
            if not gate_ok:
                if gate_expectation == "allow":
                    row["auto_download_gate_reason"] = (
                        f"no usable/quality candidate reached min_confidence {min_confidence}"
                    )
                else:
                    row["auto_download_gate_reason"] = (
                        f"gate would auto-select {selected['title']!r} at confidence "
                        f"{selected['confidence']} (expected block below {min_confidence})"
                    )

        if behavior == NO_RESULT_BEHAVIOR:
            graceful = (
                result.get("status") == "ok"
                and result.get("exit_code") == 0
                and usable_top3 == 0
                and wrong_top3 == 0
            )
            row["no_result_graceful"] = graceful
            row["wrong_entity_top3"] = wrong_top3 > 0
            row["behavior_ok"] = graceful
            if not graceful:
                row["behavior_reason"] = (
                    f"no-result query not clean: status={result.get('status')} "
                    f"usable_top3={usable_top3} wrong_entity_top3={wrong_top3}"
                )
        else:
            row["top3_usable"] = bool(result.get("status") != "skipped" and usable_top3 > 0)
            row["wrong_entity_top3"] = wrong_top3 > 0
            ok, reason = check_find_behavior(case, result)
            failures: List[str] = []
            if not ok:
                failures.append(reason)
            if row.get("research_guard_ok") is False:
                failures.append("research guard: " + str(row.get("research_guard_reason") or "failed"))
            if row.get("license_order_ok") is False:
                failures.append("licence ordering: " + str(row.get("license_order_reason") or "failed"))
            if row.get("quality_ok") is False:
                failures.append("quality: " + str(row.get("quality_reason") or "failed"))
            if row.get("auto_download_gate_ok") is False:
                failures.append("confidence gate: " + str(row.get("auto_download_gate_reason") or "failed"))
            row["behavior_ok"] = not failures
            row["behavior_reason"] = "; ".join(failures)
    else:
        observed = result.get("observed") or {}
        expected_observed = case.get("expected_observed") or {}
        ok, reason = subset_match(expected_observed, observed)
        if result.get("status") != "ok":
            ok, reason = False, f"status={result.get('status')}"
        elif "exit_code" not in expected_observed and result.get("exit_code") not in (0, None):
            ok, reason = False, f"exit_code={result.get('exit_code')}"
        row["behavior_ok"] = ok
        row["behavior_reason"] = reason
        row["observed"] = observed
    return row


# --------------------------------------------------------------------------
# local loopback fixture checks (inspect / download commands)
# --------------------------------------------------------------------------

MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + (b"\x00" * 512)

FAKE_YTDLP = r'''#!__PYTHON__
import json, os, sys
from pathlib import Path
args_file = os.environ.get("FAKE_YTDLP_ARGS_FILE")
if args_file:
    try:
        Path(args_file).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
    except OSError:
        pass
if "--version" in sys.argv:
    print("fake-yt-dlp 1.0")
    sys.exit(0)
tmpl = sys.argv[sys.argv.index("-o") + 1]
out = Path(tmpl.split("%(title", 1)[0])
out.mkdir(parents=True, exist_ok=True)
info = {
    "title": "Fixture Clip",
    "id": "fixture1",
    "uploader": "Local fixture",
    "channel": "Local fixture",
    "duration": 18.0,
    "extractor_key": "Generic",
    "webpage_url": "http://127.0.0.1/fixture",
}
final = out / "Fixture Clip [fixture1].mp4"
final.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
print(str(final))
'''


def _handler_for(base_holder: Dict[str, str]) -> type:
    class FixtureHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:  # noqa: N802
            base = base_holder.get("base", "")
            routes = {
                "/static.html": (
                    200,
                    "text/html; charset=utf-8",
                    (
                        "<!doctype html><html><head><title>Static Video Demo</title>"
                        '<link rel="license" href="https://creativecommons.org/licenses/by/4.0/">'
                        "</head><body><video controls>"
                        '<source src="/clip.mp4" type="video/mp4"></video></body></html>'
                    ).encode("utf-8"),
                ),
                "/js.html": (
                    200,
                    "text/html; charset=utf-8",
                    (
                        "<!doctype html><html><head><title>JS Player Demo</title></head><body>"
                        '<div id="player"></div><script>var player = {"file": "'
                        + base
                        + '/clip.mp4", "title": "Fixture clip"};</script></body></html>'
                    ).encode("utf-8"),
                ),
                "/iframe.html": (
                    200,
                    "text/html; charset=utf-8",
                    (
                        "<!doctype html><html><head><title>Iframe Player Demo</title></head><body>"
                        '<iframe src="https://www.youtube.com/embed/abc123" allowfullscreen></iframe>'
                        "</body></html>"
                    ).encode("utf-8"),
                ),
                "/empty.html": (
                    200,
                    "text/html; charset=utf-8",
                    b"<!doctype html><html><head><title>Empty Page</title></head><body><p>No media here.</p></body></html>",
                ),
                "/rights.html": (
                    200,
                    "text/html; charset=utf-8",
                    (
                        "<!doctype html><html><head><title>Rights Statement Demo</title></head><body>"
                        '<div class="item-rights"><h3>Rights &amp; Access</h3>'
                        "<p>No known restrictions on publication.</p></div>"
                        '<video controls><source src="/clip.mp4" type="video/mp4"></video>'
                        "</body></html>"
                    ).encode("utf-8"),
                ),
                "/clip.mp4": (200, "video/mp4", MP4_BYTES),
            }
            status, ctype, body = routes.get(self.path.split("?", 1)[0], (404, "text/plain", b"not found"))
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return FixtureHandler


def run_cli_command(
    command: List[str], timeout: int, env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None
) -> Dict[str, Any]:
    popen_kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if cwd:
        popen_kwargs["cwd"] = cwd
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    started = time.monotonic()
    proc = subprocess.Popen(command, **popen_kwargs)
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:  # noqa: BLE001
                pass
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            stdout, stderr = "", ""
    latency_ms = round((time.monotonic() - started) * 1000.0, 1)
    return {
        "stdout": stdout or "",
        "stderr": stderr or "",
        "returncode": None if timed_out else proc.returncode,
        "timed_out": timed_out,
        "latency_ms": latency_ms,
    }


def _parse_json_output(proc: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    text = (proc.get("stdout") or "").strip()
    if not text:
        return None, "empty stdout"
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(data, dict):
        return None, "JSON root is not an object"
    return data, ""


def _fixture_env(tmpdir: Path, ytdlp_path: Optional[str] = None) -> Dict[str, str]:
    env = os.environ.copy()
    env["YT_DLP"] = ytdlp_path or str(tmpdir / "no-such-yt-dlp")
    env.pop("SOURCE_ANYTHING_YTDLP", None)
    env["SOURCE_ANYTHING_NO_INSTALL"] = "1"
    env["SOURCE_ANYTHING_CACHE"] = str(tmpdir / "cache")
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


def _run_local_check(
    case_id: str, sa_path: Path, base: str, tmp: Path, timeout: int, fixture_name: str
) -> Dict[str, Any]:
    env = _fixture_env(tmp)
    result: Dict[str, Any] = {
        "status": "ok",
        "exit_code": 0,
        "latency_ms": 0.0,
        "candidates": [],
        "errors": [],
        "observed": {},
        "note": "observed by running sa.py against local loopback HTTP fixtures (no external network)",
    }
    observed: Dict[str, Any] = {}
    total_latency = 0.0

    def run(args: List[str], run_env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        nonlocal total_latency
        proc = run_cli_command([sys.executable, str(sa_path)] + args, timeout, env=run_env or env, cwd=str(tmp))
        total_latency += float(proc.get("latency_ms") or 0.0)
        return proc

    def inspect_route(path: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], str]:
        proc = run(["inspect", base + path, "--json"])
        data, error = _parse_json_output(proc)
        if proc["timed_out"]:
            return proc, None, "inspect timed out"
        if data is None:
            return proc, None, f"inspect: {error}"
        pages = data.get("pages") or []
        if not pages:
            return proc, None, "inspect returned no pages"
        page = pages[0]
        return proc, page, ""

    if fixture_name == "page_static":
        proc, page, error = inspect_route("/static.html")
        if page is None:
            return dict(result, status="error", exit_code=proc.get("returncode"), latency_ms=total_latency, errors=[{"source": "fixture", "message": error}])
        cands = page.get("candidates") or []
        observed.update(
            {
                "title": page.get("title"),
                "license_url": page.get("license_url"),
                "media_kinds": sorted({str(c.get("kind")) for c in cands}),
                "candidate_paths": [urllib.parse.urlsplit(str(c.get("url") or "")).path for c in cands],
                "candidate_hosts": sorted({urllib.parse.urlsplit(str(c.get("url") or "")).hostname or "" for c in cands}),
            }
        )
        out_dir = tmp / "out_static"
        dl = run(["download", base + "/static.html", "--embedded", "--limit", "1", "--out", str(out_dir), "--json"])
        dl_data, dl_error = _parse_json_output(dl)
        downloads = (dl_data or {}).get("downloads") or []
        observed["downloaded"] = bool(dl_data) and dl["returncode"] == 0 and len(downloads) > 0
        observed["download_method"] = downloads[0].get("entry", {}).get("method") if downloads else None
        observed["manifest_written"] = (out_dir / "sources.json").is_file()
        observed["credits_written"] = (out_dir / "CREDITS.md").is_file()
        result["exit_code"] = 0 if (page and dl["returncode"] == 0) else 1
        if not dl_data:
            result["errors"].append({"source": "fixture", "message": f"download: {dl_error}"})
        result["observed"] = observed
    elif fixture_name == "page_js":
        proc, page, error = inspect_route("/js.html")
        if page is None:
            return dict(result, status="error", exit_code=proc.get("returncode"), latency_ms=total_latency, errors=[{"source": "fixture", "message": error}])
        cands = page.get("candidates") or []
        observed.update(
            {
                "title": page.get("title"),
                "license_url": page.get("license_url"),
                "media_kinds": sorted({str(c.get("kind")) for c in cands}),
                "candidate_paths": [urllib.parse.urlsplit(str(c.get("url") or "")).path for c in cands],
            }
        )
        result["exit_code"] = proc.get("returncode")
        result["observed"] = observed
    elif fixture_name == "page_iframe":
        proc, page, error = inspect_route("/iframe.html")
        if page is None:
            return dict(result, status="error", exit_code=proc.get("returncode"), latency_ms=total_latency, errors=[{"source": "fixture", "message": error}])
        cands = page.get("candidates") or []
        observed.update(
            {
                "title": page.get("title"),
                "license_url": page.get("license_url"),
                "media_kinds": sorted({str(c.get("kind")) for c in cands}),
                "candidate_paths": [urllib.parse.urlsplit(str(c.get("url") or "")).path for c in cands],
                "candidate_hosts": sorted({urllib.parse.urlsplit(str(c.get("url") or "")).hostname or "" for c in cands}),
            }
        )
        result["exit_code"] = proc.get("returncode")
        result["observed"] = observed
    elif fixture_name == "page_empty":
        proc, page, error = inspect_route("/empty.html")
        if page is None:
            return dict(result, status="error", exit_code=proc.get("returncode"), latency_ms=total_latency, errors=[{"source": "fixture", "message": error}])
        cands = page.get("candidates") or []
        observed.update(
            {
                "title": page.get("title"),
                "empty_candidates": len(cands) == 0,
                "note_present": bool(page.get("note")),
                "candidate_paths": [urllib.parse.urlsplit(str(c.get("url") or "")).path for c in cands],
            }
        )
        result["exit_code"] = proc.get("returncode")
        result["observed"] = observed
    elif fixture_name == "page_rights":
        proc, page, error = inspect_route("/rights.html")
        if page is None:
            return dict(result, status="error", exit_code=proc.get("returncode"), latency_ms=total_latency, errors=[{"source": "fixture", "message": error}])
        signal = page.get("license") if isinstance(page.get("license"), dict) else {}
        observed.update(
            {
                "title": page.get("title"),
                "license_url": page.get("license_url"),
                "license_label": signal.get("label"),
                "license_scope": signal.get("scope"),
                "license_confidence": signal.get("confidence"),
                "license_source": signal.get("source"),
                "license_rights_basis": signal.get("rights_basis"),
            }
        )
        out_dir = tmp / "out_rights"
        dl = run(
            [
                "download",
                base + "/rights.html",
                "--embedded",
                "--limit",
                "1",
                "--out",
                str(out_dir),
                "--json",
            ]
        )
        dl_data, dl_error = _parse_json_output(dl)
        downloads = (dl_data or {}).get("downloads") or []
        observed["downloaded"] = bool(dl_data) and dl["returncode"] == 0 and len(downloads) > 0
        observed["download_method"] = downloads[0].get("entry", {}).get("method") if downloads else None
        observed["credits_written"] = (out_dir / "CREDITS.md").is_file()
        manifest_path = out_dir / "sources.json"
        asset: Dict[str, Any] = {}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                assets = manifest.get("assets") or []
                asset = assets[0] if assets else {}
            except (OSError, ValueError):
                asset = {}
        observed["manifest_license_scope"] = asset.get("license_scope")
        observed["manifest_license_source"] = asset.get("license_source")
        observed["manifest_license_rights_basis"] = asset.get("license_rights_basis")
        result["exit_code"] = 0 if (page and dl["returncode"] == 0) else 1
        if not dl_data:
            result["errors"].append({"source": "fixture", "message": f"download: {dl_error}"})
        result["observed"] = observed
    elif fixture_name == "download_direct":
        out_dir = tmp / "out_direct"
        proc = run(["download", base + "/clip.mp4", "--out", str(out_dir), "--json"])
        data, error = _parse_json_output(proc)
        downloads = (data or {}).get("downloads") or []
        manifest_path = out_dir / "sources.json"
        disclaimer_ok = False
        rights_ok = False
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                assets = manifest.get("assets") or []
                rights_ok = bool(assets) and bool(assets[0].get("rights_note"))
                disclaimer_ok = "not legal clearance" in str(manifest.get("disclaimer") or "").lower()
            except (OSError, ValueError):
                pass
        observed.update(
            {
                "exit_code": proc.get("returncode"),
                "downloaded": bool(downloads),
                "method": downloads[0].get("entry", {}).get("method") if downloads else None,
                "manifest_written": manifest_path.is_file(),
                "credits_written": (out_dir / "CREDITS.md").is_file(),
                "rights_note_present": rights_ok,
                "disclaimer_present": disclaimer_ok,
            }
        )
        result["exit_code"] = proc.get("returncode")
        if data is None:
            result["errors"].append({"source": "fixture", "message": f"download: {error}"})
        result["observed"] = observed
    elif fixture_name == "download_section":
        if os.name == "nt":
            return dict(result, status="skipped", exit_code=None, latency_ms=0.0, note="fake yt-dlp section check skipped on Windows (POSIX shebang)")
        if not shutil.which("ffmpeg"):
            return dict(result, status="skipped", exit_code=None, latency_ms=0.0, note="section fixture check skipped: ffmpeg not on PATH")
        fake = tmp / "fake-yt-dlp"
        shebang = sys.executable if (len(sys.executable) < 110 and " " not in sys.executable) else "/usr/bin/env python3"
        fake.write_text(FAKE_YTDLP.replace("__PYTHON__", shebang), encoding="utf-8")
        fake.chmod(0o755)
        args_file = tmp / "fake-ytdlp-args.json"
        env2 = _fixture_env(tmp, str(fake))
        env2["FAKE_YTDLP_ARGS_FILE"] = str(args_file)
        out_dir = tmp / "out_section"
        proc = run(["download", base + "/clip.mp4", "--section", "00:04:25-00:04:43", "--out", str(out_dir), "--json", "--no-install"], run_env=env2)
        data, error = _parse_json_output(proc)
        downloads = (data or {}).get("downloads") or []
        recorded_args: List[str] = []
        if args_file.is_file():
            try:
                recorded_args = json.loads(args_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                recorded_args = []
        manifest_path = out_dir / "sources.json"
        manifest_section = None
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                assets = manifest.get("assets") or []
                manifest_section = assets[0].get("section") if assets else None
            except (OSError, ValueError):
                manifest_section = None
        observed.update(
            {
                "exit_code": proc.get("returncode"),
                "downloaded": bool(downloads),
                "method": downloads[0].get("entry", {}).get("method") if downloads else None,
                "section": downloads[0].get("entry", {}).get("section") if downloads else None,
                "section_forwarded": "--download-sections" in recorded_args
                and "*00:04:25-00:04:43" in recorded_args,
                "manifest_section_matches": manifest_section == "00:04:25-00:04:43",
                "manifest_written": manifest_path.is_file(),
            }
        )
        result["exit_code"] = proc.get("returncode")
        if data is None:
            result["errors"].append({"source": "fixture", "message": f"download: {error}"})
        result["observed"] = observed
    elif fixture_name == "section_missing_tools":
        out_dir = tmp / "out_missing"
        proc = run(["download", base + "/clip.mp4", "--section", "00:04:25-00:04:43", "--out", str(out_dir), "--json", "--no-install"])
        data, error = _parse_json_output(proc)
        errors = (data or {}).get("errors") or []
        message = " ".join(str(item.get("message") or "") for item in errors).lower()
        leftovers = []
        if out_dir.exists():
            leftovers = [p.name for p in out_dir.rglob("*") if p.is_file()]
        observed.update(
            {
                "exit_code": proc.get("returncode"),
                "failed_cleanly": proc.get("returncode") == 1 and data is not None and bool(errors),
                "error_mentions_ytdlp": "yt-dlp" in message,
                "downloaded_nothing": not leftovers,
            }
        )
        result["exit_code"] = proc.get("returncode")
        if data is None:
            result["errors"].append({"source": "fixture", "message": f"download: {error}"})
        result["observed"] = observed
    else:
        return dict(result, status="error", exit_code=None, latency_ms=0.0, errors=[{"source": "fixture", "message": f"unknown fixture check {fixture_name!r}"}])

    result["latency_ms"] = round(total_latency, 1)
    return result


def run_local_fixture_checks(sa_path: Path, timeout: int = 60) -> Dict[str, Dict[str, Any]]:
    """Run all loopback CLI behaviour checks and return case_id -> result mapping."""
    results: Dict[str, Dict[str, Any]] = {}
    holder: Dict[str, str] = {}
    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            pass

    server = QuietServer(("127.0.0.1", 0), _handler_for(holder))
    port = server.server_address[1]
    holder["base"] = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for fixture_name, case_id in FIXTURE_CHECK_IDS.items():
            tmp = Path(tempfile.mkdtemp(prefix=f"sa-eval-{fixture_name}-"))
            try:
                results[case_id] = _run_local_check(case_id, sa_path, holder["base"], tmp, timeout, fixture_name)
            except Exception as exc:  # noqa: BLE001
                results[case_id] = {
                    "status": "error",
                    "exit_code": None,
                    "latency_ms": None,
                    "candidates": [],
                    "errors": [{"source": "fixture", "message": f"{type(exc).__name__}: {exc}"}],
                    "observed": {},
                }
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return results


# --------------------------------------------------------------------------
# live mode
# --------------------------------------------------------------------------

def build_find_command(sa_path: Path, case: Dict[str, Any], args: argparse.Namespace) -> List[str]:
    command = [sys.executable, str(sa_path), "find", str(case["subject"])]
    flags = [str(flag) for flag in (case.get("query_flags") or [])]
    command.extend(flags)
    if "--sources" not in flags:
        command.extend(["--sources", str(args.live_sources)])
    if "--per-angle" not in flags:
        command.extend(["--per-angle", str(args.per_angle)])
    if "--open-limit" not in flags:
        command.extend(["--open-limit", str(args.open_limit)])
    command.extend(["--no-install", "--json"])
    return command


def run_live_case(sa_path: Path, case: Dict[str, Any], args: argparse.Namespace, env: Dict[str, str], tmp: Path) -> Dict[str, Any]:
    command = build_find_command(sa_path, case, args)
    proc = run_cli_command(command, int(args.timeout), env=env, cwd=str(tmp))
    result: Dict[str, Any] = {
        "status": "ok",
        "exit_code": proc.get("returncode"),
        "latency_ms": proc.get("latency_ms"),
        "candidates": [],
        "errors": [],
        "observed": {},
        "stderr_tail": (proc.get("stderr") or "").strip()[-300:],
    }
    if proc.get("timed_out"):
        result["status"] = "timeout"
        result["errors"] = [{"source": "eval-runner", "message": f"sa.py find timed out after {args.timeout}s"}]
        return result
    data, error = _parse_json_output(proc)
    if data is None:
        result["status"] = "error" if proc.get("returncode") != 0 else "invalid-json"
        message = error
        tail = (proc.get("stderr") or "").strip().splitlines()
        if tail:
            message += " | stderr: " + tail[-1][:200]
        result["errors"] = [{"source": "eval-runner", "message": message[:400]}]
        return result
    result["candidates"] = candidates_from_find_payload(data)
    result["errors"] = list(data.get("errors") or [])
    result["observed"] = observed_from_find_payload(data)
    result["youtube_searched"] = data.get("youtube_searched")
    result["open_searched"] = data.get("open_searched")
    if proc.get("returncode") != 0:
        result["status"] = "error"
    return result


def select_live_cases(cases: List[Dict[str, Any]], args: argparse.Namespace) -> List[Dict[str, Any]]:
    by_id = {case["id"]: case for case in cases}
    if args.ids:
        selected: List[Dict[str, Any]] = []
        unknown: List[str] = []
        for raw in args.ids.split(","):
            case_id = raw.strip()
            if not case_id:
                continue
            if case_id in by_id:
                selected.append(by_id[case_id])
            else:
                unknown.append(case_id)
        if unknown:
            raise SystemExit("unknown case id(s): " + ", ".join(unknown))
        return selected
    defaults = [case for case in cases if case.get("live_default") and case["live_needed"]]
    limit = max(1, int(args.limit))
    return defaults[:limit]


# --------------------------------------------------------------------------
# metrics + reports
# --------------------------------------------------------------------------

def _rate(numerator: int, denominator: int) -> Optional[float]:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _p95(values: List[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return ordered[index]


def compute_summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    evaluated = [row for row in rows if row.get("status") != "skipped"]
    skipped = [row for row in rows if row.get("status") == "skipped"]
    entity_find = [row for row in evaluated if row["expected_behavior"] in ENTITY_FIND_BEHAVIORS]
    no_result = [row for row in evaluated if row["expected_behavior"] == NO_RESULT_BEHAVIOR]
    wrong_denominator = [row for row in evaluated if row["expected_behavior"] in ENTITY_FIND_BEHAVIORS | {NO_RESULT_BEHAVIOR}]
    top3_hits = sum(1 for row in entity_find if row.get("top3_usable"))
    wrong_cases = sum(1 for row in wrong_denominator if row.get("wrong_entity_top3"))
    graceful_hits = sum(1 for row in no_result if row.get("no_result_graceful"))
    behavior_hits = sum(1 for row in evaluated if row.get("behavior_ok"))
    research_rows = [row for row in evaluated if row.get("research_guard_ok") is not None]
    license_order_rows = [row for row in evaluated if row.get("license_order_ok") is not None]
    quality_rows = [row for row in evaluated if row.get("quality_ok") is not None]
    confidence_rows = [row for row in evaluated if row.get("auto_download_gate_ok") is not None]
    error_cases = [row for row in evaluated if row.get("error_count", 0) > 0]
    source_error_count = sum(int(row.get("error_count") or 0) for row in evaluated)
    latencies = [float(row["latency_ms"]) for row in evaluated if isinstance(row.get("latency_ms"), (int, float))]
    latency_summary: Optional[Dict[str, Any]] = None
    if latencies:
        latency_summary = {
            "count": len(latencies),
            "mean_ms": round(statistics.mean(latencies), 1),
            "median_ms": round(statistics.median(latencies), 1),
            "p95_ms": round(_p95(latencies), 1),
            "max_ms": round(max(latencies), 1),
        }
    by_category: Dict[str, Any] = {}
    for category in sorted({row["category"] for row in rows}):
        cat_rows = [row for row in rows if row["category"] == category]
        cat_eval = [row for row in cat_rows if row.get("status") != "skipped"]
        cat_entity = [row for row in cat_eval if row["expected_behavior"] in ENTITY_FIND_BEHAVIORS]
        cat_wrong = [row for row in cat_eval if row["expected_behavior"] in ENTITY_FIND_BEHAVIORS | {NO_RESULT_BEHAVIOR}]
        by_category[category] = {
            "cases": len(cat_rows),
            "evaluated": len(cat_eval),
            "find_cases": len(cat_entity),
            "top3_usable": sum(1 for row in cat_entity if row.get("top3_usable")),
            "wrong_entity_cases": sum(1 for row in cat_wrong if row.get("wrong_entity_top3")),
            "no_result_cases": sum(1 for row in cat_eval if row["expected_behavior"] == NO_RESULT_BEHAVIOR),
            "no_result_graceful": sum(1 for row in cat_eval if row["expected_behavior"] == NO_RESULT_BEHAVIOR and row.get("no_result_graceful")),
            "behavior_ok": sum(1 for row in cat_eval if row.get("behavior_ok")),
        }
    by_behavior: Dict[str, Any] = {}
    for behavior in sorted({row["expected_behavior"] for row in rows}):
        b_rows = [row for row in rows if row["expected_behavior"] == behavior]
        b_eval = [row for row in b_rows if row.get("status") != "skipped"]
        by_behavior[behavior] = {
            "cases": len(b_rows),
            "evaluated": len(b_eval),
            "behavior_ok": sum(1 for row in b_eval if row.get("behavior_ok")),
        }
    return {
        "cases_total": len(rows),
        "cases_evaluated": len(evaluated),
        "cases_skipped": len(skipped),
        "cases_errored": sum(1 for row in evaluated if row.get("status") not in ("ok", None)),
        "find_cases": len(entity_find),
        "no_result_cases": len(no_result),
        "behavior_cases": sum(1 for row in evaluated if row["expected_behavior"] in BEHAVIOR_ONLY),
        "top3_usable_cases": top3_hits,
        "top3_usable_rate": _rate(top3_hits, len(entity_find)),
        "wrong_entity_cases": wrong_cases,
        "wrong_entity_denominator": len(wrong_denominator),
        "wrong_entity_rate": _rate(wrong_cases, len(wrong_denominator)),
        "no_result_graceful_cases": graceful_hits,
        "no_result_graceful_rate": _rate(graceful_hits, len(no_result)),
        "research_guard_cases": len(research_rows),
        "research_guard_passed": sum(1 for row in research_rows if row.get("research_guard_ok")),
        "research_guard_rate": _rate(
            sum(1 for row in research_rows if row.get("research_guard_ok")), len(research_rows)
        ),
        "license_order_cases": len(license_order_rows),
        "license_order_passed": sum(1 for row in license_order_rows if row.get("license_order_ok")),
        "license_order_rate": _rate(
            sum(1 for row in license_order_rows if row.get("license_order_ok")), len(license_order_rows)
        ),
        "quality_cases": len(quality_rows),
        "quality_passed": sum(1 for row in quality_rows if row.get("quality_ok")),
        "quality_pass_rate": _rate(
            sum(1 for row in quality_rows if row.get("quality_ok")), len(quality_rows)
        ),
        "quality_bad_top3_candidates": sum(
            int(row.get("low_quality_top3_count") or 0) for row in evaluated
        ),
        "confidence_gate_cases": len(confidence_rows),
        "confidence_gate_passed": sum(
            1 for row in confidence_rows if row.get("auto_download_gate_ok")
        ),
        "confidence_gate_rate": _rate(
            sum(1 for row in confidence_rows if row.get("auto_download_gate_ok")),
            len(confidence_rows),
        ),
        "behavior_passed": behavior_hits,
        "behavior_pass_rate": _rate(behavior_hits, len(evaluated)),
        "cases_with_source_errors": len(error_cases),
        "source_error_count": source_error_count,
        "latency": latency_summary,
        "by_category": by_category,
        "by_behavior": by_behavior,
    }


def _fmt_pct(rate: Optional[float]) -> str:
    if rate is None:
        return "n/a"
    return f"{rate * 100:.1f}%"


def _fmt_count_rate(hits: int, denominator: int, rate: Optional[float]) -> str:
    if denominator <= 0:
        return "n/a (0 cases)"
    return f"{_fmt_pct(rate)} ({hits}/{denominator})"


def _mode_description(mode: str, check_fixtures: bool) -> str:
    if mode == "offline":
        text = (
            "Offline fixture mode: candidates are hand-authored mock results for scorer/harness regression; "
            "they are NOT a measurement of live retrieval quality."
        )
        if check_fixtures:
            text += " Local-loopback CLI fixture checks replaced the supplied observations for the 8 behaviour cases."
        return text
    text = (
        "Live mode: actual `sa.py find` metadata searches (no downloads) with strict limits; "
        "results are time-sensitive and depend on network/upstream availability."
    )
    return text


def render_markdown(report: Dict[str, Any]) -> str:
    summary = report["summary"]
    lines: List[str] = []
    mode = report["mode"]
    title = "Source Anything evals report" + (" - offline fixture baseline" if mode == "offline" else " - live baseline")
    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"- **Mode:** {_mode_description(mode, bool(report.get('fixture_checks_ran')))}")
    lines.append(f"- **Generated (UTC):** {report['generated_at']}")
    dirty = report.get("dirty")
    dirty_label = "dirty working tree" if dirty else ("clean" if dirty is False else "cleanliness unknown")
    lines.append(f"- **Code commit:** `{report.get('commit', 'unknown')}` ({dirty_label})")
    lines.append(f"- **Environment:** Python {report.get('python')} on {report.get('platform')}")
    dataset = report.get("dataset") or {}
    lines.append(
        f"- **Dataset:** {dataset.get('cases', '?')} cases in `{dataset.get('path', '?')}` "
        f"(sha256 `{str(dataset.get('sha256', ''))[:12]}`)"
    )
    lines.append(f"- **Scorer:** `{report.get('scorer')}`")
    if mode == "live":
        config = report.get("config") or {}
        lines.append(
            "- **Live limits:** "
            f"timeout {config.get('timeout')}s/case, per-angle {config.get('per_angle')}, open-limit {config.get('open_limit')}, "
            f"rate-limit {config.get('rate_limit')}s, default sources `{config.get('live_sources')}`"
        )
        if report.get("ytdlp"):
            lines.append(f"- **yt-dlp:** `{report.get('ytdlp')}`")
    elif report.get("fixture_note"):
        lines.append(f"- **Fixture note:** {report['fixture_note']}")
    lines.append("")
    lines.append("## Headline metrics")
    lines.append("")
    lines.append("| Metric | Value | Definition |")
    lines.append("|---|---|---|")
    lines.append(
        f"| Top-3 usable rate | {_fmt_count_rate(summary['top3_usable_cases'], summary['find_cases'], summary['top3_usable_rate'])} "
        "| Find cases with at least one usable candidate in the top 3 |"
    )
    lines.append(
        f"| Wrong-entity rate (top 3) | {_fmt_count_rate(summary['wrong_entity_cases'], summary['wrong_entity_denominator'], summary['wrong_entity_rate'])} "
        "| Find + no-result cases with any forbidden wrong-entity candidate in the top 3 |"
    )
    lines.append(
        f"| No-result / graceful-failure rate | {_fmt_count_rate(summary['no_result_graceful_cases'], summary['no_result_cases'], summary['no_result_graceful_rate'])} "
        "| No-result cases that exit 0 with no usable and no wrong-entity candidate in the top 3 |"
    )
    lines.append(
        f"| Research guard pass rate | {_fmt_count_rate(summary['research_guard_passed'], summary['research_guard_cases'], summary['research_guard_rate'])} "
        "| Research cases whose resolved entity and downloadable research candidates match the subject and avoid forbidden wrong entities |"
    )
    lines.append(
        f"| Licence-order pass rate | {_fmt_count_rate(summary['license_order_passed'], summary['license_order_cases'], summary['license_order_rate'])} "
        "| Open-licence ordering cases where an open/CC candidate outranks unknown/platform candidates and sits on top |"
    )
    lines.append(
        f"| Quality gate pass rate | {_fmt_count_rate(summary['quality_passed'], summary['quality_cases'], summary['quality_pass_rate'])} "
        "| Quality-constrained cases whose top pick is not below min_height or matched by a quality-forbidden term |"
    )
    lines.append(
        f"| Confidence gate pass rate | {_fmt_count_rate(summary['confidence_gate_passed'], summary['confidence_gate_cases'], summary['confidence_gate_rate'])} "
        "| Auto-download gate cases where the simulated gate allows/blocks as expected at min_confidence |"
    )
    lines.append(
        f"| Behaviour pass rate | {_fmt_count_rate(summary['behavior_passed'], summary['cases_evaluated'], summary['behavior_pass_rate'])} "
        "| Evaluated cases matching expected CLI behaviour (pack/angles/sources, embedded extraction, download provenance) plus research/licence/quality/confidence guards |"
    )
    lines.append(
        f"| Source error count | {summary['source_error_count']} across {summary['cases_with_source_errors']} case(s) "
        "| Sum of CLI-reported error entries (plus runner timeouts/crashes); not averaged |"
    )
    latency = summary.get("latency")
    if latency:
        lines.append(
            f"| Latency (ms) | mean {latency['mean_ms']} · median {latency['median_ms']} · p95 {latency['p95_ms']} · max {latency['max_ms']} "
            f"| Wall-clock per evaluated case (n={latency['count']}) |"
        )
    else:
        lines.append("| Latency (ms) | n/a | Offline fixture mode carries no timing; live mode measures wall-clock per case |")
    lines.append(
        f"| Evaluated / skipped / errored | {summary['cases_evaluated']} / {summary['cases_skipped']} / {summary['cases_errored']} "
        f"of {summary['cases_total']} cases | Skipped cases are excluded from rate denominators |"
    )
    lines.append("")
    lines.append("## By category")
    lines.append("")
    lines.append("| Category | Evaluated | Top-3 usable (find) | Wrong-entity cases | No-result graceful | Behaviour pass |")
    lines.append("|---|---|---|---|---|---|")
    for category, stats in summary["by_category"].items():
        top3_cell = (
            f"{stats['top3_usable']}/{stats['find_cases']}" if stats["find_cases"] else "n/a"
        )
        noresult_cell = (
            f"{stats['no_result_graceful']}/{stats['no_result_cases']}" if stats["no_result_cases"] else "n/a"
        )
        lines.append(
            f"| {category} | {stats['evaluated']} | {top3_cell} | {stats['wrong_entity_cases']} | {noresult_cell} | "
            f"{stats['behavior_ok']}/{stats['evaluated']} |"
        )
    lines.append("")

    wrong_rows = [row for row in report["cases"] if row.get("wrong_entity_top3")]
    lines.append("## Wrong-entity hits in top 3")
    lines.append("")
    if wrong_rows:
        for row in wrong_rows:
            bad = [item["title"] for item in row.get("top3") or [] if item.get("wrong_entity")]
            lines.append(f"- `{row['id']}`: " + "; ".join(bad))
    else:
        lines.append("None.")
    lines.append("")

    miss_rows = [
        row
        for row in report["cases"]
        if row["expected_behavior"] in ENTITY_FIND_BEHAVIORS and not row.get("top3_usable")
    ]
    lines.append("## Find cases without a usable top-3 candidate")
    lines.append("")
    if miss_rows:
        for row in miss_rows:
            lines.append(
                f"- `{row['id']}` ({row['status']}): "
                + (row.get("behavior_reason") or f"{row.get('usable_top3_count', 0)} usable of {row.get('candidate_count', 0)} candidates")
            )
    else:
        lines.append("None.")
    lines.append("")

    lines.append("## No-result cases")
    lines.append("")
    noresult_rows = [row for row in report["cases"] if row["expected_behavior"] == NO_RESULT_BEHAVIOR]
    if noresult_rows:
        for row in noresult_rows:
            state = "graceful" if row.get("no_result_graceful") else "not clean"
            lines.append(f"- `{row['id']}`: {state} (status {row['status']}, usable top-3 {row.get('usable_top3_count', 0)}, wrong-entity top-3 {row.get('wrong_entity_top3_count', 0)})")
    else:
        lines.append("No no-result cases were evaluated in this run.")
    lines.append("")

    behavior_failures = [row for row in report["cases"] if not row.get("behavior_ok") and row.get("status") != "skipped"]
    lines.append("## Behaviour failures")
    lines.append("")
    if behavior_failures:
        for row in behavior_failures:
            lines.append(f"- `{row['id']}` ({row['expected_behavior']}): {row.get('behavior_reason') or 'failed'}")
    else:
        lines.append("None.")
    lines.append("")

    error_rows = [row for row in report["cases"] if row.get("error_count", 0) > 0]
    lines.append("## Source errors")
    lines.append("")
    if error_rows:
        for row in error_rows:
            for error in row.get("errors") or []:
                source = error.get("source") if isinstance(error, dict) else "error"
                message = error.get("message") if isinstance(error, dict) else str(error)
                lines.append(f"- `{row['id']}` [{source}]: {str(message)[:240]}")
    else:
        lines.append("None reported.")
    lines.append("")

    skipped_rows = [row for row in report["cases"] if row.get("status") == "skipped"]
    if skipped_rows:
        lines.append("## Skipped cases")
        lines.append("")
        for row in skipped_rows:
            lines.append(f"- `{row['id']}`: {row.get('behavior_reason') or 'skipped'}")
        lines.append("")

    guard_rows = [
        row
        for row in report["cases"]
        if row.get("research_guard_ok") is not None
        or row.get("license_order_ok") is not None
        or row.get("quality_ok") is not None
        or row.get("auto_download_gate_ok") is not None
    ]
    lines.append("## Research, licence, quality and confidence guards")
    lines.append("")
    if guard_rows:
        for row in guard_rows:
            notes: List[str] = []
            if row.get("research_guard_ok") is not None:
                notes.append(
                    "research guard: "
                    + ("pass" if row["research_guard_ok"] else "FAIL " + str(row.get("research_guard_reason") or ""))
                )
            if row.get("license_order_ok") is not None:
                notes.append(
                    f"licence order: top={row.get('license_top_class')} -> "
                    + ("pass" if row["license_order_ok"] else "FAIL " + str(row.get("license_order_reason") or ""))
                )
            if row.get("quality_ok") is not None:
                notes.append(
                    "quality: "
                    + ("pass" if row["quality_ok"] else "FAIL " + str(row.get("quality_reason") or ""))
                )
            if row.get("auto_download_gate_ok") is not None:
                notes.append(
                    "confidence gate: "
                    + ("pass" if row["auto_download_gate_ok"] else "FAIL " + str(row.get("auto_download_gate_reason") or ""))
                )
            lines.append(f"- `{row['id']}`: " + "; ".join(notes))
    else:
        lines.append("No guard cases were evaluated in this run.")
    lines.append("")

    lines.append("## How to read this")
    lines.append("")
    if mode == "offline":
        lines.append(
            "- These numbers score fixed, hand-authored mock candidates. They show that the harness and scorer behave "
            "as expected and give a deterministic regression baseline; they say nothing about live search quality."
        )
        lines.append(
            "- A wrong-entity hit needs a forbidden term without the exact expected entity; an unusable miss has no "
            "accepted alias in the top 3."
        )
        lines.append(
            "- Guard cases evaluate fixture metadata (research entity/candidates, licence class ordering, resolution and "
            "quality terms, confidence gate) to catch harness/scorer regressions; they are not live suitability claims."
        )
    else:
        lines.append(
            "- Live numbers are a real measurement of the commands above on the generated date, but the subset is small, "
            "search results drift daily and upstream APIs rate-limit. Treat them as a weather report, not a guarantee."
        )
        lines.append("- No media files are downloaded in live mode; only yt-dlp flat search metadata and open-source API results are read.")
    lines.append(
        "- Source Anything records licence signals only. Nothing here grants a licence or measures whether a clip is legally reusable."
    )
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Score Source Anything retrieval cases offline (fixtures) or live (bounded sa.py find runs).",
    )
    parser.add_argument("--mode", choices=("offline", "live"), default="offline", help="offline fixtures (default) or live bounded run")
    parser.add_argument("--cases", default=str(DEFAULT_CASES), help="cases JSONL path")
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES), help="offline fixture results JSON path")
    parser.add_argument("--out", help="Markdown report path (default: evals/report.md offline, evals/live-report.md live)")
    parser.add_argument("--json-out", help="JSON report path (default: evals/report.json offline, evals/live-report.json live)")
    parser.add_argument("--scorer", default="heuristic", help="'heuristic' or a Python file path (optionally path.py:function)")
    parser.add_argument("--check-fixtures", action="store_true", help="run sa.py inspect/download against local loopback HTTP fixtures")
    parser.add_argument("--ids", help="comma-separated case ids to run in live mode (overrides live_default selection)")
    parser.add_argument("--limit", type=int, default=10, help="max live_default cases to run in live mode (default: 10)")
    parser.add_argument("--timeout", type=int, default=120, help="per-command timeout in seconds (default: 120)")
    parser.add_argument("--per-angle", type=int, default=2, help="--per-angle passed to live find (default: 2)")
    parser.add_argument("--open-limit", type=int, default=3, help="--open-limit passed to live find (default: 3)")
    parser.add_argument("--live-sources", default="youtube,wikimedia,archive", help="--sources for live find when a case sets none")
    parser.add_argument("--yt-dlp", help="yt-dlp binary for live mode (sets YT_DLP for child sa.py calls)")
    parser.add_argument("--rate-limit", type=float, default=1.5, help="seconds to sleep between live cases (default: 1.5)")
    parser.add_argument("--fail-under-top3-usable", type=float, help="exit 1 if top-3 usable rate is below this")
    parser.add_argument("--max-wrong-entity-rate", type=float, help="exit 1 if wrong-entity rate is above this")
    parser.add_argument("--fail-under-behavior-pass", type=float, help="exit 1 if behaviour pass rate is below this")
    parser.add_argument("--fail-under-research-guard", type=float, help="exit 1 if research-guard pass rate is below this")
    parser.add_argument("--fail-under-license-order", type=float, help="exit 1 if open-licence ordering pass rate is below this")
    parser.add_argument("--fail-under-quality-pass", type=float, help="exit 1 if top-pick quality gate pass rate is below this")
    parser.add_argument("--fail-under-confidence-gate", type=float, help="exit 1 if confidence auto-download gate pass rate is below this")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    cases_path = Path(args.cases).expanduser().resolve()
    fixtures_path = Path(args.fixtures).expanduser().resolve()
    out_path = Path(args.out).expanduser().resolve() if args.out else (DEFAULT_OUT_OFFLINE if args.mode == "offline" else DEFAULT_OUT_LIVE)
    json_path = Path(args.json_out).expanduser().resolve() if args.json_out else (DEFAULT_JSON_OFFLINE if args.mode == "offline" else DEFAULT_JSON_LIVE)
    try:
        cases = load_cases(cases_path)
    except (OSError, ValueError) as exc:
        print(f"[evals] could not load cases: {exc}", file=sys.stderr)
        return 2
    try:
        scorer = load_scorer(args.scorer)
    except Exception as exc:  # noqa: BLE001
        print(f"[evals] could not load scorer: {exc}", file=sys.stderr)
        return 2
    if not SA.is_file():
        print(f"[evals] sa.py not found at {SA}", file=sys.stderr)
        return 2
    case_ids = {case["id"] for case in cases}
    if args.ids and args.mode == "offline":
        unknown = [raw.strip() for raw in args.ids.split(",") if raw.strip() and raw.strip() not in case_ids]
        if unknown:
            print("[evals] unknown case id(s): " + ", ".join(unknown), file=sys.stderr)
            return 2
    results: Dict[str, Dict[str, Any]] = {}
    fixture_note = ""
    fixture_checks_ran = False
    live_commands: List[Dict[str, Any]] = []
    selected_ids: List[str] = []
    ytdlp_used: Optional[str] = None
    commit, dirty = git_info()
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    if args.mode == "offline":
        try:
            fixture_doc = load_fixtures(fixtures_path)
        except (OSError, ValueError) as exc:
            print(f"[evals] could not load fixtures: {exc}", file=sys.stderr)
            return 2
        fixture_results = fixture_doc["results"]
        fixture_note = str(fixture_doc.get("note") or "")
        missing = [case["id"] for case in cases if case["id"] not in fixture_results]
        if missing:
            print("[evals] fixtures missing for case(s): " + ", ".join(missing), file=sys.stderr)
            return 2
        wanted_ids = {raw.strip() for raw in args.ids.split(",") if raw.strip()} if args.ids else set()
        offline_cases = [case for case in cases if not wanted_ids or case["id"] in wanted_ids]
        results = {case["id"]: fixture_results[case["id"]] for case in offline_cases}
        if args.check_fixtures:
            local = run_local_fixture_checks(SA, timeout=max(30, int(args.timeout)))
            fixture_checks_ran = True
            for case in offline_cases:
                fixture_name = case.get("local_fixture")
                if fixture_name and FIXTURE_CHECK_IDS.get(fixture_name) == case["id"] and case["id"] in local:
                    results[case["id"]] = local[case["id"]]
            fixture_note = (fixture_note + " " if fixture_note else "") + "Local-loopback CLI checks replaced the supplied observations for the behaviour cases."
        rows = [evaluate_case(case, results[case["id"]], scorer) for case in offline_cases]
        selected_ids = [case["id"] for case in offline_cases]
    else:
        selected = select_live_cases(cases, args)
        selected_ids = [case["id"] for case in selected]
        env = os.environ.copy()
        if args.yt_dlp:
            ytdlp_path = Path(args.yt_dlp).expanduser()
            if not ytdlp_path.exists():
                print(f"[evals] --yt-dlp path does not exist: {ytdlp_path}", file=sys.stderr)
                return 2
            env["YT_DLP"] = str(ytdlp_path)
            env.pop("SOURCE_ANYTHING_YTDLP", None)
            ytdlp_used = str(ytdlp_path)
        else:
            ytdlp_used = env.get("YT_DLP") or shutil.which("yt-dlp")
        env["SOURCE_ANYTHING_NO_INSTALL"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        tmp = Path(tempfile.mkdtemp(prefix="sa-eval-live-"))
        env["SOURCE_ANYTHING_CACHE"] = str(tmp / "cache")
        try:
            live_rows: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
            for index, case in enumerate(selected):
                if not case["live_needed"]:
                    continue
                result = run_live_case(SA, case, args, env, tmp)
                results[case["id"]] = result
                live_rows.append((case, result))
                live_commands.append(
                    {
                        "id": case["id"],
                        "command": build_find_command(SA, case, args),
                        "status": result["status"],
                        "latency_ms": result["latency_ms"],
                        "candidate_count": len(result["candidates"]),
                        "error_count": len(result["errors"]),
                    }
                )
                print(
                    f"[evals] live {index + 1}/{len(selected)} {case['id']}: {result['status']} "
                    f"({len(result['candidates'])} candidates, {len(result['errors'])} errors, {result['latency_ms']} ms)",
                    file=sys.stderr,
                )
                if index < len(selected) - 1 and args.rate_limit > 0:
                    time.sleep(float(args.rate_limit))
            if args.check_fixtures:
                local = run_local_fixture_checks(SA, timeout=max(30, int(args.timeout)))
                fixture_checks_ran = True
                for case in cases:
                    fixture_name = case.get("local_fixture")
                    if fixture_name and FIXTURE_CHECK_IDS.get(fixture_name) == case["id"] and case["id"] in local:
                        results[case["id"]] = local[case["id"]]
                        if case["id"] not in selected_ids:
                            selected_ids.append(case["id"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        row_cases = [case for case in cases if case["id"] in results]
        rows = [evaluate_case(case, results[case["id"]], scorer) for case in row_cases]
        # Preserve selected order first, then any extra fixture-check cases.
        order = {case_id: index for index, case_id in enumerate(selected_ids)}
        rows.sort(key=lambda row: (0, order[row["id"]]) if row["id"] in order else (1, row["id"]))

    summary = compute_summary(rows)
    report: Dict[str, Any] = {
        "schema": 1,
        "mode": args.mode,
        "generated_at": generated_at,
        "commit": commit,
        "dirty": dirty,
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "dataset": {
            "path": _display_path(cases_path),
            "cases": len(cases),
            "sha256": sha256_file(cases_path),
        },
        "fixtures": (
            {"path": _display_path(fixtures_path), "sha256": sha256_file(fixtures_path), "note": fixture_note}
            if args.mode == "offline"
            else None
        ),
        "fixture_note": fixture_note,
        "fixture_checks_ran": fixture_checks_ran,
        "scorer": getattr(scorer, "name", str(scorer)),
        "ytdlp": ytdlp_used,
        "config": {
            "ids": args.ids,
            "limit": args.limit,
            "timeout": args.timeout,
            "per_angle": args.per_angle,
            "open_limit": args.open_limit,
            "live_sources": args.live_sources,
            "rate_limit": args.rate_limit,
            "check_fixtures": bool(args.check_fixtures),
        },
        "summary": summary,
        "cases": rows,
    }
    if args.mode == "live":
        report["live_commands"] = live_commands
    markdown = render_markdown(report)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(markdown)
    with json_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    print(f"[evals] mode={args.mode} cases_evaluated={summary['cases_evaluated']} skipped={summary['cases_skipped']}")
    print(
        f"[evals] top3_usable={_fmt_count_rate(summary['top3_usable_cases'], summary['find_cases'], summary['top3_usable_rate'])} "
        f"wrong_entity={_fmt_count_rate(summary['wrong_entity_cases'], summary['wrong_entity_denominator'], summary['wrong_entity_rate'])} "
        f"no_result_graceful={_fmt_count_rate(summary['no_result_graceful_cases'], summary['no_result_cases'], summary['no_result_graceful_rate'])} "
        f"behaviour_pass={_fmt_count_rate(summary['behavior_passed'], summary['cases_evaluated'], summary['behavior_pass_rate'])} "
        f"source_errors={summary['source_error_count']}"
    )
    print(f"[evals] wrote {out_path} and {json_path}")

    failed_thresholds: List[str] = []
    if args.fail_under_top3_usable is not None:
        if summary["top3_usable_rate"] is None or summary["top3_usable_rate"] < args.fail_under_top3_usable:
            failed_thresholds.append(
                f"top3_usable_rate {summary['top3_usable_rate']} < {args.fail_under_top3_usable}"
            )
    if args.max_wrong_entity_rate is not None:
        if summary["wrong_entity_rate"] is None or summary["wrong_entity_rate"] > args.max_wrong_entity_rate:
            failed_thresholds.append(
                f"wrong_entity_rate {summary['wrong_entity_rate']} > {args.max_wrong_entity_rate}"
            )
    if args.fail_under_behavior_pass is not None:
        if summary["behavior_pass_rate"] is None or summary["behavior_pass_rate"] < args.fail_under_behavior_pass:
            failed_thresholds.append(
                f"behavior_pass_rate {summary['behavior_pass_rate']} < {args.fail_under_behavior_pass}"
            )
    guard_thresholds = (
        ("research_guard_rate", args.fail_under_research_guard),
        ("license_order_rate", args.fail_under_license_order),
        ("quality_pass_rate", args.fail_under_quality_pass),
        ("confidence_gate_rate", args.fail_under_confidence_gate),
    )
    for metric_name, threshold in guard_thresholds:
        if threshold is not None:
            value = summary.get(metric_name)
            if value is None or value < threshold:
                failed_thresholds.append(f"{metric_name} {value} < {threshold}")
    if failed_thresholds:
        for item in failed_thresholds:
            print(f"[evals] threshold failed: {item}", file=sys.stderr)
        return 1
    return 0


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


if __name__ == "__main__":
    sys.exit(main())

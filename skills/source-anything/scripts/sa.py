#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""sa.py - proactive find, inspect and download toolkit for Source Anything.

Self-contained (Python 3.9+ standard library; no browser automation by default):

  find      Search YouTube + keyless open archives, grouped by shot angles.
            Optionally download the best candidates and write provenance.
  research  Resolve a subject via Wikipedia/Wikidata and probe official sites
            for press/media pages, sitemaps, feeds and embedded media.
  download  Download direct media, yt-dlp-supported sites, or media embedded
            in a web page (Open Graph, JSON-LD, <video>, player configs, iframes).
            --render opts into the optional Playwright/Obscura browser fallback.
  inspect   Show embedded/direct media candidates on a page without downloading.
  discover  Search/crawl the open web from provider results or URLs you found; rank media.
  preview   Extract real frames into contact sheets and mechanical pixel checks.
  review    Record a visual verdict for a downloaded asset's contact sheet.
  doctor    Check Python, yt-dlp and ffmpeg availability.

yt-dlp is the only external program used for sites that need it. If it is not
installed, sa.py can fetch the official release binary into the user cache.
ffmpeg is optional; it enables merged 1080p downloads and --section clipping.
--render is optional and never needed for normal use; see
references/optional-browser.md and browser_fetch.py.

Source Anything is a sourcing tool only. It grants no licence to any footage.
The user is responsible for determining and obtaining any permissions and for
complying with copyright, platform terms and all applicable law.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import browser_fetch  # noqa: E402  (optional render backend; imports no third-party packages at module load)
import discover  # noqa: E402
import embed  # noqa: E402  (local module next to this script)
import licensing  # noqa: E402
import partial  # noqa: E402
import research  # noqa: E402
import scout  # noqa: E402
import verify  # noqa: E402
import visual  # noqa: E402

VERSION = "0.3.0"
OPEN_SOURCES = ("wikimedia", "openverse", "archive", "nasa")
STOCK_SOURCES = tuple(getattr(scout, "STOCK_SOURCES", ()))
ALL_FIND_SOURCES = ("youtube",) + OPEN_SOURCES
ALL_FIND_SOURCE_CHOICES = ALL_FIND_SOURCES + STOCK_SOURCES
SOURCE_ALIASES = {
    "commons": "wikimedia",
    "ia": "archive",
    "internetarchive": "archive",
    "yt": "youtube",
}
PACKS: dict[str, list[str]] = {
    "generic": [
        "highlights",
        "best moments",
        "skills",
        "celebration",
        "interview",
        "behind the scenes",
        "slow motion",
        "iconic moments",
    ],
    "motorsport": [
        "onboard",
        "overtakes",
        "pole lap",
        "podium celebration",
        "helmet",
        "race start",
        "interview",
        "title win",
    ],
    "cricket": [
        "batting",
        "bowling",
        "wicket",
        "six",
        "century celebration",
        "crowd",
        "interview",
        "training",
    ],
    "football": [
        "goals",
        "skills",
        "celebration",
        "crowd",
        "interview",
        "training",
        "press conference",
    ],
    "american-football": [
        "touchdowns",
        "catches",
        "celebration",
        "interview",
        "draft highlights",
        "mic'd up",
    ],
    "rugby": ["tries", "big hits", "celebration", "interview", "scrum", "crowd"],
    "basketball": [
        "dunks",
        "three pointers",
        "celebration",
        "crossover",
        "interview",
        "crowd",
    ],
    "broll": [
        "city street",
        "rain",
        "neon",
        "night",
        "crowd",
        "hands",
        "aerial",
        "traffic",
        "slow motion",
        "coffee",
    ],
}
RIGHTS_NOTE = (
    "Licence signal recorded only; Source Anything grants no licence. The user is "
    "responsible for verifying rights, obtaining any needed permissions, and "
    "complying with applicable terms and law."
)
NO_LICENSE = "Not detected — verify on source page; user responsible for clearance"
DETECTED_LICENSE = "Licence link detected on page — verify and follow its terms"
PROJECT_URL = "https://github.com/spaxe-dev/source-anything"


def _contact_fragment() -> str:
    contact = os.environ.get("SOURCE_ANYTHING_CONTACT", "").strip()
    return f"contact: {contact}" if contact else f"+{PROJECT_URL}"


def _generic_user_agent() -> str:
    override = (os.environ.get("SOURCE_ANYTHING_UA") or "").strip()
    if override:
        return override
    return f"source-anything/{VERSION} (open-source sourcing tool; {_contact_fragment()})"


def _media_user_agent() -> str:
    """Descriptive, policy-compliant media UA; never a spoofed browser string."""
    override = (os.environ.get("SOURCE_ANYTHING_WEB_UA") or os.environ.get("SOURCE_ANYTHING_UA") or "").strip()
    if override:
        return override
    return f"source-anything/{VERSION} (media sourcing CLI; {_contact_fragment()})"


GENERIC_UA = _generic_user_agent()
MEDIA_UA = _media_user_agent()
_INITIAL_MEDIA_UA = MEDIA_UA


def _effective_media_ua() -> str:
    if MEDIA_UA != _INITIAL_MEDIA_UA:
        return MEDIA_UA
    return _media_user_agent()
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff", ".svg")
DIRECT_DOWNLOAD_EXTS = embed.DIRECT_EXTS + IMAGE_EXTS
CONTENT_TYPE_EXT = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-m4v": ".m4v",
    "video/ogg": ".ogv",
    "application/ogg": ".ogv",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/tiff": ".tif",
    "application/vnd.apple.mpegurl": ".m3u8",
    "application/x-mpegurl": ".m3u8",
    "application/dash+xml": ".mpd",
}
PACK_SUFFIX_RE = re.compile(
    r"^(.*?)(?:'s|’s)?\s+(?:best|top)\s+(?:shots|moments|clips|highlights)$",
    re.IGNORECASE,
)
URL_SAFE_CHARS = ":/?&=#%+;,@[]!$'()*~-._"
PLATFORM_EXTRACTORS = {
    "Youtube",
    "YoutubeTab",
    "YoutubePlaylist",
    "YoutubeRecommended",
    "YoutubeSearchURL",
    "YoutubeYtBe",
    "Vimeo",
    "VimeoOndemand",
    "Dailymotion",
    "Twitch",
    "TwitchVod",
    "Facebook",
    "Instagram",
    "TikTok",
    "Twitter",
    "Bilibili",
    "Rumble",
    "ArchiveOrg",
    "InternetArchive",
}


DIRECT_RETRIES = 3
DIRECT_BACKOFF = 0.5
DIRECT_MAX_BACKOFF = 8.0
DIRECT_MAX_RETRY_AFTER = 30.0
_RETRYABLE_HTTP_STATUS = {408, 425, 429}
FIND_DEFAULT_MAX_DURATION = 1800
FIND_DEFAULT_TOTAL_MB = 500
DOWNLOAD_DEFAULT_MAX_DURATION = 0
DEFAULT_MAX_HEIGHT = 1080
DEFAULT_MAX_MB = 0
YTDLP_TRANSIENT_RETRIES = 1
YTDLP_RETRY_BACKOFF = 1.0
_YTDLP_RETRYABLE_HTTP_STATUS = {403, 408, 425, 429} | set(range(500, 600))


class DownloadLimitError(RuntimeError):
    """A download exceeded --max-mb and its partial output was removed."""


class DurationLimitError(RuntimeError):
    """A download exceeded --max-duration and its output was removed."""


class SourceAnythingInterrupted(KeyboardInterrupt):
    """Raised by the CLI SIGINT/SIGTERM handler so cleanup/finally blocks run."""

    def __init__(self, signum: Optional[int] = None):
        self.signum = signum
        super().__init__(f"interrupted by signal {signum}" if signum else "interrupted")


def _interrupt_signal_handler(signum: Any, frame: Any) -> None:
    raise SourceAnythingInterrupted(int(signum) if isinstance(signum, int) else None)


@contextlib.contextmanager
def _install_signal_handlers():
    """Install SIGINT/SIGTERM handlers for the CLI call and restore afterwards."""
    previous: dict[Any, Any] = {}
    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _interrupt_signal_handler)
        except (ValueError, OSError, RuntimeError):
            previous.pop(sig, None)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError, RuntimeError):
                pass


def _signal_name(signum: Any) -> str:
    try:
        return signal.Signals(int(signum)).name
    except (TypeError, ValueError):
        return "SIGINT"


def _interrupted_exit_code(exc: BaseException) -> int:
    signum = getattr(exc, "signum", None)
    if isinstance(signum, int):
        return 128 + signum
    return 130


def _is_partial_artifact_name(name: str) -> bool:
    lowered = (name or "").lower()
    return (
        lowered.endswith(".part")
        or ".part-frag" in lowered
        or ".part." in lowered
        or lowered.endswith(".ytdl")
    )


_CLEANED_PARTIALS: list[str] = []
_CLEANUP_MAX_FILES = 5000
_CLEANUP_MAX_DEPTH = 4


def _record_cleaned_partials(target_dir: Any, paths: Any) -> None:
    directory = Path(target_dir).expanduser()
    try:
        directory_resolved = directory.resolve()
    except OSError:
        directory_resolved = directory
    for path in paths or []:
        candidate = Path(path)
        try:
            name = candidate.resolve().relative_to(directory_resolved).as_posix()
        except (ValueError, OSError):
            name = candidate.name
        if name and name not in _CLEANED_PARTIALS:
            _CLEANED_PARTIALS.append(name)


def _drain_cleaned_partials() -> list[str]:
    names = list(_CLEANED_PARTIALS)
    _CLEANED_PARTIALS.clear()
    return names


def _cleanup_stale_parts(target_dir: Any) -> list[str]:
    """Remove leftover partial download artifacts recursively (bounded depth/files)."""
    directory = Path(target_dir).expanduser()
    removed: list[str] = []
    try:
        directory_resolved = directory.resolve()
    except OSError:
        return removed
    if not directory.is_dir():
        return removed
    seen = 0
    for raw_root, dirnames, filenames in os.walk(directory, topdown=True, followlinks=False):
        root = Path(raw_root)
        try:
            rel_root = root.resolve().relative_to(directory_resolved)
        except (ValueError, OSError):
            dirnames[:] = []
            continue
        depth = len(rel_root.parts)
        if depth >= _CLEANUP_MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(name for name in dirnames if not (root / name).is_symlink())
        for filename in sorted(filenames):
            seen += 1
            if seen > _CLEANUP_MAX_FILES:
                return sorted(removed)
            if not _is_partial_artifact_name(filename):
                continue
            path = root / filename
            if path.is_symlink():
                continue
            try:
                path.unlink()
                removed.append(path.relative_to(directory).as_posix())
            except OSError:
                pass
    return sorted(removed)


def _resolve_find_out_dir(subject: str, out_dir: Any) -> Path:
    if out_dir:
        return Path(out_dir).expanduser().resolve()
    return (Path.cwd() / "footage" / (slugify(subject) or "subject")).resolve()


class DirectDownloadError(RuntimeError):
    """A failed direct-media fetch.

    ``fallback`` says whether yt-dlp could plausibly do better (for example a
    hotlink-protected URL or an HTML page served at a media URL). Size-cap,
    empty-file, 404/410 and scheme errors must never trigger a fallback.
    """

    def __init__(self, message: str, *, fallback: bool = False, status: Optional[int] = None):
        super().__init__(message)
        self.fallback = fallback
        self.status = status


def _direct_error_message(exc: Any) -> str:
    text = str(exc).strip()
    prefix = "direct download failed:"
    if text.startswith(prefix):
        remainder = text[len(prefix):].strip()
        return f"{prefix} {remainder}".strip() if remainder else prefix.rstrip(":")
    return f"{prefix} {text}" if text else prefix.rstrip(":")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr, flush=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def slugify(text: str, max_len: int = 60) -> str:
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:max_len].strip("-") or "media"


def human_duration(seconds: Any) -> str:
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "?"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def human_count(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "?"
    if number >= 1_000_000_000:
        return f"{number / 1_000_000_000:.1f}B"
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K"
    return str(number)


def human_bytes(value: Any) -> str:
    """Compact byte size label for budget/size summaries."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    if number < 0:
        return "?"
    if number >= 1024 ** 3:
        return f"{number / (1024 ** 3):.2f} GB"
    if number >= 1024 ** 2:
        return f"{number / (1024 ** 2):.1f} MB"
    if number >= 1024:
        return f"{number / 1024:.0f} KB"
    return f"{int(number)} B"


def parse_min_height(value: Any) -> Any:
    """argparse type for --min-height: 'auto' or a non-negative integer."""
    if value is None:
        return verify.AUTO_MIN_HEIGHT
    text = str(value).strip().lower()
    if not text or text == verify.AUTO_MIN_HEIGHT:
        return verify.AUTO_MIN_HEIGHT
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "--min-height must be 'auto' or a non-negative integer (e.g. 1080, 720, 480, 0)"
        ) from None
    if number < 0:
        raise argparse.ArgumentTypeError("--min-height must be 'auto' or a non-negative integer")
    return number


def _estimate_bitrate_kbps(height: Any, width: Any = None) -> Optional[int]:
    effective = 0.0
    try:
        h = float(height or 0)
        w = float(width or 0)
    except (TypeError, ValueError):
        return None
    if h > 0:
        effective = h
    elif w > 0:
        effective = w * 9.0 / 16.0
    if effective <= 0:
        return None
    if effective >= 2160:
        return 16000
    if effective >= 1440:
        return 8000
    if effective >= 1080:
        return 4500
    if effective >= 720:
        return 2500
    if effective >= 480:
        return 1000
    return 600


def estimate_size_bytes(
    *,
    duration: Any = None,
    width: Any = None,
    height: Any = None,
    bitrate_kbps: Any = None,
    size_bytes: Any = None,
    filesize_bytes: Any = None,
) -> dict:
    """Project media bytes from declared size/bitrate/duration before fetching.

    Returns ``{"bytes": int | None, "source": str | None}``. Projections are
    heuristic estimates used only for the find auto-download budget/dry-run;
    explicit downloads remain unlimited unless --max-mb/--max-duration is set.
    """
    for key, value in (("declared size metadata", size_bytes), ("yt-dlp filesize metadata", filesize_bytes)):
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return {"bytes": int(round(number)), "source": key}
    try:
        seconds = float(duration)
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds <= 0:
        return {"bytes": None, "source": None}
    try:
        kbps = float(bitrate_kbps)
    except (TypeError, ValueError):
        kbps = 0.0
    if kbps > 0:
        return {
            "bytes": int(round(kbps * 1000.0 / 8.0 * seconds)),
            "source": f"duration {seconds:g}s x {kbps:g} kbps metadata",
        }
    estimated_kbps = _estimate_bitrate_kbps(height, width)
    if not estimated_kbps:
        return {"bytes": None, "source": None}
    return {
        "bytes": int(round(estimated_kbps * 1000.0 / 8.0 * seconds)),
        "source": f"duration {seconds:g}s x {estimated_kbps} kbps height estimate",
    }


def _candidate_size_estimate(candidate: dict) -> dict:
    quality = candidate.get("quality") if isinstance(candidate.get("quality"), dict) else {}
    resolution = quality.get("resolution") if isinstance(quality.get("resolution"), dict) else {}
    return estimate_size_bytes(
        duration=candidate.get("duration"),
        width=resolution.get("width") or candidate.get("width"),
        height=resolution.get("height") or candidate.get("height"),
        bitrate_kbps=candidate.get("bitrate_kbps"),
        size_bytes=candidate.get("size_bytes"),
        filesize_bytes=candidate.get("filesize_bytes"),
    )


def _open_result_size_estimate(result: dict) -> dict:
    return estimate_size_bytes(
        duration=result.get("duration"),
        width=result.get("width"),
        height=result.get("height"),
        bitrate_kbps=result.get("bitrate_kbps"),
        size_bytes=result.get("size_bytes"),
    )


def _research_size_estimate(candidate: dict) -> dict:
    size = estimate_size_bytes(
        duration=candidate.get("duration"),
        width=candidate.get("width"),
        height=candidate.get("height"),
        size_bytes=candidate.get("size_bytes") or candidate.get("size") or candidate.get("content_length"),
    )
    if size.get("bytes") and candidate.get("size_source"):
        size["source"] = str(candidate.get("size_source"))
    return size


RESEARCH_SIZE_PROBE_TIMEOUT = 8.0
RESEARCH_PAGE_RESOLVE_TIMEOUT = 12
_RESEARCH_AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus")
_RESEARCH_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif")


def _parse_content_range_total(value: Any) -> Optional[int]:
    match = re.match(r"\s*bytes\s+\d+-\d+/(\d+)\s*$", str(value or ""), re.I)
    if not match:
        return None
    try:
        total = int(match.group(1))
    except ValueError:
        return None
    return total if total > 0 else None


def _probe_remote_size(url: str, timeout: float = RESEARCH_SIZE_PROBE_TIMEOUT) -> dict:
    """Bounded HEAD (then Range GET) Content-Length probe for planning budgets."""
    result: dict = {"bytes": None, "source": None, "content_type": None, "final_url": None, "error": None}
    if not _is_http_url(url):
        result["error"] = "not an http(s) URL"
        return result
    headers_base = {"User-Agent": research._user_agent(), "Accept": "*/*"}
    last_error: Optional[str] = None
    for method in ("HEAD", "RANGE"):
        headers = dict(headers_base)
        if method == "RANGE":
            headers["Range"] = "bytes=0-0"
        request = urllib.request.Request(url, headers=headers, method="HEAD" if method == "HEAD" else "GET")
        try:
            with urllib.request.urlopen(request, timeout=float(timeout)) as response:
                result["final_url"] = response.geturl()
                ctype = response.headers.get("Content-Type")
                if ctype:
                    result["content_type"] = ctype
                content_range = response.headers.get("Content-Range")
                content_length = response.headers.get("Content-Length")
                total = _parse_content_range_total(content_range) if method == "RANGE" else None
                if total is not None:
                    result["bytes"] = total
                    result["source"] = "HTTP Content-Range total"
                    return result
                if method == "HEAD" and content_length:
                    try:
                        length = int(str(content_length).strip())
                    except ValueError:
                        length = 0
                    if length > 0:
                        result["bytes"] = length
                        result["source"] = "HTTP Content-Length header"
                        return result
                if method == "HEAD" and not content_length:
                    last_error = "HEAD response has no Content-Length"
                    continue
                if method == "RANGE" and not total:
                    last_error = "Range response has no Content-Range total"
                    break
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            last_error = f"HTTP {status}"
            if method == "HEAD" and status in (400, 403, 405, 406, 501):
                continue
            break
        except Exception as exc:  # noqa: BLE001
            last_error = _summarize_exception(exc, 180)
            break
    result["error"] = last_error
    return result


def _research_candidate_priority(candidate: dict) -> tuple:
    """Prioritise direct video/audio media over embeds, images, pages and galleries."""
    kind = str(candidate.get("kind") or "").lower()
    media_kind = str(candidate.get("media_kind") or "").lower()
    category = str(candidate.get("category") or "").lower()
    gallery = category in ("gallery", "galleries", "assets", "image", "images")
    if kind in ("media", "stream"):
        if media_kind == "image":
            return (3 if gallery else 2, 0)
        return (0, 0)
    if kind == "embed":
        return (1, 0)
    if kind == "page":
        return (4 if gallery else 3, 0)
    return (5, 0)


def _resolve_research_page_candidate(candidate: dict) -> dict:
    """Resolve one page candidate to direct/stream media via bounded static HTML extraction."""
    url = str(candidate.get("url") or "")
    if not _is_http_url(url):
        return {"resolved": None, "reason": "page URL is not http(s)"}
    try:
        final_url, html_text = embed.fetch_html(
            url, timeout=RESEARCH_PAGE_RESOLVE_TIMEOUT, max_bytes=2_000_000
        )
    except Exception as exc:  # noqa: BLE001
        return {"resolved": None, "reason": f"page fetch failed: {_summarize_exception(exc, 160)}"}
    try:
        extracted = embed.extract_embedded(html_text, final_url) or {}
    except Exception as exc:  # noqa: BLE001
        return {"resolved": None, "reason": f"embedded extraction failed: {_summarize_exception(exc, 160)}"}
    chosen: Optional[tuple[str, dict]] = None
    for embedded in extracted.get("candidates") or []:
        if not isinstance(embedded, dict):
            continue
        ekind = str(embedded.get("kind") or "").lower()
        if ekind not in ("direct", "stream"):
            continue
        eurl = research.canonical_url(str(embedded.get("url") or ""))
        if not eurl or _is_login_or_challenge_url(eurl):
            continue
        chosen = (ekind, embedded)
        break
    if not chosen:
        return {
            "resolved": None,
            "reason": "no direct/stream embedded media found in page HTML",
        }
    ekind, embedded = chosen
    eurl = research.canonical_url(str(embedded.get("url") or "")) or str(embedded.get("url") or "")
    path = urllib.parse.urlsplit(eurl).path.lower()
    ext = Path(path).suffix.lower()
    is_stream = ekind == "stream" or ext in embed.STREAM_EXTS
    media_kind = (
        "audio" if ext in _RESEARCH_AUDIO_EXTS
        else "image" if ext in _RESEARCH_IMAGE_EXTS
        else "video"
    )
    derived = dict(candidate)
    derived.update(
        {
            "url": eurl,
            "kind": "stream" if is_stream else "media",
            "extension": ext or None,
            "media_kind": media_kind,
            "download_mode": "auto",
            "downloadable": True,
            "resolved_from_page": url,
            "embedded_source": str(embedded.get("source") or "embedded"),
            "auto_download": True,
            "role": "download_candidate",
            "auto_download_reason": None,
        }
    )
    if extracted.get("title") and not derived.get("title"):
        derived["title"] = _one_line(extracted.get("title"), 180)
    reason = str(derived.get("reason") or "").strip()
    extra = f"resolved embedded media from page {url} ({embedded.get('source') or 'embedded'})"
    derived["reason"] = _one_line((reason + "; " if reason else "") + extra, 360)
    derived["page_title"] = _one_line(extracted.get("title") or candidate.get("page_title") or "", 180) or candidate.get("page_title")
    return {"resolved": derived, "reason": None}


def _resolution_gate_reason(label: str, min_height: int, *, archive_hint: bool = True) -> str:
    reason = f"resolution {label} below --min-height {int(min_height)}px"
    if archive_hint and int(min_height) > verify.ARCHIVE_MIN_HEIGHT:
        reason += "; use --min-height 480 (or 720) for archive footage"
    return reason


def print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _one_line(text: Any, max_len: int = 0) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def _encode_url(url: str) -> str:
    """Percent-encode spaces/control/non-ASCII characters without double-encoding."""
    return urllib.parse.quote((url or "").strip(), safe=URL_SAFE_CHARS)


def _verbose_enabled() -> bool:
    return os.environ.get("SOURCE_ANYTHING_VERBOSE", "").strip().lower() in ("1", "true", "yes", "on")


def _verbose_log(label: str, text: Any, *, limit: int = 4000) -> None:
    """Print raw diagnostics only when SOURCE_ANYTHING_VERBOSE is enabled."""
    if not _verbose_enabled():
        return
    body = str(text or "").strip()
    if not body:
        return
    if len(body) > limit:
        body = body[-limit:]
    eprint(f"[sa] verbose {label}:\n{body}")


def _summarize_error_text(value: Any, max_len: int = 300) -> str:
    """Collapse multi-line/traceback output into one concise error line."""
    text = str(value or "")
    kept: list[str] = []
    in_traceback = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("Traceback (most recent call last):"):
            if kept:
                # Keep the concise message that came before an attached traceback.
                break
            in_traceback = True
            continue
        if in_traceback:
            if raw.startswith((" ", "\t")) or stripped.startswith('File "'):
                continue
            if stripped.startswith(
                ("During handling of the above exception", "The above exception was the direct cause")
            ):
                continue
            in_traceback = False
        if stripped.startswith(
            (
                'File "',
                "During handling of the above exception",
                "The above exception was the direct cause",
            )
        ):
            continue
        kept.append(stripped)
    if not kept:
        return ""
    error_lines = [line for line in kept if re.search(r"\bERROR:\b", line)]
    line = error_lines[-1] if error_lines else kept[-1]
    return _one_line(line, max_len)


def _summarize_ytdlp_error(stderr: str, stdout: str = "", returncode: int = 1) -> str:
    summary = _summarize_error_text(stderr, 300)
    if not summary or summary.lower().startswith("exit code"):
        summary = _summarize_error_text(stdout, 300) or summary
    return summary or f"exit code {returncode}"


def _summarize_exception(exc: BaseException, max_len: int = 400) -> str:
    summary = _summarize_error_text(str(exc), max_len)
    if summary:
        return summary
    return type(exc).__name__


# -- filenames -------------------------------------------------------------

_FILENAME_EXT_RE = re.compile(
    r"\.(?:mp4|webm|mov|m4v|ogv|mkv|avi|mp3|m4a|wav|flac|jpg|jpeg|png|webp|gif|tiff?|svg)$",
    re.IGNORECASE,
)
_FILENAME_TRANSLATION = str.maketrans(
    {
        "\u3000": " ",  # ideographic space
        "\u00a0": " ",
        "\u2007": " ",
        "\u202f": " ",
        "\u200b": "",
        "\u200c": "",
        "\u200d": "",
        "\ufeff": "",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": "'",
        "\u201d": "'",
        "\u201e": "'",
        "\u2026": "...",
        ":": " - ",
        "|": " - ",
        "/": "-",
        "\\": "-",
        "?": "",
        "*": "-",
        '"': "'",
        "<": "",
        ">": "",
    }
)


def _normalize_filename(name: str) -> str:
    """Make a generated filename readable and shell/Windows-friendly, keeping the extension.

    Fullwidth punctuation (yt-dlp substitutes fullwidth lookalikes for characters that are
    illegal on Windows, e.g. ``：`` and ``｜``) is folded to ASCII, then awkward characters
    become readable separators instead of raw Unicode punctuation.
    """
    text = str(name or "")
    if not text:
        return "media"
    stem = text
    suffix = ""
    if "." in text.lstrip("."):
        head, _, tail = text.rpartition(".")
        if head and 0 < len(tail) <= 8 and re.fullmatch(r"[A-Za-z0-9]+", tail):
            stem = head
            suffix = "." + tail
    stem = unicodedata.normalize("NFKC", stem).translate(_FILENAME_TRANSLATION)
    stem = re.sub(r"[\x00-\x1f\x7f]", "", stem)
    stem = re.sub(r"\s+", " ", stem)
    stem = re.sub(r"(?:\s*-\s*){2,}", " - ", stem)
    stem = re.sub(r"\s+([,.;!?])", r"\1", stem)
    stem = stem.strip(" .-")
    if not stem:
        stem = "media"
    return stem + suffix


def _unique_path(target_dir: Path, name: str) -> Path:
    """Return target_dir/name, adding `` (2)``-style suffixes to avoid overwriting files."""
    candidate = target_dir / name
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for index in range(2, 10000):
        alternate = target_dir / f"{stem} ({index}){suffix}"
        if not alternate.exists():
            return alternate
    raise RuntimeError(f"could not find a free filename for {name}")


# -- attribution / titles --------------------------------------------------

_CDN_HOST_SUFFIXES = (
    "cloudfront.net",
    "akamaihd.net",
    "akamaized.net",
    "fastly.net",
    "cloudflarestorage.com",
    "amazonaws.com",
    "googleusercontent.com",
    "googleapis.com",
    "azureedge.net",
    "fbcdn.net",
    "cdninstagram.com",
    "vimeocdn.com",
    "ytimg.com",
    "googlevideo.com",
    "twimg.com",
    "tiktokcdn.com",
    "cloudinary.com",
    "imgix.net",
    "bunnycdn.com",
    "jsdelivr.net",
)


def _humanize_slug(value: str) -> str:
    text = urllib.parse.unquote(str(value or "").strip())
    text = _FILENAME_EXT_RE.sub("", text)
    text = re.sub(r"[-_]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"(?:\s+[0-9a-f]{8,})+\s*$", "", text, flags=re.IGNORECASE).strip()
    if not text:
        return ""
    if text[0].islower():
        text = text[0].upper() + text[1:]
    return text


def _looks_like_filename_or_url(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if re.match(r"^https?://", text, re.IGNORECASE):
        return True
    if _FILENAME_EXT_RE.search(text):
        return True
    if re.search(r"(?:\s|[-_])[0-9a-f]{8,}$", text, re.IGNORECASE):
        return True
    return False


def _readable_media_title(title: Optional[str], url: Optional[str] = None, fallback: str = "") -> str:
    """Return a human-readable title from metadata, URL or filename fallbacks."""
    candidate = _one_line(title, 200)
    candidate = re.sub(r"(?i)^file\s*:\s*", "", candidate).strip()
    if candidate and not _looks_like_filename_or_url(candidate):
        if candidate.count(" ") <= 10 and re.search(r"\s[0-9a-f]{8,}$", candidate, re.IGNORECASE):
            candidate = re.sub(r"\s[0-9a-f]{8,}$", "", candidate, flags=re.IGNORECASE).strip()
        if candidate:
            return candidate
    source = ""
    if url:
        try:
            source = Path(urllib.parse.unquote(urllib.parse.urlsplit(str(url)).path or "")).name
        except ValueError:
            source = ""
    if not source:
        source = _one_line(title, 200) or _one_line(fallback, 200)
    human = re.sub(r"(?i)^file\s*:\s*", "", _humanize_slug(source)).strip()
    if human:
        return human
    return re.sub(r"(?i)^file\s*:\s*", "", _one_line(fallback, 200)).strip() or "Unknown"


def _human_hostname(url: Optional[str]) -> str:
    try:
        host = (urllib.parse.urlsplit(str(url or "")).hostname or "").strip(".").lower()
    except ValueError:
        return ""
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix):]
            break
    return host


def _is_cdn_host(host: str) -> bool:
    lowered = (host or "").lower()
    return any(lowered == suffix or lowered.endswith("." + suffix) for suffix in _CDN_HOST_SUFFIXES)


def _readable_publisher(origin_or_page: Optional[str] = None, media_url: Optional[str] = None) -> str:
    """Prefer a readable origin-site host over a CDN host or bare IP."""
    for url in (origin_or_page, media_url):
        host = _human_hostname(url)
        if host and not _is_cdn_host(host) and not re.fullmatch(r"[0-9.]+", host):
            return host
    host = _human_hostname(origin_or_page) or _human_hostname(media_url)
    if host and _is_cdn_host(host):
        return f"Unknown publisher (CDN: {host})"
    return host or "Unknown"


def _normalize_publisher(value: Any, origin_page: Optional[str] = None) -> str:
    text = _one_line(value, 160)
    if not text:
        return ""
    if (
        " " not in text
        and "." in text
        and "://" not in text
        and re.fullmatch(r"[A-Za-z0-9.-]+", text)
    ):
        host = _human_hostname("http://" + text)
        if _is_cdn_host(host):
            return _readable_publisher(origin_page) if origin_page else _readable_publisher(None, "http://" + text)
        return host
    return text


def _resolve_research_title(
    candidate: dict, origin_title: Optional[str] = None, entity_name: Optional[str] = None
) -> str:
    """Choose a readable title for a research candidate (candidate link text, page title, URL)."""
    url = str(candidate.get("url") or "")
    raw = _one_line(candidate.get("title"), 200)
    try:
        path_name = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path or "")).name
    except ValueError:
        path_name = ""
    url_title = _humanize_slug(path_name) if path_name else ""
    weak = (
        not raw
        or _looks_like_filename_or_url(raw)
        or (url_title and raw.lower() in (url_title.lower(), path_name.lower(), url.lower()))
    )
    if not weak:
        return raw
    if origin_title:
        return _one_line(origin_title, 200)
    if url_title:
        return url_title
    if entity_name:
        return _one_line(entity_name, 200)
    return _readable_media_title(raw, url, fallback="Unknown")


def _default_project_name(entry: dict) -> Optional[str]:
    research = entry.get("research") if isinstance(entry.get("research"), dict) else {}
    for value in (
        research.get("subject"),
        research.get("entity"),
        entry.get("page_title"),
        entry.get("origin_title"),
        entry.get("title"),
    ):
        text = _one_line(value, 120)
        if not text or text.lower() in ("unknown", "embedded media", "media"):
            continue
        if _looks_like_filename_or_url(text):
            human = _humanize_slug(text)
            if human:
                return human
            continue
        return text
    return None


# -- login/challenge URL guard --------------------------------------------

_LOGIN_HOSTS = {
    "accounts.google.com",
    "accounts.youtube.com",
    "consent.google.com",
    "consent.youtube.com",
    "login.live.com",
    "login.microsoftonline.com",
    "login.yahoo.com",
    "appleid.apple.com",
    "challenges.cloudflare.com",
    "auth.openai.com",
}
_LOGIN_PATH_RE = re.compile(
    r"(?:^|/)(?:service)?log-?in(?:[/?.=&]|$)"
    r"|(?:^|/)sign-?in(?:[/?.=&]|$)"
    r"|(?:^|/)logon(?:[/?.=&]|$)"
    r"|(?:^|/)oauth2?(?:[/?.=&]|$)"
    r"|(?:^|/)authorize(?:[/?.=&]|$)"
    r"|(?:^|/)authenticate(?:[/?.=&]|$)"
    r"|(?:^|/)challenge(?:[/?.=&]|$)"
    r"|(?:^|/)captcha(?:[/?.=&]|$)"
    r"|(?:^|/)checkpoint(?:[/?.=&]|$)"
    r"|/v\d+/signin"
    r"|(?:^|/)accounts/login"
    r"|(?:^|/)session/new"
    r"|(?:^|/)consent(?:[/?.=&]|$)",
    re.IGNORECASE,
)


def _is_login_or_challenge_url(url: Any) -> bool:
    """True for account/login/challenge URLs that must be skipped, not followed."""
    if not url:
        return False
    try:
        parts = urllib.parse.urlsplit(str(url))
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower().strip(".")
    if not host:
        return False
    if host in _LOGIN_HOSTS:
        return True
    if host.startswith(("accounts.", "login.", "signin.", "sso.", "auth.")) and host.count(".") >= 2:
        return True
    path_and_query = (parts.path or "") + ("?" + parts.query if parts.query else "")
    return bool(_LOGIN_PATH_RE.search(path_and_query))


def _filter_login_candidates(candidates: list[dict]) -> tuple[list[dict], list[str]]:
    kept: list[dict] = []
    skipped: list[str] = []
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        url = str(candidate.get("url") or "")
        if _is_login_or_challenge_url(url):
            skipped.append(url)
            continue
        kept.append(candidate)
    return kept, skipped


# -- limit guidance --------------------------------------------------------

def _duration_limit_guidance(limit: int, actual: Optional[float] = None) -> str:
    example = ""
    if isinstance(actual, (int, float)) and float(actual) > 0:
        example = f" (e.g. --max-duration {int(float(actual)) + 1} or 0 for no limit)"
    return f"Raise --max-duration{example} or download a clip with --section START-END on the chosen URL."


def _size_limit_guidance() -> str:
    return "Raise --max-mb (or 0 for unlimited) or download a shorter clip with --section START-END on the chosen URL."


def _configure_stdio() -> None:
    """Keep UTF-8 output working when stdout is redirected on Windows."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


# --------------------------------------------------------------------------
# yt-dlp provisioning and ffmpeg detection
# --------------------------------------------------------------------------

def cache_root() -> Path:
    override = os.environ.get("SOURCE_ANYTHING_CACHE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "source-anything"


def _ytdlp_executable_name() -> str:
    if os.name == "nt":
        return "yt-dlp.exe"
    if sys.platform == "darwin":
        return "yt-dlp_macos"
    return "yt-dlp"


def _cached_ytdlp_path() -> Path:
    return cache_root() / "bin" / _ytdlp_executable_name()


def _env_disables_install() -> bool:
    return os.environ.get("SOURCE_ANYTHING_NO_INSTALL", "").strip().lower() in ("1", "true", "yes", "on")


def _fetch_ytdlp_checksum(exe_name: str) -> str:
    checksum_url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
    request = urllib.request.Request(checksum_url, headers={"User-Agent": GENERIC_UA})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*") == exe_name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise RuntimeError(f"no SHA-256 entry for {exe_name} in the release checksum file")


def install_ytdlp() -> Optional[str]:
    """Download the official yt-dlp release, verify its SHA-256, and install it."""
    exe_name = _ytdlp_executable_name()
    dest = _cached_ytdlp_path()
    url = f"https://github.com/yt-dlp/yt-dlp/releases/latest/download/{exe_name}"
    eprint(f"[sa] yt-dlp not found; downloading the official release ({exe_name}) to {dest} ...")
    tmp_path: Optional[Path] = None
    try:
        expected = _fetch_ytdlp_checksum(exe_name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".yt-dlp-", suffix=".part", dir=str(dest.parent), delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            request = urllib.request.Request(url, headers={"User-Agent": GENERIC_UA})
            digest = hashlib.sha256()
            with urllib.request.urlopen(request, timeout=180) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    handle.write(chunk)
        actual = digest.hexdigest()
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch for {exe_name}: expected {expected[:12]}…, got {actual[:12]}…")
        try:
            tmp_path.chmod(0o755)
        except OSError:
            pass
        check = subprocess.run(
            [str(tmp_path), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
        )
        if check.returncode != 0:
            raise RuntimeError((check.stderr or "version check failed").strip()[:200])
        tmp_path.replace(dest)
        eprint(f"[sa] installed yt-dlp {check.stdout.strip()} at {dest} (SHA-256 verified)")
        return str(dest)
    except Exception as exc:  # noqa: BLE001
        eprint(f"[sa] could not install yt-dlp: {exc}")
        eprint("[sa] install yt-dlp manually, set YT_DLP=/path/to/yt-dlp, or pass --no-install to disable this.")
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return None


def find_ytdlp(allow_install: bool = True) -> Optional[str]:
    """Locate yt-dlp (YT_DLP env, PATH, cache) and optionally install it."""
    override = os.environ.get("YT_DLP") or os.environ.get("SOURCE_ANYTHING_YTDLP")
    if override:
        candidate = Path(override).expanduser()
        if candidate.exists() and os.access(str(candidate), os.X_OK):
            return str(candidate)
        resolved = shutil.which(override)
        if resolved:
            return resolved
        eprint(
            f"[sa] YT_DLP/YTDLP is set to {override!r} but no executable was found there. "
            "Honoring the override: yt-dlp will not be used or auto-installed."
        )
        return None
    on_path = shutil.which("yt-dlp")
    if on_path:
        return on_path
    cached = _cached_ytdlp_path()
    if cached.exists() and os.access(str(cached), os.X_OK):
        return str(cached)
    if not allow_install or _env_disables_install():
        return None
    return install_ytdlp()


def ytdlp_version(ytdlp: Optional[str]) -> Optional[str]:
    if not ytdlp:
        return None
    try:
        result = subprocess.run(
            [ytdlp, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20
        )
    except Exception:  # noqa: BLE001
        return None
    return result.stdout.strip() or None


def find_ffmpeg() -> Optional[str]:
    return shutil.which("ffmpeg")


def find_ffprobe() -> Optional[str]:
    return shutil.which("ffprobe")


def _unlink_quiet(path: Any) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def _normalize_container(format_name: Any, suffix: str = "") -> Optional[str]:
    """Turn ffprobe's comma-separated format_name into one container label."""
    tokens = [token.strip().lower() for token in str(format_name or "").split(",") if token.strip()]
    if not tokens:
        return None
    ext = (suffix or "").lower().lstrip(".")
    if "mp4" in tokens:
        if ext == "mov":
            return "mov"
        if ext in ("3gp", "3g2"):
            return ext
        return "mp4"
    if "webm" in tokens:
        return "matroska" if ext == "mkv" else "webm"
    if "matroska" in tokens:
        return "matroska"
    return tokens[0]


def _editor_ready_fields(
    video_codec: Optional[str], audio_codec: Optional[str], container: Optional[str]
) -> dict:
    """Describe whether a file is an editor-ready H.264/AAC MP4."""
    if not video_codec and not audio_codec:
        return {}
    if video_codec:
        ready = container == "mp4" and video_codec == "h264" and audio_codec == "aac"
    else:
        ready = container == "mp4" and audio_codec == "aac"
    fields: dict[str, Any] = {"editor_ready": ready}
    if not ready:
        fields["codec_note"] = (
            "not editor-ready H.264/AAC MP4 "
            f"(video={video_codec or 'none'}, audio={audio_codec or 'none'}, container={container or 'unknown'})"
        )
    return fields


def _probe_media(path: Any) -> dict:
    """Probe duration, container and codecs with ffprobe when available.

    Returns an empty dict when ffprobe is missing or the file cannot be read.
    Otherwise keys may include ``duration``, ``video_codec``, ``audio_codec``,
    ``container``, ``editor_ready`` and ``codec_note``.
    """
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    if Path(str(path)).suffix.lower() in IMAGE_EXTS:
        return {}
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=format_name,duration:stream=codec_type,codec_name:stream_disposition=attached_pic",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if proc.returncode != 0:
            return {}
        data = json.loads(proc.stdout or "{}")
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    info: dict[str, Any] = {}
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    for stream in data.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        codec_type = str(stream.get("codec_type") or "").lower()
        codec_name = str(stream.get("codec_name") or "").lower() or None
        disposition = stream.get("disposition") or {}
        if codec_type == "video" and video_codec is None:
            if isinstance(disposition, dict) and disposition.get("attached_pic"):
                continue
            video_codec = codec_name
        elif codec_type == "audio" and audio_codec is None:
            audio_codec = codec_name
    fmt = data.get("format") or {}
    if isinstance(fmt, dict):
        try:
            duration = float(fmt.get("duration"))
            if duration > 0:
                info["duration"] = round(duration, 3)
        except (TypeError, ValueError):
            pass
        container = _normalize_container(fmt.get("format_name"), Path(str(path)).suffix)
    else:
        container = None
    if video_codec:
        info["video_codec"] = video_codec
    if audio_codec:
        info["audio_codec"] = audio_codec
    if container and (video_codec or audio_codec):
        info["container"] = container
    info.update(_editor_ready_fields(video_codec, audio_codec, container if (video_codec or audio_codec) else None))
    return info


def _probe_duration(path: Any) -> Optional[float]:
    """Read a downloaded file's real duration with ffprobe when available."""
    duration = _probe_media(path).get("duration")
    return float(duration) if duration is not None else None


def _media_manifest_fields(media: dict) -> dict:
    fields: dict[str, Any] = {}
    for key in ("video_codec", "audio_codec", "container", "editor_ready", "codec_note"):
        if media.get(key) is not None:
            fields[key] = media[key]
    return fields


def _warn_if_not_editor_ready(path: Any, media: dict) -> None:
    if media.get("editor_ready") is False:
        note = media.get("codec_note") or "not editor-ready H.264/AAC MP4"
        eprint(
            f"[sa] warning: {Path(str(path)).name}: {note}. "
            "Manifest records the actual codecs; use --transcode h264 to convert."
        )


# --------------------------------------------------------------------------
# visual evidence and review
# --------------------------------------------------------------------------

def _visual_preview_dir(
    base_dir: Path, key: str, label: Optional[str] = None, variant: Optional[str] = None
) -> Path:
    """Deterministic preview folder for one file/URL target under base_dir/previews.

    ``variant`` adds a suffix (e.g. ``thumbnail``) so thumbnail-only evidence
    never shares or overwrites a folder holding sampled video frames.
    """
    slug = visual.slugify(label or key, max_len=40)
    if variant:
        variant_slug = visual.slugify(variant, max_len=16)
        slug = f"{slug[: max(1, 40 - len(variant_slug) - 1)].rstrip('-')}-{variant_slug}"
    digest = hashlib.sha1(str(key).encode("utf-8", errors="replace")).hexdigest()[:6]
    return base_dir / "previews" / f"{slug}-{digest}"


def _resolve_visual_path(base_dir: Path, value: Any) -> Optional[Path]:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base_dir / path)


def _attach_visual_evidence(
    record: dict,
    target_dir: Path,
    *,
    enabled: bool = True,
    samples: int = visual.DEFAULT_SAMPLES,
    columns: int = visual.DEFAULT_COLUMNS,
    frame_width: int = visual.DEFAULT_FRAME_WIDTH,
) -> Optional[dict]:
    """Extract real frames and a contact sheet for a downloaded file and record them.

    This never fails a download: missing ffmpeg/ffprobe or an unreadable fake
    file is recorded under entry["visual"] with needs_visual_review=true so the
    manifest does not pretend frames were checked.
    """
    if not enabled or not isinstance(record, dict):
        return None
    entry = record.get("entry")
    if not isinstance(entry, dict):
        return None
    path_value = record.get("path") or (target_dir / str(entry.get("file") or ""))
    file_path = Path(str(path_value)).expanduser()
    if not str(path_value) or not file_path.is_file():
        return None
    is_image = file_path.suffix.lower() in visual.IMAGE_EXTS
    preview_dir = _visual_preview_dir(target_dir, str(file_path.resolve()), label=file_path.stem)
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    evidence: Optional[dict] = None
    if not ffmpeg or not ffprobe:
        evidence = {
            "version": visual.VISUAL_VERSION,
            "evidence_type": "unavailable",
            "generated_at": visual.utc_now(),
            "error": "ffmpeg and/or ffprobe not found on PATH; no real frames extracted",
            "warnings": ["ffmpeg/ffprobe missing; inspect the file manually or install them and run `sa.py preview`"],
            "needs_visual_review": True,
            "review": None,
        }
    else:
        try:
            evidence = visual.build_visual_evidence(
                [file_path],
                preview_dir,
                base_dir=target_dir,
                samples=1 if is_image else samples,
                columns=1 if is_image else columns,
                frame_width=frame_width,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                evidence_type="image" if is_image else "video_frames",
                frame_origin="still_image" if is_image else "local_download",
            )
        except Exception as exc:  # noqa: BLE001 - visual extraction must not fail a download
            evidence = {
                "version": visual.VISUAL_VERSION,
                "evidence_type": "unavailable",
                "generated_at": visual.utc_now(),
                "error": _summarize_exception(exc, 300),
                "warnings": ["frame evidence could not be extracted; inspect the file manually"],
                "needs_visual_review": True,
                "review": None,
            }
    entry["visual"] = evidence
    entry["needs_visual_review"] = True
    if evidence.get("contact_sheet"):
        entry["contact_sheet"] = evidence["contact_sheet"]
    record["visual"] = evidence
    return evidence


def _attach_visual_to_manifest(out_dir: Path, file_path: Path, evidence: dict) -> Optional[str]:
    """If out_dir has a sources.json with this file, persist evidence into it."""
    manifest_path = out_dir / "sources.json"
    if not manifest_path.is_file():
        return None
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    assets: list = []
    if isinstance(raw, dict) and isinstance(raw.get("assets"), list):
        assets = raw["assets"]
    elif isinstance(raw, list):
        assets = raw
    else:
        return None
    target = file_path.expanduser().resolve()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        raw_file = str(asset.get("file") or "")
        if not raw_file:
            continue
        candidate = Path(raw_file).expanduser()
        if not candidate.is_absolute():
            candidate = out_dir / candidate
        if candidate.resolve() != target:
            continue
        entry = dict(asset)
        entry["visual"] = evidence
        entry["needs_visual_review"] = True
        if evidence.get("contact_sheet"):
            entry["contact_sheet"] = evidence["contact_sheet"]
        try:
            write_manifest(out_dir, [entry])
        except Exception as exc:  # noqa: BLE001
            eprint(f"[sa] warning: could not update sources.json with visual evidence: {_summarize_exception(exc, 240)}")
            return None
        return str(asset.get("file"))
    return None


def _visual_summary_line(entry: dict) -> Optional[str]:
    info = entry.get("visual") if isinstance(entry.get("visual"), dict) else None
    if not info:
        return None
    kind = str(info.get("evidence_type") or "visual")
    if info.get("contact_sheet"):
        sheet = str(info["contact_sheet"])
        if info.get("review") is None:
            return f"contact sheet: {sheet} (review pending)"
        verdict = (info.get("review") or {}).get("verdict") or "reviewed"
        return f"contact sheet: {sheet} (visual review: {verdict})"
    if info.get("error"):
        return f"visual evidence unavailable: {_one_line(info.get('error'), 160)}"
    return f"visual evidence: {kind}"


def _transcode_to_h264(path: Any, ffmpeg: str, *, timeout: int = 1800) -> Path:
    """Transcode a video to an editor-ready H.264/AAC MP4 next to the original."""
    src = Path(path)
    tmp = src.with_name(f".{src.name}.h264.tmp.mp4")
    final = src if src.suffix.lower() == ".mp4" else src.with_suffix(".mp4")
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-y",
                "-i",
                str(src),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(tmp),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        _unlink_quiet(tmp)
        raise RuntimeError(f"ffmpeg transcode timed out after {timeout}s") from None
    except OSError as exc:
        _unlink_quiet(tmp)
        raise RuntimeError(f"could not run ffmpeg: {exc}") from exc
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        _unlink_quiet(tmp)
        detail = _summarize_error_text(proc.stderr or "", 300) or f"exit code {proc.returncode}"
        _verbose_log("ffmpeg stderr", proc.stderr or "")
        raise RuntimeError(f"ffmpeg transcode failed: {detail}")
    check = _probe_media(tmp)
    if (
        check.get("video_codec") != "h264"
        or check.get("container") != "mp4"
        or check.get("audio_codec") not in ("aac", None)
    ):
        _unlink_quiet(tmp)
        raise RuntimeError(
            "ffmpeg output did not verify as H.264/AAC MP4 "
            f"({check.get('codec_note') or 'ffprobe found no H.264 MP4 video stream'})"
        )
    try:
        tmp.replace(final)
    except OSError as exc:
        _unlink_quiet(tmp)
        raise RuntimeError(f"could not move transcoded file into place: {exc}") from exc
    if final != src:
        _unlink_quiet(src)
    return final


# --------------------------------------------------------------------------
# YouTube discovery via yt-dlp (metadata only)
# --------------------------------------------------------------------------

def yt_search(ytdlp: str, query: str, fetch_n: int, timeout: int = 90) -> list[dict]:
    command = [
        ytdlp,
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        f"ytsearch{fetch_n}:{query}",
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"YouTube search timed out after {timeout}s")
    entries: list[dict] = []
    seen: set[str] = set()
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        video_id = data.get("id")
        url = data.get("webpage_url") or data.get("url")
        if not url and video_id:
            url = f"https://www.youtube.com/watch?v={video_id}"
        if not url:
            continue
        key = str(video_id or url)
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            {
                "id": video_id,
                "title": _one_line(data.get("title")) or "Untitled",
                "channel": _one_line(data.get("channel") or data.get("uploader")) or "",
                "verified": bool(data.get("channel_is_verified")),
                "duration": data.get("duration"),
                "views": data.get("view_count"),
                "url": url,
            }
        )
    if not entries and proc.returncode != 0:
        _verbose_log("yt-dlp search stderr", proc.stderr or "")
        raise RuntimeError(_summarize_ytdlp_error(proc.stderr or "", proc.stdout or "", proc.returncode)[:240])
    return entries


def _query_tokens(text: str) -> list[str]:
    stop = {"the", "a", "an", "of", "and", "in", "on", "for", "to", "with", "at", "by", "vs", "v"}
    return [token for token in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(token) > 1 and token not in stop]


def _entry_views(entry: dict) -> float:
    try:
        value = float(entry.get("views") or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if value > 0 else 0.0


def score_candidate(
    entry: dict,
    subject: str,
    angle: Optional[str],
    *,
    pack: Optional[str] = None,
    shots: bool = False,
    user_words: Optional[str] = None,
) -> float:
    """Compatibility wrapper: raw verification score (see verify.verify_candidate)."""
    intent = verify.parse_intent(subject, angle, user_words, pack=pack, shots=shots)
    return verify.verify_candidate(entry, intent)["score"]


def _apply_verification(entry: dict, result: dict, intent: Optional[verify.Intent] = None) -> dict:
    item = dict(entry)
    item["score"] = result["score"]
    item["confidence"] = result["confidence"]
    item["signals"] = result["signals"]
    quality = verify.quality_info(item, intent)
    item["quality"] = quality
    item["content_type"] = quality.get("content_type")
    item["authentic_source"] = bool(quality.get("authentic_source"))
    item["needs_visual_review"] = True
    item["auto_download"] = _auto_download_gate(item, intent=intent)
    return item


def _auto_download_gate(
    candidate: dict,
    *,
    min_confidence: Optional[float] = None,
    min_height: int = verify.DEFAULT_MIN_HEIGHT,
    max_duration: int = 0,
    download_commentary: bool = False,
    intent: Optional[verify.Intent] = None,
) -> dict:
    """Decide whether a candidate may be auto-selected by find --download.

    ``min_confidence=None`` uses the intent-specific default from
    ``verify.min_confidence_for_intent`` (0.60 for entity/news/sport, 0.42 for
    generic/b-roll); an explicit value overrides it. Quality/low-value gates
    still apply. Candidates stay listed and explicit ``sa.py download URL``
    remains allowed. For event/news queries a known news agency,
    archive/institution or verified official channel is required unless
    ``download_commentary`` (``--download-commentary``) overrides the
    commentary/OSINT preference.
    """
    reasons: list[str] = []
    notes: list[str] = []
    effective_min_confidence = verify.min_confidence_for_intent(intent, min_confidence)
    confidence = candidate.get("confidence")
    if effective_min_confidence and float(effective_min_confidence) > 0:
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            if float(confidence) < float(effective_min_confidence):
                reasons.append(
                    f"confidence {float(confidence):.2f} below --min-confidence {float(effective_min_confidence):.2f}"
                )
        else:
            reasons.append(
                f"confidence unavailable below --min-confidence {float(effective_min_confidence):.2f}"
            )
    quality = candidate.get("quality")
    if not isinstance(quality, dict):
        quality = verify.quality_info(candidate, intent)
    resolution = quality.get("resolution") or {}
    height = resolution.get("height")
    archive_hint = not (
        intent is not None
        and getattr(intent, "kind", None) == "generic"
        and not getattr(intent, "archive", False)
    )
    if min_height and int(min_height) > 0:
        if isinstance(height, (int, float)) and not isinstance(height, bool) and height > 0:
            if int(height) < int(min_height):
                width = resolution.get("width")
                label = resolution.get("label") or (
                    f"{width}x{int(height)}" if width else f"{int(height)}p"
                )
                reasons.append(_resolution_gate_reason(label, int(min_height), archive_hint=archive_hint))
        else:
            notes.append("resolution unknown; --min-height could not be verified")
    if intent is not None:
        require_authentic = bool(intent.kind == "event" or intent.domain == "news")
    else:
        require_authentic = bool(quality.get("authentic_required"))
    content_type = quality.get("content_type")
    authentic_source = bool(quality.get("authentic_source"))
    if require_authentic and not download_commentary and not authentic_source:
        if content_type == "commentary_analysis":
            reasons.append(
                "commentary/OSINT/analysis source is not a known news agency, archive or official "
                "channel; event/news auto-download skipped "
                "(pass --download-commentary to allow commentary sources, or download the URL explicitly)"
            )
        else:
            reasons.append(
                f"not a known news agency, archive or verified official channel (content type: {content_type or 'other'}); "
                "event/news auto-download requires an authentic source "
                "(pass --download-commentary to allow commentary/non-agency sources, or download the URL explicitly)"
            )
    flags = quality.get("flags") or []
    blocking = [flag for flag in flags if flag in verify.BLOCKING_QUALITY_FLAGS]
    if download_commentary:
        blocking = [flag for flag in blocking if flag not in verify.COMMENTARY_QUALITY_FLAGS]
    low_value_blocking = [flag for flag in blocking if flag != "misleading_resolution"]
    if low_value_blocking:
        details: list[str] = []
        for item in quality.get("flag_details") or []:
            if isinstance(item, dict) and item.get("code") in low_value_blocking:
                code = item.get("code")
                matched = item.get("matched")
                details.append(f"{code} ('{_one_line(matched, 32)}')" if matched else str(code))
        if not details:
            details = [str(flag) for flag in low_value_blocking]
        reasons.append(
            "low-value title/channel flag: " + ", ".join(details)
            + "; check frames or fetch explicitly with `sa.py download URL`"
        )
    if "misleading_resolution" in blocking:
        claimed = resolution.get("claimed") or "a higher resolution"
        shown = resolution.get("label") or (f"{int(height)}p" if height else "lower resolution")
        if verify.misleading_resolution_is_egregious(resolution.get("claimed_height"), height):
            reasons.append(
                f"misleading resolution claim: title claims {claimed} but metadata reports {shown}; "
                "check frames or fetch explicitly with `sa.py download URL`"
            )
        else:
            notes.append(
                f"misleading resolution claim noted: title claims {claimed} but metadata reports {shown}; "
                "title overclaim is penalised in ranking but not blocked at this height"
            )
    duration = candidate.get("duration")
    if max_duration and isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > max_duration:
        reasons.append(f"duration {human_duration(duration)} exceeds --max-duration {max_duration}s")
    return {
        "allowed": not reasons,
        "reasons": reasons,
        "notes": notes,
        "min_confidence": float(effective_min_confidence),
        "min_height": int(min_height),
        "download_commentary": bool(download_commentary),
        "authentic_required": bool(require_authentic),
        "authentic_source": authentic_source,
        "content_type": content_type,
        "thumbnail": candidate.get("thumbnail") or quality.get("thumbnail"),
        "needs_visual_review": True,
    }


def _probe_finalist_resolutions(
    angle_payloads: list[dict],
    intents: dict[Optional[str], verify.Intent],
    angles_effective: list[Optional[str]],
    ytdlp: str,
    *,
    timeout: int = 20,
    max_workers: int = 6,
    max_probe: int = 24,
) -> dict:
    """Bounded metadata-only resolution probe for finalist candidates.

    Flat YouTube search entries carry no width/height or rich metadata. For
    finalists that lack resolution metadata, run one yt-dlp --skip-download
    --dump-json probe (cached per video id), attach width/height/bitrate/
    description/thumbnail plus channel/uploader_id/categories/tags/
    channel_is_verified, then re-verify so resolution, quality signals,
    content-type classification and ranking reflect metadata.
    """
    stats = {"probed": 0, "resolved": 0, "failed": 0, "cached": 0}
    jobs: list[tuple[dict, dict, verify.Intent]] = []
    for angle_obj, angle in zip(angle_payloads, angles_effective):
        intent = intents[angle]
        for candidate in angle_obj.get("candidates") or []:
            if len(jobs) >= max_probe:
                break
            if verify.resolution_from_candidate(candidate).get("height") is not None:
                continue
            jobs.append((angle_obj, candidate, intent))
    if not jobs or not ytdlp:
        return stats
    cache_dir = str(cache_root() / "verify")

    def run(job: tuple[dict, dict, verify.Intent]) -> dict:
        _angle_obj, candidate, _intent = job
        try:
            return verify.probe_video_resolution(
                candidate.get("url") or candidate.get("id"),
                ytdlp,
                timeout=timeout,
                cache_dir=cache_dir,
            )
        except Exception as exc:  # noqa: BLE001 - probes must never break find
            return {"ok": False, "error": str(exc)[:200], "width": None, "height": None, "cached": False}

    workers = max(1, min(max_workers, len(jobs)))
    if workers == 1:
        results = [run(job) for job in jobs]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(run, jobs))

    for (_angle_obj, candidate, intent), probe in zip(jobs, results):
        stats["probed"] += 1
        if probe.get("cached"):
            stats["cached"] += 1
        width = probe.get("width")
        height = probe.get("height")
        if isinstance(width, int) and width > 0:
            candidate["width"] = width
        if isinstance(height, int) and height > 0:
            candidate["height"] = height
            width = candidate.get("width")
            candidate["resolution"] = f"{width}x{height}" if width else f"{height}p"
            candidate["resolution_source"] = probe.get("resolution_source") or "yt-dlp metadata probe"
            candidate["resolution_error"] = None
            stats["resolved"] += 1
        else:
            stats["failed"] += 1
            candidate["resolution_error"] = _one_line(
                probe.get("error") or "metadata probe reported no width/height", 160
            )
            if probe.get("ok"):
                candidate["resolution_source"] = probe.get("resolution_source") or "yt-dlp metadata probe"
        thumbnail = probe.get("thumbnail")
        if isinstance(thumbnail, str) and thumbnail.strip():
            candidate["thumbnail"] = thumbnail.strip()
        bitrate = probe.get("bitrate_kbps")
        if isinstance(bitrate, (int, float)) and not isinstance(bitrate, bool) and bitrate > 0:
            candidate["bitrate_kbps"] = round(float(bitrate), 1)
        filesize = probe.get("filesize_bytes")
        if isinstance(filesize, (int, float)) and not isinstance(filesize, bool) and filesize > 0:
            candidate["filesize_bytes"] = int(round(float(filesize)))
        description = probe.get("description")
        if isinstance(description, str) and description.strip() and not candidate.get("description"):
            candidate["description"] = description.strip()[:1200]
        probe_channel = probe.get("channel")
        if isinstance(probe_channel, str) and probe_channel.strip():
            candidate["channel"] = probe_channel.strip()[:200]
        uploader_id = probe.get("uploader_id")
        if isinstance(uploader_id, str) and uploader_id.strip():
            candidate["uploader_id"] = uploader_id.strip()[:120]
        categories = probe.get("categories")
        if isinstance(categories, (list, tuple)):
            cleaned_categories = [str(item)[:60] for item in categories if isinstance(item, str) and item.strip()]
            if cleaned_categories:
                candidate["categories"] = cleaned_categories[:12]
        tags = probe.get("tags")
        if isinstance(tags, (list, tuple)):
            cleaned_tags = [str(item)[:60] for item in tags if isinstance(item, str) and item.strip()]
            if cleaned_tags:
                candidate["tags"] = cleaned_tags[:25]
        if "channel_is_verified" in probe:
            candidate["channel_is_verified"] = bool(probe.get("channel_is_verified"))
            if probe.get("channel_is_verified"):
                candidate["verified"] = True
        result = verify.verify_candidate(candidate, intent)
        candidate["score"] = result["score"]
        candidate["confidence"] = result["confidence"]
        candidate["signals"] = result["signals"]
        quality = verify.quality_info(candidate, intent)
        candidate["quality"] = quality
        candidate["content_type"] = quality.get("content_type")
        candidate["authentic_source"] = bool(quality.get("authentic_source"))
        candidate["needs_visual_review"] = True

    for angle_obj in angle_payloads:
        angle_obj["candidates"] = sorted(
            angle_obj.get("candidates") or [],
            key=lambda item: (
                item.get("confidence") or 0.0,
                item.get("score") or 0.0,
                _entry_views(item),
            ),
            reverse=True,
        )
    return stats


def rank_candidates(
    entries: list[dict],
    subject: str,
    angle: Optional[str],
    limit: int,
    seen: set[str],
    *,
    pack: Optional[str] = None,
    shots: bool = False,
    user_words: Optional[str] = None,
) -> list[dict]:
    """Verify, rank and dedupe candidates for one angle (id + normalised title)."""
    intent = verify.parse_intent(subject, angle, user_words, pack=pack, shots=shots)
    scored = []
    for entry in entries:
        result = verify.verify_candidate(entry, intent)
        scored.append((result["confidence"], result["score"], _entry_views(entry), entry, result))
    scored.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    selected: list[dict] = []
    for _, _, _, entry, result in scored:
        if len(selected) >= limit:
            break
        keys = verify.candidate_keys(entry)
        if not keys or any(key in seen for key in keys):
            continue
        seen.update(keys)
        selected.append(_apply_verification(entry, result, intent))
    return selected


def _rank_by_angles(
    raw_by_angle: dict[Optional[str], list[dict]],
    angles_effective: list[Optional[str]],
    subject: str,
    per_angle: int,
    *,
    pack: Optional[str] = None,
    shots: bool = False,
    user_words: Optional[str] = None,
    archive: bool = False,
) -> tuple[list[dict], dict[Optional[str], verify.Intent]]:
    """Verify every candidate against its angle intent, then fill angle slots.

    Candidates are considered in confidence order across all angles, so a video
    that surfaces under several angles is kept once, in the angle where it
    scores highest. Dedupe keys are the video id (or URL) and normalised title.
    """
    intents: dict[Optional[str], verify.Intent] = {}
    verified: list[tuple[Optional[str], dict, dict]] = []
    for angle in angles_effective:
        intent = verify.parse_intent(
            subject, angle, user_words, pack=pack, shots=shots, archive=archive
        )
        intents[angle] = intent
        for entry in raw_by_angle.get(angle) or []:
            verified.append((angle, entry, verify.verify_candidate(entry, intent)))
    verified.sort(key=lambda row: (row[2]["confidence"], row[2]["score"], _entry_views(row[1])), reverse=True)
    seen: set[str] = set()
    chosen: dict[Optional[str], list[dict]] = {angle: [] for angle in angles_effective}
    for angle, entry, result in verified:
        if len(chosen[angle]) >= per_angle:
            continue
        keys = verify.candidate_keys(entry)
        if not keys or any(key in seen for key in keys):
            continue
        seen.update(keys)
        chosen[angle].append(_apply_verification(entry, result, intents[angle]))
    payloads: list[dict] = []
    for angle in angles_effective:
        payloads.append(
            {
                "name": angle or "general",
                "query": _angle_query(subject, angle),
                "candidates": chosen[angle],
            }
        )
    return payloads, intents


def _deep_enrich(
    angle_payloads: list[dict],
    intents: dict[Optional[str], verify.Intent],
    angles_effective: list[Optional[str]],
    ytdlp: str,
    timeout: int = 45,
    max_workers: int = 6,
) -> int:
    """Enrich finalists with chapters/captions evidence from yt-dlp (metadata only)."""
    jobs: list[tuple[dict, dict, verify.Intent]] = []
    for angle, angle_obj in zip(angles_effective, angle_payloads):
        intent = intents[angle]
        for candidate in angle_obj.get("candidates") or []:
            jobs.append((angle_obj, candidate, intent))
    if not jobs:
        return 0
    cache_dir = str(cache_root() / "verify")

    def run(job: tuple[dict, dict, verify.Intent]) -> tuple[dict, dict, verify.Intent, dict]:
        angle_obj, candidate, intent = job
        try:
            lookup = verify.lookup_video_moments(
                candidate.get("url") or candidate.get("id"),
                verify.query_terms_for_intent(intent),
                ytdlp,
                subject_terms=verify.subject_terms_for_intent(intent),
                years=intent.years,
                timeout=timeout,
                cache_dir=cache_dir,
            )
        except Exception as exc:  # noqa: BLE001 - deep checks must never break find
            lookup = {
                "ok": False,
                "video_id": verify.extract_youtube_id(candidate.get("url") or candidate.get("id")),
                "cached": False,
                "status": "error",
                "error": _summarize_exception(exc, 200),
                "notes": [],
                "available": False,
                "chapters_count": 0,
                "transcript": None,
                "matches": [],
                "subject_mentioned": False,
                "subject_matches": [],
                "year_confirmed": False,
            }
        return angle_obj, candidate, intent, lookup

    workers = max(1, min(max_workers, len(jobs)))
    if workers == 1:
        results = [run(job) for job in jobs]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(run, jobs))

    touched: set[int] = set()
    for angle_obj, candidate, intent, lookup in results:
        base = {
            "confidence": candidate.get("confidence", 0.0),
            "score": candidate.get("score", 0.0),
            "signals": candidate.get("signals") or [],
        }
        updated = verify.apply_lookup(base, intent, lookup)
        candidate["confidence"] = updated["confidence"]
        candidate["score"] = updated["score"]
        candidate["signals"] = updated["signals"]
        candidate["deep"] = verify.summarize_lookup(lookup)
        quality = verify.quality_info(candidate, intent)
        candidate["quality"] = quality
        candidate["content_type"] = quality.get("content_type")
        candidate["authentic_source"] = bool(quality.get("authentic_source"))
        candidate["needs_visual_review"] = True
        touched.add(id(angle_obj))
    for angle_obj in angle_payloads:
        if id(angle_obj) in touched:
            angle_obj["candidates"].sort(
                key=lambda item: (
                    item.get("confidence") or 0.0,
                    item.get("score") or 0.0,
                    _entry_views(item),
                ),
                reverse=True,
            )
    return len(results)


def resolve_angles(pack: Optional[str], angles_arg: Optional[str], shots: bool) -> tuple[Optional[str], list[str]]:
    if angles_arg:
        angles: list[str] = []
        for raw in angles_arg.split(","):
            angle = _one_line(raw)
            if angle and angle.lower() not in [existing.lower() for existing in angles]:
                angles.append(angle)
        if not angles:
            raise ValueError("--angles was empty; pass comma-separated shot angles")
        return "custom", angles[:12]
    if pack:
        if pack not in PACKS:
            raise ValueError(f"unknown pack '{pack}' (choose from: {', '.join(sorted(PACKS))})")
        return pack, list(PACKS[pack])
    if shots:
        return "generic", list(PACKS["generic"])
    return None, []


def split_best_shots_subject(subject: str) -> tuple[str, bool]:
    """Turn 'Lewis Hamilton's best shots' into ('Lewis Hamilton', True)."""
    cleaned = _one_line(subject)
    match = PACK_SUFFIX_RE.match(cleaned)
    if match and match.group(1).strip():
        return match.group(1).strip(), True
    return cleaned, False


# --------------------------------------------------------------------------
# Direct downloads and manifest
# --------------------------------------------------------------------------

def _legacy_signal_text(signal: Optional[dict]) -> str:
    """Human-readable legacy `license` string derived from a structured signal."""
    if not signal:
        return NO_LICENSE
    spdx = signal.get("spdx")
    display = signal.get("display") or spdx
    label = signal.get("label")
    if spdx and display:
        if label and label != display and "version unspecified" not in str(display).lower():
            head = f"{display} ({label})"
        else:
            head = str(display)
    else:
        head = str(display or label or "Licence signal recorded")
    scope = signal.get("scope") or "unknown"
    confidence = signal.get("confidence") or "low"
    if scope == "page-level":
        caveat = "not proof of clearance or for embedded media"
    else:
        caveat = "not proof of clearance"
    return f"{head} — {scope} signal, {confidence} confidence; {caveat} — verify at source"


def _legacy_ytdlp_license_text(signal: Optional[dict]) -> str:
    """Legacy `license` string that keeps the raw yt-dlp text alongside normalization."""
    signal = signal or licensing.no_license_signal()
    raw = _one_line(signal.get("raw"), 200)
    label = str(signal.get("label") or "")
    if label == "standard YouTube licence / not detected":
        raw_note = f"yt-dlp metadata: {raw!r}; " if raw else "yt-dlp metadata; "
        return (
            f"standard YouTube licence / not detected ({raw_note}platform default is not a reuse "
            "licence; verify on source page)"
        )
    if signal.get("spdx"):
        display = signal.get("display") or signal.get("spdx")
        if raw and raw.upper() != "NA":
            return f"{raw} → {display} (yt-dlp metadata; verify on source page)"
        return f"{display} (yt-dlp metadata; verify on source page)"
    if raw and raw.upper() != "NA":
        return f"{raw} (yt-dlp metadata; verify on source page)"
    return NO_LICENSE


def _append_secondary_license_note(entry: dict) -> None:
    """Make recorded secondary rights (e.g. page-level work rights) visible in the legacy field."""
    extras = licensing.secondary_signals_for_entry(entry)
    if not extras:
        return
    marker = "Also recorded (secondary):"
    current = _one_line(entry.get("license")) or ""
    if marker in current:
        return
    note = marker + " " + "; ".join(licensing.secondary_summary(extra) for extra in extras[:4])
    entry["license"] = f"{current}; {note}" if current else note


def _secondary_license_suffix(entry: dict, limit: int = 3) -> str:
    """Short suffix for CLI markdown lines listing secondary rights signals."""
    extras = licensing.secondary_signals_for_entry(entry)
    if not extras:
        return ""
    return " | also recorded: " + "; ".join(
        licensing.secondary_summary(extra) for extra in extras[:limit]
    )


def _valid_timestamp(value: str) -> bool:
    value = value.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return True
    parts = value.split(":")
    if len(parts) == 2:
        return all(part.isdigit() for part in parts) and len(parts[1]) <= 2 and int(parts[1]) < 60
    if len(parts) == 3:
        return (
            parts[0].isdigit()
            and parts[1].isdigit()
            and parts[2].isdigit()
            and len(parts[1]) <= 2
            and len(parts[2]) <= 2
            and int(parts[1]) < 60
            and int(parts[2]) < 60
        )
    return False


def normalize_section(section: Optional[str]) -> Optional[str]:
    if not section:
        return None
    cleaned = section.strip().replace("–", "-").replace("—", "-")
    if cleaned.count("-") != 1:
        raise ValueError("--section must look like START-END, e.g. 00:04:25-00:04:43 or 265-283")
    start, end = [part.strip() for part in cleaned.split("-", 1)]
    if not _valid_timestamp(start) or not _valid_timestamp(end):
        raise ValueError("--section must look like START-END, e.g. 00:04:25-00:04:43 or 265-283")
    return f"{start}-{end}"


def _looks_direct(url: str) -> bool:
    return urllib.parse.urlsplit(url).path.lower().endswith(DIRECT_DOWNLOAD_EXTS)


def _looks_stream(url: str) -> bool:
    return urllib.parse.urlsplit(url).path.lower().endswith(embed.STREAM_EXTS)


def _looks_media(url: str) -> bool:
    return _looks_direct(url) or _looks_stream(url)


def _is_http_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


_KNOWN_MEDIA_TYPES = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-m4v",
    "video/ogg",
    "video/x-msvideo",
    "video/mpeg",
    "video/x-flv",
    "video/mp2t",
    "video/3gpp",
    "video/x-matroska",
    "audio/mpeg",
    "audio/mp4",
    "audio/aac",
    "audio/wav",
    "audio/x-wav",
    "audio/ogg",
    "audio/webm",
    "audio/flac",
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/svg+xml",
    "image/tiff",
    "image/avif",
    "application/ogg",
}
_BAD_CONTENT_TYPES = {
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-javascript",
    "application/rss+xml",
    "application/atom+xml",
    "application/problem+json",
    "application/x-www-form-urlencoded",
    "application/zip",
    "application/pdf",
}
_BAD_SNIFF_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<head",
    b"<body",
    b"<?xml",
    b"<error",
    b"%pdf-",
    b"pk\x03\x04",
)


def _looks_textual(sample: bytes) -> bool:
    if not sample:
        return True
    if sample.startswith(b"\xef\xbb\xbf"):
        sample = sample[3:]
    if b"\x00" in sample:
        return False
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError:
        printable = sum(1 for byte in sample if 32 <= byte < 127 or byte in (9, 10, 13))
        return printable / len(sample) > 0.9
    printable = sum(1 for char in text if char.isprintable() or char in "\r\n\t")
    return printable / max(1, len(text)) > 0.9


def _validate_media_response(first: bytes, content_type: str) -> None:
    """Reject HTML/JSON/XML error bodies even when a CDN serves them with HTTP 200."""
    ctype = (content_type or "").lower().split(";")[0].strip()
    sample = first[:512].lstrip(b"\xef\xbb\xbf \t\r\n")
    lowered = sample.lower()
    if ctype.startswith("text/") or ctype in _BAD_CONTENT_TYPES:
        raise DirectDownloadError(f"URL returned {ctype}, not media", fallback=True)
    if ctype.endswith("+xml") and ctype != "image/svg+xml":
        raise DirectDownloadError(f"URL returned {ctype}, not media", fallback=True)
    if not first:
        raise DirectDownloadError("downloaded file is empty", fallback=False)
    if ctype == "image/svg+xml":
        return
    if lowered.startswith(_BAD_SNIFF_PREFIXES):
        raise DirectDownloadError(
            "URL returned an HTML/XML/error document, not a media file", fallback=True
        )
    # Valid media is binary; a printable text/JSON prefix is a CDN/WAF error page
    # even when the Content-Type claims video/mp4.
    if lowered.startswith((b"{", b"[")) and _looks_textual(first):
        raise DirectDownloadError("URL returned JSON/text, not media", fallback=True)
    if _looks_textual(first):
        raise DirectDownloadError("URL returned text, not a media file", fallback=True)


def _request_stream(
    url: str, referer: Optional[str], timeout: int, *, range_start: Optional[int] = None
) -> Any:
    headers = {"User-Agent": _effective_media_ua(), "Accept": "*/*", "Accept-Encoding": "identity"}
    if referer:
        headers["Referer"] = _encode_url(referer)
    if range_start is not None and range_start > 0:
        headers["Range"] = f"bytes={range_start}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


class _RetryableDirect(Exception):
    def __init__(
        self,
        message: str,
        status: Optional[int] = None,
        retry_after: Optional[float] = None,
    ):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class _RestartDirectFresh(Exception):
    """The existing partial file cannot be resumed; retry without a Range header."""


def _is_retryable_status(code: int) -> bool:
    return code in _RETRYABLE_HTTP_STATUS or 500 <= code < 600


def _retry_delay(attempt_index: int, backoff: float) -> float:
    if backoff <= 0:
        return 0.0
    return min(DIRECT_MAX_BACKOFF, float(backoff) * (2 ** attempt_index))


def _parse_retry_after_header(value: Any) -> Optional[float]:
    """Parse Retry-After seconds or HTTP-date; malformed values are ignored."""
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


def _direct_retry_delay(exc: _RetryableDirect, attempt_index: int, backoff: float) -> float:
    """Bounded delay for a direct-download retry, respecting Retry-After + jitter."""
    if exc.retry_after is not None:
        base = min(DIRECT_MAX_RETRY_AFTER, max(0.0, float(exc.retry_after)))
        if backoff <= 0:
            return base
        jitter = random.uniform(0.0, min(1.0, max(0.1, base * 0.2)))
        return min(DIRECT_MAX_RETRY_AFTER, base + jitter)
    if exc.status == 429:
        base = _retry_delay(attempt_index, backoff)
        if base <= 0:
            return 0.0
        jitter = random.uniform(0.0, min(1.0, base * 0.5))
        return min(DIRECT_MAX_BACKOFF, base + jitter)
    return _retry_delay(attempt_index, backoff)


def _direct_name_base(media_url: str, title: Optional[str]) -> str:
    """Deterministic filename prefix for a direct download (resume-friendly).

    The digest comes from the requested URL (not the redirect target), so a
    signed/rotating CDN redirect still maps to the same ``.part`` file.
    """
    parsed = urllib.parse.urlsplit(media_url)
    stem_source = title or Path(parsed.path).stem or "media"
    digest = hashlib.sha1(media_url.encode("utf-8")).hexdigest()[:10]
    return f"{slugify(stem_source, 60)}-{digest}."


def _list_parts(target_dir: Path, name_base: str) -> list[Path]:
    parts: list[Path] = []
    try:
        entries = sorted(target_dir.iterdir(), key=lambda item: item.name)
    except OSError:
        return parts
    for entry in entries:
        if (
            entry.is_file()
            and entry.name.startswith(name_base)
            and entry.name.endswith(".part")
            and len(entry.name) > len(name_base) + len(".part")
        ):
            parts.append(entry)
    return parts


def _cleanup_parts(target_dir: Path, name_base: str) -> list[Path]:
    removed: list[Path] = []
    for part in _list_parts(target_dir, name_base):
        try:
            part.unlink()
            removed.append(part)
        except OSError:
            pass
    return removed


def _direct_extension(content_type: str, final_url: str) -> str:
    extension = CONTENT_TYPE_EXT.get(content_type)
    if not extension:
        path_ext = Path(urllib.parse.urlsplit(final_url).path).suffix.lower()
        extension = path_ext if path_ext in DIRECT_DOWNLOAD_EXTS else ".mp4"
    return extension


def _parse_content_range(value: Optional[str]) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """Parse ``bytes START-END/TOTAL`` or ``bytes */TOTAL``."""
    if not value:
        return None, None, None
    match = re.match(r"^\s*bytes\s+(?:(\d+)-(\d+)|\*)/(\d+|\*)\s*$", value, re.IGNORECASE)
    if not match:
        return None, None, None
    start = int(match.group(1)) if match.group(1) is not None else None
    end = int(match.group(2)) if match.group(2) is not None else None
    total = int(match.group(3)) if match.group(3) and match.group(3) != "*" else None
    return start, end, total


def _existing_part_is_media(part: Path, content_type: str) -> None:
    """Validate the start of an existing .part; raise _RestartDirectFresh if stale."""
    try:
        with open(part, "rb") as handle:
            head = handle.read(64 * 1024)
    except OSError as exc:
        raise _RestartDirectFresh(f"could not read existing .part: {exc}") from exc
    try:
        _validate_media_response(head, content_type)
    except DirectDownloadError as exc:
        raise _RestartDirectFresh(f"existing .part is not valid media: {exc}") from exc


def _direct_fetch_once(
    media_url: str,
    target_dir: Path,
    name_base: str,
    existing: Optional[Path],
    *,
    referer: Optional[str],
    timeout: int,
    cap: int,
    max_mb: int,
) -> dict:
    """Make one HTTP request, resuming ``existing`` with Range when possible."""
    existing_size = existing.stat().st_size if existing is not None else 0
    try:
        if existing is not None and existing_size > 0:
            response = _request_stream(media_url, referer, timeout, range_start=existing_size)
        else:
            response = _request_stream(media_url, referer, timeout)
    except urllib.error.HTTPError as exc:
        status = exc.code
        if status == 416 and existing is not None:
            headers = exc.headers
            content_range = headers.get("Content-Range") if headers else None
            _, _, total = _parse_content_range(content_range)
            content_type = (headers.get_content_type() or "").lower() if headers else ""
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            if total is not None and total > 0 and existing_size == total:
                if cap and total > cap:
                    raise DirectDownloadError(
                        f"file is larger than --max-mb {max_mb}. {_size_limit_guidance()}", fallback=False
                    )
                _existing_part_is_media(existing, content_type)
                final_url = getattr(exc, "url", None) or media_url
                extension = _direct_extension(content_type, final_url)
                if extension in embed.STREAM_EXTS:
                    raise DirectDownloadError(
                        "URL returned a streaming manifest; use yt-dlp/ffmpeg for HLS/DASH", fallback=True
                    )
                target = target_dir / f"{name_base}{extension.lstrip('.')}"
                if existing != target.with_name(target.name + ".part"):
                    raise _RestartDirectFresh("existing .part does not match this media type")
                return {
                    "target": target,
                    "part": existing,
                    "resumed_from": existing_size,
                    "downloaded": 0,
                    "already_complete": True,
                    "content_type": content_type,
                    "final_url": final_url,
                }
            raise _RestartDirectFresh("server rejected the Range request (HTTP 416); restarting from scratch")
        retry_after_raw = None
        try:
            headers = exc.headers
            if headers is not None and hasattr(headers, "get"):
                retry_after_raw = headers.get("Retry-After")
                if retry_after_raw is None:
                    retry_after_raw = headers.get("retry-after")
        except Exception:  # noqa: BLE001
            retry_after_raw = None
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        if _is_retryable_status(status):
            host = urllib.parse.urlsplit(media_url).netloc
            message = f"direct download failed: HTTP {status} from {host}"
            if status == 429:
                message += " (rate limited)"
            retry_after = _parse_retry_after_header(retry_after_raw)
            if retry_after is not None:
                message += f"; Retry-After {retry_after:g}s"
            raise _RetryableDirect(message, status=status, retry_after=retry_after)
        fallback = status in (400, 401, 403, 406, 451)
        raise DirectDownloadError(f"direct download failed: HTTP {status}", fallback=fallback, status=status) from None
    except DirectDownloadError:
        raise
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise _RetryableDirect(f"direct download failed: {exc}") from exc

    with response:
        status = getattr(response, "status", None) or response.getcode()
        final_url = response.geturl()
        content_type = (response.headers.get_content_type() or "").lower()
        content_range = response.headers.get("Content-Range")
        length_header = (response.headers.get("Content-Length") or "").strip()
        declared_remaining = int(length_header) if length_header.isdigit() else None
        range_start, range_end, range_total = _parse_content_range(content_range)
        appending = False
        offset = 0
        if existing is not None:
            if status == 206:
                if range_start is None or range_start != existing_size:
                    raise _RestartDirectFresh("server returned an unexpected byte range; restarting from scratch")
                if range_total is not None and cap and range_total > cap:
                    raise DirectDownloadError(
                        f"file is larger than --max-mb {max_mb}. {_size_limit_guidance()}", fallback=False
                    )
                if range_total is not None and range_end is not None and range_end >= range_total:
                    raise _RestartDirectFresh("server returned an invalid Content-Range; restarting from scratch")
                _existing_part_is_media(existing, content_type)
                appending = True
                offset = existing_size
            elif status == 200:
                # Server ignored Range (or never saw one): start over from byte 0.
                appending = False
                offset = 0
            else:
                raise _RestartDirectFresh(f"unexpected HTTP status {status} for a ranged request")
        else:
            if status == 200:
                offset = 0
            elif status == 206:
                if range_start not in (None, 0):
                    raise DirectDownloadError(
                        f"server returned a partial response starting at byte {range_start} without a range request",
                        fallback=False,
                    )
                offset = 0
            else:
                raise DirectDownloadError(
                    f"direct download failed: unexpected HTTP status {status}", fallback=False
                )

        extension = _direct_extension(content_type, final_url)
        if extension in embed.STREAM_EXTS:
            raise DirectDownloadError(
                "URL returned a streaming manifest; use yt-dlp/ffmpeg for HLS/DASH", fallback=True
            )
        target = target_dir / f"{name_base}{extension.lstrip('.')}"
        part = target.with_name(target.name + ".part")
        if appending and existing != part:
            raise _RestartDirectFresh("existing .part does not match this response's media type")
        if not appending and existing is not None and existing != part:
            _unlink_quiet(existing)

        if range_total is not None and cap and range_total > cap:
            raise DirectDownloadError(
                f"file is larger than --max-mb {max_mb}. {_size_limit_guidance()}", fallback=False
            )
        if declared_remaining is not None and cap and offset + declared_remaining > cap:
            raise DirectDownloadError(
                f"file is larger than --max-mb {max_mb}. {_size_limit_guidance()}", fallback=False
            )

        if appending:
            first = b""
        else:
            try:
                first = response.read(64 * 1024)
            except (OSError, http.client.HTTPException) as exc:
                raise _RetryableDirect(f"direct download interrupted: {exc}") from exc
            _validate_media_response(first, content_type)

        total = offset
        wrote = 0
        mode = "ab" if appending else "wb"
        try:
            with open(part, mode) as handle:
                if appending:
                    try:
                        chunk = response.read(1024 * 1024)
                    except (OSError, http.client.HTTPException) as exc:
                        raise _RetryableDirect(f"direct download interrupted: {exc}") from exc
                else:
                    chunk = first
                while chunk:
                    new_total = total + len(chunk)
                    if cap and new_total > cap:
                        raise DirectDownloadError(
                            f"file exceeds --max-mb {max_mb}; partial file removed. {_size_limit_guidance()}",
                            fallback=False,
                        )
                    handle.write(chunk)
                    total = new_total
                    wrote += len(chunk)
                    try:
                        chunk = response.read(1024 * 1024)
                    except (OSError, http.client.HTTPException) as exc:
                        raise _RetryableDirect(f"direct download interrupted: {exc}") from exc
        except DirectDownloadError:
            raise
        except OSError as exc:
            raise DirectDownloadError(f"direct download interrupted: {exc}", fallback=False) from exc

        if range_total is not None and total > range_total:
            raise DirectDownloadError("server sent more data than declared; removed partial file", fallback=False)
        if declared_remaining is not None and wrote < declared_remaining:
            if range_total is None or total != range_total:
                raise _RetryableDirect(f"connection closed after {wrote} of {declared_remaining} bytes")
        if range_total is not None and total < range_total:
            raise _RetryableDirect(f"incomplete response: got {total} of {range_total} bytes")
        if total == 0:
            raise DirectDownloadError("downloaded file is empty", fallback=False)
        return {
            "target": target,
            "part": part,
            "resumed_from": offset,
            "downloaded": wrote,
            "already_complete": False,
            "content_type": content_type,
            "final_url": final_url,
        }


# --------------------------------------------------------------------------
# Wikimedia Commons metadata and source-page provenance
# --------------------------------------------------------------------------

COMMONS_API_URL = "https://commons.wikimedia.org/w/api.php"
SOURCE_PAGE_TIMEOUT = 10
SOURCE_PAGE_MAX_BYTES = 1_500_000


def _page_title_from_url(url: Optional[str]) -> Optional[str]:
    try:
        path = urllib.parse.urlsplit(str(url or "")).path or ""
    except ValueError:
        return None
    name = Path(urllib.parse.unquote(path)).name
    if not name:
        return None
    stripped = re.sub(r"(?i)^file:", "", name)
    human = _humanize_slug(stripped)
    return _one_line(human, 200) if human else None


def _fetch_commons_file_metadata(
    page_url: str, *, timeout: int = SOURCE_PAGE_TIMEOUT, retries: int = 1
) -> dict:
    """Fetch MediaWiki ``prop=imageinfo&iiprop=extmetadata`` for a Commons File page."""
    canonical = (
        licensing.normalize_commons_file_page(page_url)
        or licensing.commons_file_page_from_upload_url(page_url)
        or licensing.commons_file_page_from_title(page_url)
    )
    if not canonical:
        raise ValueError("not a Wikimedia Commons File page URL")
    title = licensing.commons_file_title_from_page_url(canonical) or _page_title_from_url(canonical)
    fallback_title = title or _page_title_from_url(canonical)
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "titles": title or fallback_title or "",
        "prop": "imageinfo",
        "iiprop": "extmetadata|url|size|mime",
        "iiurlwidth": "640",
        "redirects": "1",
    }
    api_url = COMMONS_API_URL + "?" + urllib.parse.urlencode(params)
    payload = scout.get_json(
        api_url,
        timeout=max(3, min(30, int(timeout))),
        retries=max(0, min(2, int(retries))),
        max_bytes=SOURCE_PAGE_MAX_BYTES,
    )
    if not isinstance(payload, dict):
        raise RuntimeError("Wikimedia Commons API returned a non-object response")
    if payload.get("error"):
        error = payload.get("error")
        code = error.get("code") if isinstance(error, dict) else str(error)
        raise RuntimeError(f"Wikimedia API error: {code or 'unknown'}")
    pages = (payload.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):
        pages = list(pages.values())
    page = next(
        (item for item in pages if isinstance(item, dict) and item.get("imageinfo")),
        next((item for item in pages if isinstance(item, dict)), None),
    )
    if not page or page.get("missing") or not page.get("imageinfo"):
        return {
            "kind": "commons",
            "page_url": canonical,
            "page_title": fallback_title,
            "publisher": "Wikimedia Commons",
            "creator": None,
            "signals": [],
            "primary": None,
            "license_url": None,
            "parsed": None,
            "error": "Commons File page not found",
        }
    imageinfo = (page.get("imageinfo") or [{}])[0]
    if not isinstance(imageinfo, dict):
        imageinfo = {}
    parsed = licensing.parse_commons_extmetadata(
        imageinfo.get("extmetadata") or {},
        page_url=canonical,
        page_title=_one_line(page.get("title"), 200) or fallback_title,
    )
    resolved_title = _one_line(page.get("title"), 200) or parsed.get("page_title") or fallback_title
    parsed["page_title"] = resolved_title
    primary = parsed.get("signal") if isinstance(parsed.get("signal"), dict) else None
    signals = [item for item in (parsed.get("signals") or []) if isinstance(item, dict)]
    return {
        "kind": "commons",
        "page_url": canonical,
        "page_title": resolved_title,
        "publisher": "Wikimedia Commons",
        "creator": parsed.get("creator"),
        "signals": signals,
        "primary": primary,
        "license_url": parsed.get("license_url") or (primary.get("url") if primary else None),
        "parsed": parsed,
        "imageinfo": {
            "url": imageinfo.get("url"),
            "descriptionurl": imageinfo.get("descriptionurl"),
            "mime": imageinfo.get("mime"),
            "width": imageinfo.get("width"),
            "height": imageinfo.get("height"),
        },
        "error": None,
    }


def _fetch_source_page_context(
    page_url: str, *, timeout: int = SOURCE_PAGE_TIMEOUT, retries: int = 1
) -> dict:
    """Fetch page title and page-level licence evidence for a source/provenance page.

    Wikimedia Commons File pages use the public MediaWiki extmetadata API (no
    HTML scraping); other pages use the bounded static HTML extractor. Failures
    are reported in ``error`` and never block an explicit download.
    """
    raw_url = str(page_url or "").strip()
    commons_page = (
        licensing.normalize_commons_file_page(raw_url)
        or licensing.commons_file_page_from_upload_url(raw_url)
    )
    if commons_page:
        try:
            return _fetch_commons_file_metadata(commons_page, timeout=timeout, retries=retries)
        except Exception as exc:  # noqa: BLE001 - best-effort provenance enrichment
            return {
                "kind": "commons",
                "page_url": commons_page,
                "page_title": licensing.commons_file_title_from_page_url(commons_page)
                or _page_title_from_url(commons_page),
                "publisher": "Wikimedia Commons",
                "creator": None,
                "signals": [],
                "primary": None,
                "license_url": None,
                "parsed": None,
                "error": _summarize_exception(exc, 240),
            }
    try:
        final_page, html_text = embed.fetch_html(
            raw_url,
            timeout=max(3, min(20, int(timeout))),
            max_bytes=2_000_000,
        )
        extracted = embed.extract_embedded(html_text, final_page)
    except Exception as exc:  # noqa: BLE001 - best-effort provenance enrichment
        return {
            "kind": "page",
            "page_url": raw_url,
            "page_title": _page_title_from_url(raw_url),
            "publisher": None,
            "creator": None,
            "signals": [],
            "primary": None,
            "license_url": None,
            "error": _summarize_exception(exc, 240),
        }
    page_signal = extracted.get("license") if isinstance(extracted.get("license"), dict) else None
    signals = licensing.merge_signals(extracted.get("license_signals"), page_signal)
    license_url = extracted.get("license_url")
    if not signals and license_url:
        derived = licensing.signal_from_evidence(
            url=license_url,
            scope="page-level",
            confidence="medium",
            source="page-link",
            reason=(
                "Licence URL detected on the source page; page-level signal only, "
                "not proof of clearance."
            ),
            rights_basis="page",
        )
        signals = [derived]
        page_signal = derived
    primary = (
        page_signal
        if isinstance(page_signal, dict) and licensing._has_evidence(page_signal)
        else (signals[0] if signals else None)
    )
    resolved_url = final_page or raw_url
    return {
        "kind": "page",
        "page_url": resolved_url,
        "page_title": _one_line(extracted.get("title"), 200) or _page_title_from_url(resolved_url),
        "publisher": None,
        "creator": None,
        "signals": signals,
        "primary": primary,
        "license_url": license_url or (primary.get("url") if primary else None),
        "error": None,
    }


def _commons_context_for_url(
    url: str, *, timeout: int = SOURCE_PAGE_TIMEOUT, retries: int = 1
) -> Optional[dict]:
    page = (
        licensing.normalize_commons_file_page(url)
        or licensing.commons_file_page_from_upload_url(url)
    )
    if not page:
        return None
    return _fetch_source_page_context(page, timeout=timeout, retries=retries)


def _signal_confidence_rank(value: Any) -> int:
    return {"high": 3, "medium": 2, "low": 1}.get(str(value or "").strip().lower(), 0)


def _apply_source_page_context(entry: dict, context: Optional[dict]) -> None:
    """Merge fetched source-page provenance and page-level signals into a manifest entry.

    Existing platform/media primary signals are never overwritten: page-level
    signals are added to ``license_signals`` and surfaced in the legacy
    ``license`` string. When no primary signal exists, the page-level signal is
    the best available evidence and becomes primary with its page-level scope.
    """
    if not isinstance(entry, dict) or not isinstance(context, dict):
        return
    page_url = context.get("page_url")
    if _is_http_url(str(page_url or "")):
        entry["origin_page"] = str(page_url)
        if not entry.get("license_checked_on"):
            entry["license_checked_on"] = str(page_url)
    page_title = _one_line(context.get("page_title"), 200)
    if page_title and not _one_line(entry.get("page_title")):
        entry["page_title"] = page_title
    if context.get("error"):
        entry["source_page_error"] = _one_line(context.get("error"), 240)

    context_publisher = _one_line(context.get("publisher"), 160)
    context_creator = _one_line(context.get("creator"), 200)
    current_publisher = _one_line(entry.get("publisher"), 160)
    current_creator = _one_line(entry.get("creator"), 160)
    if context_publisher:
        entry["publisher"] = context_publisher
        if context_creator:
            publisher_like = {
                context_publisher,
                current_publisher,
                _human_hostname(entry.get("source_url")),
                _human_hostname(entry.get("direct_url")),
                "upload.wikimedia.org",
                "commons.wikimedia.org",
            }
            if (
                not current_creator
                or current_creator in publisher_like
                or _is_cdn_host(_human_hostname(current_creator))
                or current_creator.lower().startswith("unknown")
                or re.match(r"^(?:https?:)?//\S+$", current_creator, re.I)
            ):
                entry["creator"] = context_creator
        elif not current_creator or current_creator == current_publisher:
            entry["creator"] = context_publisher
    elif page_url:
        if (
            not current_publisher
            or _is_cdn_host(_human_hostname(current_publisher))
            or current_publisher.lower().startswith("unknown")
        ):
            readable = _readable_publisher(str(page_url), entry.get("source_url"))
            if readable and readable != "Unknown":
                entry["publisher"] = readable
        if not entry.get("creator") and entry.get("publisher"):
            entry["creator"] = entry["publisher"]

    signals = [
        item
        for item in (context.get("signals") or [])
        if isinstance(item, dict) and licensing._has_evidence(item)
    ]
    primary = context.get("primary")
    if not (isinstance(primary, dict) and licensing._has_evidence(primary)):
        primary = signals[0] if signals else None
    if not isinstance(primary, dict) or not licensing._has_evidence(primary):
        legacy_url = context.get("license_url")
        if legacy_url and _is_no_license(entry.get("license")):
            derived = licensing.signal_from_evidence(
                url=str(legacy_url),
                scope="page-level",
                confidence="medium",
                source="page-link",
                reason="Licence URL recorded for the source page; page-level signal only, not clearance.",
                rights_basis="page",
            )
            if licensing._has_evidence(derived):
                primary, signals = derived, [derived]
        if not isinstance(primary, dict) or not licensing._has_evidence(primary):
            return
    page_signals = licensing.merge_signals(primary, signals)
    existing_primary = (
        licensing.signal_from_entry(entry) if _entry_has_primary_signal(entry) else None
    )
    promote_page_signal = bool(
        existing_primary
        and primary
        and str(existing_primary.get("source") or "").startswith("open-source:")
        and primary.get("scope") == "page-level"
        and primary.get("rights_basis") == "underlying-work"
        and _signal_confidence_rank(primary.get("confidence"))
        > _signal_confidence_rank(existing_primary.get("confidence"))
    )
    if not _entry_has_primary_signal(entry) or promote_page_signal:
        combined = page_signals
        if promote_page_signal and existing_primary:
            combined = licensing.merge_signals(
                primary,
                signals,
                [existing_primary],
                entry.get("license_signals") or [],
            )
        entry.update(licensing.entry_fields(primary, combined))
        if not entry.get("license_url") or promote_page_signal:
            entry["license_url"] = primary.get("url") or context.get("license_url")
        entry["license"] = _legacy_signal_text(primary)
        if len(combined) > 1:
            _append_secondary_license_note(entry)
        return
    if "license_scope" not in entry:
        legacy = licensing.from_ytdlp(
            {"license": entry.get("license"), "extractor_key": entry.get("extractor")}
        )
        if legacy.get("source") == "none" or not licensing._has_evidence(legacy):
            legacy = licensing.from_loose(entry.get("license"), entry.get("license_url")) or legacy
        if licensing._has_evidence(legacy):
            entry.update(
                licensing.entry_fields(
                    legacy, licensing.merge_signals(entry.get("license_signals"), page_signals)
                )
            )
        else:
            entry["license_signals"] = licensing.merge_signals(
                entry.get("license_signals"), page_signals
            )
    else:
        entry["license_signals"] = licensing.merge_signals(
            entry.get("license_signals"), page_signals
        )
    _append_secondary_license_note(entry)


def download_direct(
    media_url: str,
    out_dir: Any,
    *,
    referer: Optional[str] = None,
    source_page: Optional[str] = None,
    origin_page: Optional[str] = None,
    page_title: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    angle: Optional[str] = None,
    shot: Optional[str] = None,
    license_str: Optional[str] = None,
    license_url: Optional[str] = None,
    license_signal: Optional[dict] = None,
    license_signals: Optional[list[dict]] = None,
    max_mb: int = 0,
    max_duration: int = 0,
    method: str = "direct",
    timeout: int = 30,
    extra: Optional[dict] = None,
    require_extension: bool = True,
    retries: int = DIRECT_RETRIES,
    backoff: float = DIRECT_BACKOFF,
    transcode: Optional[str] = None,
) -> dict:
    """Download a direct media URL with urllib only. Returns {entry, path}.

    The target name is deterministic (``<slug>-<sha1(url)[:10]><ext>``), and an
    existing ``.part`` file is resumed with HTTP Range when the server supports
    it. Range requests that come back 200 restart from zero; 416 finalizes an
    already-complete partial or restarts fresh. Transient network errors and
    5xx/408/429 responses are retried with exponential backoff. Partial files
    are removed on every failure.

    With ``require_extension=False`` an extensionless URL is accepted when the
    server returns a real media content type (validated by :func:`_validate_media_response`).
    """
    media_url = _encode_url(media_url)
    if not _is_http_url(media_url):
        raise DirectDownloadError("URL must start with http:// or https://", fallback=False)
    if require_extension and not _looks_direct(media_url):
        raise DirectDownloadError("not a direct media URL", fallback=False)
    if transcode and transcode != "h264":
        raise DirectDownloadError(
            f"unsupported --transcode value '{transcode}' (only h264 is supported)", fallback=False
        )
    ffmpeg = find_ffmpeg() if transcode == "h264" else None
    if transcode == "h264" and (not ffmpeg or not shutil.which("ffprobe")):
        raise DirectDownloadError("--transcode h264 needs both ffmpeg and ffprobe on PATH", fallback=False)

    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    cap = int(max_mb) * 1024 * 1024 if max_mb and int(max_mb) > 0 else 0
    limit = max(0, int(max_duration or 0))
    name_base = _direct_name_base(media_url, title)

    attempts = max(1, int(retries) + 1)
    last_error: Optional[DirectDownloadError] = None
    attempt = 0
    restarts = 0
    fresh_only = False
    final: Optional[dict] = None
    try:
        while attempt < attempts:
            existing: Optional[Path] = None
            if not fresh_only:
                parts = _list_parts(target_dir, name_base)
                if parts:
                    existing = parts[0]
                    if existing.stat().st_size == 0:
                        _unlink_quiet(existing)
                        existing = None
            if existing is not None and cap and existing.stat().st_size > cap:
                raise DirectDownloadError(
                    f"file is larger than --max-mb {max_mb}. {_size_limit_guidance()}", fallback=False
                )
            try:
                final = _direct_fetch_once(
                    media_url,
                    target_dir,
                    name_base,
                    existing,
                    referer=referer,
                    timeout=timeout,
                    cap=cap,
                    max_mb=max_mb,
                )
                break
            except _RestartDirectFresh as exc:
                restarts += 1
                fresh_only = True
                _cleanup_parts(target_dir, name_base)
                if restarts > 2:
                    raise DirectDownloadError(str(exc), fallback=False) from exc
                continue
            except _RetryableDirect as exc:
                attempt += 1
                last_error = DirectDownloadError(str(exc), fallback=False, status=exc.status)
                if exc.retry_after is not None and exc.retry_after > DIRECT_MAX_RETRY_AFTER:
                    raise DirectDownloadError(
                        f"{exc} — server asked to wait {exc.retry_after:g}s, above the "
                        f"{DIRECT_MAX_RETRY_AFTER:g}s retry cap; not retrying to respect rate limits. "
                        "Wait and try again later, or set a contactable SOURCE_ANYTHING_CONTACT / "
                        "SOURCE_ANYTHING_WEB_UA.",
                        fallback=False,
                        status=exc.status,
                    ) from exc
                if attempt >= attempts:
                    if exc.status == 429:
                        raise DirectDownloadError(
                            f"{exc} — still rate limited after {attempts} attempt(s); giving up cleanly. "
                            "Wait and try again later instead of retrying aggressively.",
                            fallback=False,
                            status=exc.status,
                        ) from exc
                    raise last_error from exc
                delay = _direct_retry_delay(exc, attempt - 1, backoff)
                eprint(
                    f"[sa] direct download failed ({exc}); retry {attempt}/{attempts - 1} in {delay:g}s"
                )
                if delay > 0:
                    time.sleep(delay)
                continue
        if final is None:
            raise last_error or DirectDownloadError("direct download failed", fallback=False)
    except DirectDownloadError:
        _cleanup_parts(target_dir, name_base)
        raise
    except Exception as exc:  # noqa: BLE001
        _cleanup_parts(target_dir, name_base)
        raise DirectDownloadError(f"direct download interrupted: {exc}", fallback=False) from exc
    except BaseException:
        removed_parts = _cleanup_parts(target_dir, name_base)
        _record_cleaned_partials(target_dir, removed_parts)
        raise

    target = Path(final["target"])
    part = Path(final["part"])
    try:
        part.replace(target)
    except OSError as exc:
        _cleanup_parts(target_dir, name_base)
        raise DirectDownloadError(f"could not finalize download: {exc}", fallback=False) from exc

    probe = _probe_media(target)
    duration = probe.get("duration")
    if limit and isinstance(duration, (int, float)) and duration > limit:
        _unlink_quiet(target)
        raise DurationLimitError(
            f"downloaded media is {float(duration):.1f}s, longer than --max-duration {limit}s; removed it. "
            f"{_duration_limit_guidance(limit, duration)}"
        )
    transcode_fields: dict[str, Any] = {}
    if transcode == "h264" and probe.get("video_codec") and not probe.get("editor_ready"):
        source_codecs = {
            key: probe.get(key) for key in ("video_codec", "audio_codec", "container") if probe.get(key)
        }
        try:
            old_target = target
            target = _transcode_to_h264(target, ffmpeg or "ffmpeg")
        except Exception as exc:  # noqa: BLE001
            eprint(f"[sa] warning: transcode to H.264 failed ({exc}); keeping {target.name}")
            transcode_fields = {"transcode": "h264", "transcode_failed": str(exc)[:240]}
        else:
            new_probe = _probe_media(target)
            if new_probe.get("video_codec"):
                probe = new_probe
            transcode_fields = {"transcode": "h264", "transcode_source": source_codecs}
            eprint(f"[sa] transcoded {old_target.name} -> {target.name} (H.264/AAC MP4)")

    _warn_if_not_editor_ready(target, probe)
    final_url = final.get("final_url") or media_url
    page = source_page or final_url
    origin = origin_page if _is_http_url(str(origin_page or "")) else None
    commons_context: Optional[dict] = None
    if not origin:
        commons_page = (
            licensing.commons_file_page_from_upload_url(final_url)
            or licensing.commons_file_page_from_upload_url(media_url)
            or licensing.normalize_commons_file_page(page)
        )
        if commons_page:
            commons_context = _fetch_source_page_context(
                commons_page, timeout=SOURCE_PAGE_TIMEOUT, retries=1
            )
    resolved_publisher = _normalize_publisher(publisher, origin or page) or _readable_publisher(
        origin or page, final_url
    )
    resolved_creator = _normalize_publisher(creator, origin or page) or resolved_publisher
    resolved_title = _readable_media_title(title, page, fallback=target.name)
    signal = license_signal
    extra_signals = list(license_signals or [])
    if signal is None and (license_str or license_url):
        signal = licensing.from_loose(license_str, license_url)
    if signal is not None:
        structured = licensing.entry_fields(signal, extra_signals)
        entry_license_url = signal.get("url") or license_url
        entry_license = license_str or _legacy_signal_text(signal)
    else:
        structured = licensing.entry_fields(None)
        entry_license_url = license_url
        entry_license = license_str or NO_LICENSE
    entry = {
        "file": target.name,
        "source_url": page,
        "direct_url": final_url,
        "title": resolved_title,
        "publisher": resolved_publisher,
        "creator": resolved_creator,
        "license": entry_license,
        "license_url": entry_license_url,
        "rights_note": RIGHTS_NOTE,
        "section": None,
        "method": method,
        "downloaded_at": utc_now(),
        "bytes": target.stat().st_size,
        "duration": probe.get("duration"),
        "angle": angle,
        "shot": shot,
    }
    if origin:
        entry["origin_page"] = origin
    if page_title:
        entry["page_title"] = _one_line(page_title, 200)
    entry.update(_media_manifest_fields(probe))
    entry.update(transcode_fields)
    if final.get("resumed_from"):
        entry["resumed_from_bytes"] = final["resumed_from"]
    entry.update(structured)
    if extra_signals:
        _append_secondary_license_note(entry)
    if extra:
        entry.update(extra)
    if commons_context is not None:
        _apply_source_page_context(entry, commons_context)
    return {"entry": entry, "path": str(target)}


def _find_info_json(file_path: Path) -> Optional[Path]:
    direct = file_path.with_suffix(".info.json")
    if direct.exists():
        return direct
    parent = file_path.parent
    try:
        for candidate in parent.iterdir():
            if candidate.is_file() and candidate.name.startswith(file_path.stem) and candidate.name.endswith(".info.json"):
                return candidate
    except OSError:
        pass
    return None


def _remove_new_files(directory: Path, before_names: set[str], keep: Optional[set[str]] = None) -> list[Path]:
    """Delete files created in this call; used for partial/failed yt-dlp output."""
    keep = keep or set()
    removed: list[Path] = []
    try:
        current = list(directory.iterdir())
    except OSError:
        return removed
    for path in current:
        if not path.is_file() or path.name in before_names or path.name in keep:
            continue
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            pass
    return removed


def _path_from_ytdlp_stdout(stdout: str, out_dir: Path) -> Optional[Path]:
    for line in reversed((stdout or "").splitlines()):
        text = line.strip()
        if not text or text.startswith("["):
            continue
        candidate = Path(text).expanduser()
        if candidate.exists() and candidate.is_file():
            return candidate.resolve()
        joined = (out_dir / text).resolve()
        if joined.exists() and joined.is_file():
            return joined
    return None


def _ytdlp_output_template(target_dir: Path, section: Optional[str] = None) -> str:
    """Build a yt-dlp output template, escaping literal % in the directory."""
    escaped_dir = str(target_dir).replace("%", "%%")
    tag = f" [{section.replace(':', '.')}]" if section else ""
    return str(Path(escaped_dir) / f"%(title).90s [%(id)s]{tag}.%(ext)s")


def ytdlp_format_selector(max_height: int, ffmpeg_available: bool) -> str:
    """yt-dlp -f selector: editor-ready H.264/AAC MP4 first when ffmpeg can merge.

    With ffmpeg, prefers H.264 (avc1) video + AAC (mp4a/m4a) audio in MP4 up to
    the height cap, then falls back to the previous MP4/M4A selector, then any
    video+audio, then the best single file. Without ffmpeg it keeps the
    single-file selector unchanged.
    """
    height = max(144, min(4320, int(max_height or 1080)))
    if not ffmpeg_available:
        return f"b[height<={height}][ext=mp4]/b[height<={height}]/b"
    return (
        f"bv*[height<={height}][vcodec^=avc1][ext=mp4]+ba[acodec^=mp4a][ext=m4a]/"
        f"bv*[height<={height}][vcodec^=avc1]+ba[acodec^=mp4a]/"
        f"bv*[height<={height}][vcodec^=avc1]+ba/"
        f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
        f"bv*[height<={height}]+ba/b[height<={height}]/b"
    )


_YTDLP_NON_RETRYABLE_MARKERS = (
    "sign in",
    "log in",
    "login",
    "cookies",
    "captcha",
    "not a bot",
    "confirm you",
    "challenge",
    "unsupported url",
    "video unavailable",
    "private video",
    "not available",
    "requested format is not available",
    "members-only",
    "members only",
    "copyright",
    "drm",
    "age-restricted",
    "age restricted",
    "removed by the uploader",
)


def _is_transient_ytdlp_error(text: str) -> bool:
    """True for transient yt-dlp network/403/5xx failures worth one bounded retry."""
    lowered = (text or "").lower()
    if not lowered.strip():
        return False
    if any(marker in lowered for marker in _YTDLP_NON_RETRYABLE_MARKERS):
        return False
    for match in re.finditer(r"http error (\d{3})", lowered):
        if int(match.group(1)) in _YTDLP_RETRYABLE_HTTP_STATUS:
            return True
    markers = (
        "timed out",
        "timeout",
        "connection reset",
        "connection refused",
        "connection aborted",
        "remote end closed connection",
        "temporary failure in name resolution",
        "name or service not known",
        "network is unreachable",
        "urlopen error",
        "incompleteread",
        "eof occurred",
        "transport error",
        "broken pipe",
        "read operation timed out",
        "service unavailable",
        "bad gateway",
        "gateway timeout",
        "internal server error",
    )
    return any(marker in lowered for marker in markers)


def download_via_ytdlp(
    url: str,
    out_dir: Any,
    *,
    section: Optional[str] = None,
    max_height: int = DEFAULT_MAX_HEIGHT,
    max_mb: int = DEFAULT_MAX_MB,
    max_duration: int = 0,
    referer: Optional[str] = None,
    ytdlp: Optional[str] = None,
    allow_install: bool = True,
    source_url: Optional[str] = None,
    timeout: int = 900,
    transcode: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    origin_page: Optional[str] = None,
    page_title: Optional[str] = None,
    angle: Optional[str] = None,
    shot: Optional[str] = None,
    transient_retries: int = YTDLP_TRANSIENT_RETRIES,
    retry_backoff: float = YTDLP_RETRY_BACKOFF,
) -> dict:
    """Download with yt-dlp and return one {entry, path} record.

    Non-zero yt-dlp failures that look transient (HTTP 403/408/425/429/5xx or
    connection/timeout errors) get one bounded retry with a short backoff;
    login/challenge/unsupported-URL errors are raised without retrying.
    """
    binary = ytdlp or find_ytdlp(allow_install=allow_install)
    if not binary:
        raise RuntimeError(
            "yt-dlp is not available. Install it on PATH, set YT_DLP=/path/to/yt-dlp, or allow auto-install."
        )
    if not _is_http_url(url):
        raise RuntimeError("URL must start with http:// or https://")
    if transcode and transcode != "h264":
        raise RuntimeError(f"unsupported --transcode value '{transcode}' (only h264 is supported)")
    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    section = normalize_section(section)
    ffmpeg = find_ffmpeg()
    if transcode == "h264" and (not ffmpeg or not shutil.which("ffprobe")):
        raise RuntimeError("--transcode h264 needs both ffmpeg and ffprobe on PATH")
    if section and not ffmpeg:
        raise RuntimeError("--section needs ffmpeg on PATH (yt-dlp uses it to cut the clip)")
    limit = max(0, int(max_duration or 0))
    fmt = ytdlp_format_selector(max_height, bool(ffmpeg))
    template = _ytdlp_output_template(target_dir, section)

    command = [
        binary,
        "--no-warnings",
        "--no-playlist",
        "--no-progress",
        "--write-info-json",
        "--print",
        "after_move:filepath",
        "-f",
        fmt,
        "-o",
        template,
    ]
    if limit and not section:
        # "<=?" also matches when duration metadata is missing; post-check below.
        # --no-quiet keeps yt-dlp's "does not pass filter" notice on stdout
        # (--print otherwise implies quiet and hides why nothing was downloaded).
        command += ["--match-filter", f"duration <=? {limit}", "--no-quiet"]
    if max_mb and int(max_mb) > 0:
        command += ["--max-filesize", f"{int(max_mb)}M"]
    if ffmpeg:
        command += ["--merge-output-format", "mp4"]
    if section:
        command += ["--download-sections", f"*{section}", "--force-keyframes-at-cuts"]
    if referer:
        command += ["--referer", _encode_url(referer)]
    command.append(url)

    retries_left = max(0, int(transient_retries))
    retry_attempt = 0
    while True:
        before_files = {path.name for path in target_dir.iterdir() if path.is_file()}
        try:
            proc = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
            )
        except subprocess.TimeoutExpired:
            _remove_new_files(target_dir, before_files)
            raise RuntimeError(f"yt-dlp timed out after {timeout}s")
        except KeyboardInterrupt:
            removed_files = _remove_new_files(target_dir, before_files)
            _record_cleaned_partials(target_dir, removed_files)
            raise
        if proc.returncode == 0:
            break
        _remove_new_files(target_dir, before_files)
        raw_detail = f"{proc.stderr or ''}\n{proc.stdout or ''}"
        lower_raw = raw_detail.lower()
        detail = _summarize_ytdlp_error(proc.stderr or "", proc.stdout or "", proc.returncode)
        if max_mb and int(max_mb) > 0 and ("max-filesize" in lower_raw or "max_filesize" in lower_raw):
            raise DownloadLimitError(
                f"download did not complete within --max-mb {max_mb}; removed partial files. "
                f"{_size_limit_guidance()}"
            )
        if limit and not section and (
            "does not pass filter" in lower_raw or "filtered out" in lower_raw or "duration <=?" in lower_raw
        ):
            raise DurationLimitError(
                f"video is longer than --max-duration {limit}s; skipped without downloading. "
                f"{_duration_limit_guidance(limit)}"
            )
        if retries_left > 0 and _is_transient_ytdlp_error(raw_detail):
            retries_left -= 1
            retry_attempt += 1
            delay = max(0.0, float(retry_backoff or 0.0))
            eprint(
                f"[sa] yt-dlp transient failure ({_one_line(detail, 140)}); "
                f"retry {retry_attempt} in {delay:g}s ..."
            )
            _verbose_log("yt-dlp stderr (retrying)", proc.stderr or "")
            if delay > 0:
                time.sleep(delay)
            continue
        _verbose_log("yt-dlp stderr", proc.stderr or "")
        raise RuntimeError(f"yt-dlp failed: {detail}")

    file_path = _path_from_ytdlp_stdout(proc.stdout, target_dir)
    if not file_path or not file_path.exists():
        _remove_new_files(target_dir, before_files)
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
        if limit and not section and ("pass filter" in combined or not (max_mb and int(max_mb) > 0)):
            raise DurationLimitError(
                f"video is longer than --max-duration {limit}s; skipped without downloading. "
                f"{_duration_limit_guidance(limit)}"
            )
        if max_mb and int(max_mb) > 0:
            raise DownloadLimitError(
                f"download did not complete within --max-mb {max_mb}; removed partial files. "
                f"{_size_limit_guidance()}"
            )
        raise RuntimeError("yt-dlp finished without a completed output file; removed any partial files")

    cap = int(max_mb) * 1024 * 1024 if max_mb and int(max_mb) > 0 else 0
    if cap and file_path.stat().st_size > cap:
        _remove_new_files(target_dir, before_files)
        _unlink_quiet(file_path)
        raise DownloadLimitError(
            f"downloaded file is larger than --max-mb {max_mb}; removed it. {_size_limit_guidance()}"
        )

    info: dict = {}
    info_path = _find_info_json(file_path)
    if info_path:
        try:
            info = json.loads(info_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            info = {}
        try:
            info_path.unlink()
        except OSError:
            pass

    # Normalize fullwidth/awkward punctuation in the generated filename (e.g. "：" or "｜").
    normalized_name = _normalize_filename(file_path.name)
    if normalized_name != file_path.name:
        new_path = _unique_path(target_dir, normalized_name)
        try:
            file_path.replace(new_path)
        except OSError:
            pass
        else:
            file_path = new_path

    probe = _probe_media(file_path)
    if limit:
        actual_duration = probe.get("duration")
        if actual_duration is None and not section:
            actual_duration = info.get("duration")
        if isinstance(actual_duration, (int, float)) and actual_duration > limit:
            _remove_new_files(target_dir, before_files)
            _unlink_quiet(file_path)
            raise DurationLimitError(
                f"video is {float(actual_duration):.1f}s, longer than --max-duration {limit}s; "
                f"removed the downloaded file. {_duration_limit_guidance(limit, actual_duration)}"
            )
    _remove_new_files(target_dir, before_files, keep={file_path.name})

    transcode_fields: dict[str, Any] = {}
    if transcode == "h264" and probe.get("video_codec") and not probe.get("editor_ready"):
        source_codecs = {
            key: probe.get(key) for key in ("video_codec", "audio_codec", "container") if probe.get(key)
        }
        try:
            old_path = file_path
            file_path = _transcode_to_h264(file_path, ffmpeg or "ffmpeg")
        except Exception as exc:  # noqa: BLE001
            eprint(f"[sa] warning: transcode to H.264 failed ({exc}); keeping {file_path.name}")
            transcode_fields = {"transcode": "h264", "transcode_failed": str(exc)[:240]}
        else:
            new_probe = _probe_media(file_path)
            if new_probe.get("video_codec"):
                probe = new_probe
            transcode_fields = {"transcode": "h264", "transcode_source": source_codecs}
            eprint(f"[sa] transcoded {old_path.name} -> {file_path.name} (H.264/AAC MP4)")

    signal = licensing.from_ytdlp(info)
    description_signals = licensing.rights_signals_from_text(
        info.get("description") if isinstance(info.get("description"), str) else None,
        source="yt-dlp:description",
        confidence="medium",
        rights_basis="underlying-work",
        context_label="yt-dlp uploader description",
        pd_phrase="declared in uploader description",
        rights_phrase="declared in uploader description",
    )
    license_signal = _legacy_ytdlp_license_text(signal)
    raw_license_url = info.get("license_url")
    license_url = (
        raw_license_url.strip()
        if isinstance(raw_license_url, str) and raw_license_url.strip()
        else None
    )
    if not license_url and signal.get("url"):
        license_url = signal["url"]

    duration = probe.get("duration") or info.get("duration")
    _warn_if_not_editor_ready(file_path, probe)
    page_url = info.get("webpage_url") or info.get("original_url") or source_url or url
    origin = origin_page if _is_http_url(str(origin_page or "")) else None
    raw_channel = info.get("channel") or info.get("uploader")
    resolved_publisher = (
        _normalize_publisher(raw_channel, origin or page_url)
        or _normalize_publisher(publisher, origin or page_url)
        or _readable_publisher(origin or page_url, url)
    )
    resolved_creator = (
        _one_line(info.get("uploader") or info.get("channel"))
        or _normalize_publisher(creator, origin or page_url)
        or resolved_publisher
    )
    resolved_title = _one_line(info.get("title")) or _readable_media_title(title, page_url, fallback=file_path.stem)
    entry = {
        "file": file_path.name,
        "source_url": page_url,
        "direct_url": None,
        "title": resolved_title,
        "publisher": resolved_publisher,
        "creator": resolved_creator,
        "license": license_signal,
        "license_url": license_url,
        "rights_note": RIGHTS_NOTE,
        "section": section,
        "method": "yt-dlp",
        "downloaded_at": utc_now(),
        "bytes": file_path.stat().st_size,
        "duration": duration,
        "source_duration": info.get("duration"),
        "id": info.get("id"),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "webpage_url": page_url,
        "angle": angle,
        "shot": shot,
    }
    if origin:
        entry["origin_page"] = origin
    if page_title:
        entry["page_title"] = _one_line(page_title, 200)
    entry.update(_media_manifest_fields(probe))
    entry.update(transcode_fields)
    entry.update(licensing.entry_fields(signal, description_signals))
    if description_signals:
        _append_secondary_license_note(entry)
    return {"entry": entry, "path": str(file_path)}


MANIFEST_DISCLAIMER = (
    "Licence fields (license, license_url, license_spdx, license_scope, license_confidence, "
    "license_source, license_reason, license_signals) record signals found by Source Anything at "
    "download time; scope and confidence describe the evidence, not permission. They are not "
    "legal clearance. The user is responsible for verifying rights, obtaining any needed "
    "permissions, and complying with applicable terms and law."
)


def _atomic_write_text(path: Path, text: str) -> None:
    """Write a text file atomically next to its destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _merge_manifest_assets(assets: list[dict], entries: list[dict]) -> list[dict]:
    """Append entries, updating any existing entry for the same file instead of duplicating it.

    Re-writing an entry for a file that is already recorded merges fields (new non-null
    values win) so incremental writes, retries and re-downloads keep one entry per file
    while preserving hand-added fields such as shot/beat/attribution.
    """
    merged: list[dict] = list(assets)
    by_file: dict[str, int] = {}
    for index, asset in enumerate(merged):
        if isinstance(asset, dict):
            name = asset.get("file")
            if isinstance(name, str) and name:
                by_file.setdefault(name, index)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("file")
        if isinstance(name, str) and name and name in by_file:
            index = by_file[name]
            existing = merged[index] if isinstance(merged[index], dict) else {}
            updated = dict(existing)
            for key, value in entry.items():
                if value is None and updated.get(key) not in (None, ""):
                    continue
                updated[key] = value
            merged[index] = updated
        else:
            if isinstance(name, str) and name:
                by_file[name] = len(merged)
            merged.append(entry)
    return merged


def _visual_credit_lines(entry: dict) -> list[str]:
    info = entry.get("visual") if isinstance(entry.get("visual"), dict) else None
    if not info:
        return []
    lines: list[str] = []
    evidence_type = str(info.get("evidence_type") or "visual")
    sheet = info.get("contact_sheet")
    if sheet:
        sheet_line = f"- **Contact sheet:** `{_one_line(sheet, 220)}` ({evidence_type}"
        if info.get("frame_count"):
            sheet_line += f", {info.get('frame_count')} frame(s)"
        if info.get("sheet_sha256"):
            sheet_line += f", sheet sha256 {str(info['sheet_sha256'])[:12]}…"
        sheet_line += ")"
        lines.append(sheet_line)
    elif info.get("error"):
        lines.append(f"- **Visual evidence unavailable:** {_one_line(info.get('error'), 240)}")
    review = info.get("review") if isinstance(info.get("review"), dict) else None
    if review:
        review_line = (
            f"- **Visual review:** {review.get('verdict') or 'unknown'} "
            f"({_one_line(review.get('reviewed_at'), 40)} by {_one_line(review.get('reviewer') or 'reviewer', 40)}; "
            f"{review.get('frames_reviewed', 0)} frame(s), sheet sha256 {str(review.get('sheet_sha256') or '')[:12]}…)"
        )
        if review.get("matches"):
            review_line += f" — matches: {_one_line(review.get('matches'), 240)}"
        if review.get("issues"):
            review_line += f" — issues: {_one_line(review.get('issues'), 240)}"
        if review.get("notes"):
            review_line += f" — notes: {_one_line(review.get('notes'), 240)}"
        lines.append(review_line)
    elif sheet:
        lines.append(
            "- **Visual review:** pending — open the contact sheet, check identity/frames/watermarks/crop, "
            "then record a verdict with `sa.py review`."
        )
    warnings = [str(item) for item in (info.get("warnings") or []) if str(item).strip()]
    if warnings:
        lines.append("- **Visual warnings:** " + "; ".join(_one_line(item, 160) for item in warnings[:4]))
    return lines


def write_manifest(
    out_dir: Any,
    entries: list[dict],
    *,
    project: Optional[str] = None,
    replace_project: bool = False,
) -> tuple[Path, Path]:
    """Append entries to <out>/sources.json and regenerate CREDITS.md.

    Existing top-level fields are preserved. Entries for a file that is already in
    the manifest update that entry rather than duplicating it, so the manifest can be
    (and is) written after every successful download. A valid manifest that does not
    match the expected shape (a dict with an ``assets`` list, or a list) is
    copied to ``sources.json.bak`` before a fresh manifest is written. Writes
    are atomic.

    ``project`` sets the top-level project name when the manifest has none (or when
    ``replace_project=True``, e.g. an explicit --project-name); otherwise the output
    folder name is used as a backward-compatible fallback.
    """
    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = target_dir / "sources.json"
    manifest: dict = {}
    assets: list[dict] = []
    if manifest_path.exists():
        old: Any = None
        parsed = False
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
            parsed = True
        except (OSError, ValueError):
            parsed = False

        conforming = False
        if parsed and isinstance(old, dict) and isinstance(old.get("assets"), list):
            manifest = old
            assets = list(old["assets"])
            conforming = True
        elif parsed and isinstance(old, list):
            assets = list(old)
            conforming = True
        if not conforming:
            try:
                shutil.copy2(manifest_path, manifest_path.with_name("sources.json.bak"))
            except OSError:
                pass

    assets = _merge_manifest_assets(assets, entries)
    clean_project = _one_line(project, 120)
    if clean_project and (replace_project or not _one_line(manifest.get("project"))):
        manifest["project"] = clean_project
    manifest.setdefault("project", target_dir.name)
    manifest["updated"] = utc_now()
    manifest["disclaimer"] = MANIFEST_DISCLAIMER
    manifest["assets"] = assets
    _atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    lines = [
        "# Credits and rights",
        "",
        "_Generated by Source Anything from `sources.json`. Licence signals record what was found "
        "at download time — normalized identifiers, scope and confidence describe the evidence, "
        "not permission — and are not legal clearance. Verify each asset and obtain any needed "
        "permissions before publishing; the user is responsible for how the footage is used._",
        "",
    ]
    if not assets:
        lines.append("_No downloaded assets recorded._")
    for number, asset in enumerate(assets, 1):
        research = asset.get("research") if isinstance(asset.get("research"), dict) else {}
        origin_page = asset.get("origin_page") or research.get("found_on")
        raw_title = _one_line(asset.get("title"))
        if raw_title and not _looks_like_filename_or_url(raw_title):
            title = raw_title
        else:
            title = _readable_media_title(
                raw_title or asset.get("page_title"),
                asset.get("origin_page") or asset.get("source_url") or asset.get("direct_url"),
                fallback=raw_title or "Unknown",
            )
        raw_publisher = _one_line(asset.get("publisher"))
        publisher = (
            _normalize_publisher(raw_publisher, origin_page)
            if raw_publisher
            else (_readable_publisher(origin_page, asset.get("source_url")) if origin_page else "")
        ) or "Unknown"
        creator = _one_line(asset.get("creator"))
        if creator and " " not in creator and "." in creator and re.fullmatch(r"[A-Za-z0-9.-]+", creator):
            creator = _normalize_publisher(creator, origin_page)
        people = publisher if not creator or creator == publisher else f"{publisher} / {creator}"
        structured = any(
            asset.get(key) not in (None, "")
            for key in (
                "license_spdx",
                "license_label",
                "license_display",
                "license_scope",
                "license_confidence",
                "license_source",
            )
        )
        lines.append(f"## {number}. `{asset.get('file', '(no file)')}`")
        lines.append("")
        lines.append(f"- **Title:** {title}")
        lines.append(f"- **Publisher / creator:** {people}")
        if structured:
            primary = licensing.signal_from_entry(asset)
            lines.append(f"- **Licence signal:** {licensing.describe_signal(primary)}")
            evidence = _one_line(primary.get("reason"))
            if evidence:
                lines.append(
                    f"- **Licence evidence:** {evidence} (source: {primary.get('source') or 'none'})"
                )
            licence_url = asset.get("license_url") or primary.get("url")
            if licence_url:
                lines.append(f"- **Licence URL:** {licence_url}")
            legacy_text = _one_line(asset.get("license"))
            if legacy_text and legacy_text != NO_LICENSE and legacy_text not in {
                str(primary.get("display") or ""),
                str(primary.get("label") or ""),
                str(primary.get("spdx") or ""),
            }:
                lines.append(f"- **Recorded licence text:** {legacy_text}")
            for extra in licensing.secondary_signals_for_entry(asset):
                extra_line = (
                    f"{licensing.describe_signal(extra)}; source: {extra.get('source') or 'unknown'}"
                )
                if extra.get("rights_basis") and extra.get("rights_basis") != "unknown":
                    extra_line += f"; applies to: {licensing.rights_basis_label(extra.get('rights_basis'))}"
                if extra.get("url"):
                    extra_line += f"; {extra['url']}"
                if extra.get("reason"):
                    extra_line += f"; {_one_line(extra['reason'], 240)}"
                lines.append(f"- **Also recorded (secondary signal):** {extra_line}")
        else:
            licence = _one_line(asset.get("license")) or "Not recorded"
            if asset.get("license_url"):
                licence = f"{licence} — {asset['license_url']}"
            lines.append(f"- **Licence signal:** {licence}")
        lines.append(f"- **Source:** {asset.get('source_url') or 'Unknown'}")
        if origin_page and origin_page != asset.get("source_url"):
            lines.append(f"- **Found on page:** {origin_page}")
        if asset.get("direct_url") and asset.get("direct_url") != asset.get("source_url"):
            lines.append(f"- **File URL:** {asset['direct_url']}")
        if asset.get("embedded_url"):
            lines.append(f"- **Embedded player URL:** {asset['embedded_url']}")
        if asset.get("embedded_on") and asset.get("embedded_on") != asset.get("source_url"):
            lines.append(f"- **Embedded on page:** {asset['embedded_on']}")
        if asset.get("page_title") and _one_line(asset.get("page_title")) != title:
            lines.append(f"- **Page title:** {_one_line(asset['page_title'])}")
        if asset.get("source_page_error"):
            lines.append(f"- **Source-page metadata error:** {_one_line(asset['source_page_error'])}")
        if research:
            research_bits: list[str] = []
            if research.get("subject"):
                research_bits.append(f"subject: {_one_line(research['subject'], 80)}")
            if research.get("entity") and research.get("entity") != research.get("subject"):
                research_bits.append(f"entity: {_one_line(research['entity'], 80)}")
            kind = research.get("kind")
            category = research.get("category")
            if kind or category:
                research_bits.append(" / ".join(str(part) for part in (kind, category) if part))
            if research.get("official") is True:
                research_bits.append("official-site candidate")
            if research.get("confidence") is not None:
                research_bits.append(f"confidence {research.get('confidence')}")
            if research.get("reason"):
                research_bits.append(_one_line(research["reason"], 160))
            if research_bits:
                lines.append(f"- **Research provenance:** {'; '.join(research_bits)}")
            research_origin = research.get("found_on")
            if research_origin and not origin_page and research_origin != asset.get("source_url"):
                lines.append(f"- **Found on page:** {research_origin}")
        if asset.get("angle"):
            lines.append(f"- **Shot type:** {asset['angle']}")
        if asset.get("shot"):
            lines.append(f"- **Shot label:** {_one_line(asset['shot'], 120)}")
        if asset.get("section"):
            lines.append(f"- **Section:** {asset['section']}")
        lines.extend(_visual_credit_lines(asset))
        detail = f"- **Downloaded:** {asset.get('downloaded_at', 'Unknown')} via {asset.get('method', 'Unknown')}"
        if asset.get("bytes"):
            detail += f" ({asset['bytes']} bytes)"
        lines.append(detail)
        lines.append("")
    credits_path = target_dir / "CREDITS.md"
    _atomic_write_text(credits_path, "\n".join(lines).rstrip() + "\n")
    return manifest_path, credits_path


# --------------------------------------------------------------------------
# Embedded page and generic download flow
# --------------------------------------------------------------------------

def download_embedded_page(
    page_url: str,
    out_dir: Any,
    *,
    limit: int = 1,
    section: Optional[str] = None,
    max_height: int = DEFAULT_MAX_HEIGHT,
    max_mb: int = DEFAULT_MAX_MB,
    max_duration: int = 0,
    allow_install: bool = True,
    timeout: int = 900,
    transcode: Optional[str] = None,
    render: bool = False,
    render_backend: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    origin_page: Optional[str] = None,
    page_title: Optional[str] = None,
    angle: Optional[str] = None,
    shot: Optional[str] = None,
) -> list[dict]:
    """Fetch (or optionally render) a page, extract embedded media, and download up to `limit`."""
    render_hint = (
        "re-run with --render (optional Playwright: pip install playwright && playwright install chromium, "
        "or Obscura via OBSCURA_BIN; see references/optional-browser.md)"
    )
    if render:
        rendered = browser_fetch.render_page(page_url, backend=render_backend)
        final_page = rendered.get("final_url") or page_url
        extracted = rendered
    else:
        final_page, html_text = embed.fetch_html(page_url)
        extracted = embed.extract_embedded(html_text, final_page)
    candidates = extracted.get("candidates") or []
    if not candidates:
        if render:
            raise RuntimeError(
                "rendered page exposed no direct media, stream or player iframe "
                "(the player may be DRM-protected or MSE-only; Source Anything does not bypass DRM)"
            )
        if extracted.get("needs_render"):
            raise RuntimeError(
                "no static media found: the player needs a JavaScript render (blob:/MediaSource); " + render_hint
            )
        raise RuntimeError(
            "no direct media, stream or player iframe found in the page HTML "
            f"(the player may need JavaScript; {render_hint}, or try a direct URL or another source)"
        )
    playable: list[dict] = []
    skipped_login: list[str] = []
    for candidate in candidates:
        if candidate.get("kind") == "render":
            continue
        candidate_url = str(candidate.get("url") or "")
        if _is_login_or_challenge_url(candidate_url):
            skipped_login.append(candidate_url)
            continue
        playable.append(candidate)
    if skipped_login:
        eprint(
            "[sa] skipped login/challenge candidate URL(s) (not followed): "
            + ", ".join(_one_line(url, 120) for url in skipped_login[:3])
            + (f" (+{len(skipped_login) - 3} more)" if len(skipped_login) > 3 else "")
        )
    if not playable:
        if skipped_login:
            raise RuntimeError(
                "only login/challenge media URL(s) were found and skipped "
                "(Source Anything does not follow logins or challenges): "
                + ", ".join(_one_line(url, 120) for url in skipped_login[:3])
            )
        reasons = "; ".join(extracted.get("render_reasons") or []) or "blob:/MediaSource player"
        if render:
            raise RuntimeError(
                f"rendered page still exposed no direct media or stream ({reasons}); "
                "the player may be DRM-protected or MSE-only — Source Anything does not bypass DRM"
            )
        raise RuntimeError(f"the page player needs a JavaScript render ({reasons}); " + render_hint)
    origin = origin_page if _is_http_url(str(origin_page or "")) else None
    extracted_title = _one_line(extracted.get("title"))
    provided_title = _one_line(title or page_title)
    path_title = _humanize_slug(Path(urllib.parse.unquote(urllib.parse.urlsplit(final_page).path or "")).name)
    resolved_page_title = (
        extracted_title
        or provided_title
        or path_title
        or f"Media on {_readable_publisher(origin or final_page)}"
    )
    page_signal = extracted.get("license") if isinstance(extracted.get("license"), dict) else None
    page_signals = licensing.merge_signals(extracted.get("license_signals"), page_signal)
    license_url = extracted.get("license_url")
    legacy_license_str = DETECTED_LICENSE if (license_url and not page_signal) else None
    target_dir = Path(out_dir).expanduser().resolve()
    page_publisher = _normalize_publisher(publisher, origin or final_page) or _readable_publisher(
        origin or final_page
    )
    page_creator = _normalize_publisher(creator, origin or final_page) or page_publisher
    origin_value = origin or final_page
    limit = max(1, int(limit or 1))
    records: list[dict] = []
    failures: list[str] = []
    ytdlp: Optional[str] = None
    ytdlp_resolved = False

    for candidate in playable:
        if len(records) >= limit:
            break
        kind = candidate.get("kind")
        candidate_url = candidate.get("url")
        source_label = candidate.get("source") or "embedded"
        if not candidate_url:
            continue
        try:
            if kind == "direct" and not section:
                extra = {
                    "embedded_source": source_label,
                    "embedded_on": final_page,
                    "page_title": resolved_page_title,
                }
                if render:
                    extra["rendered"] = True
                record = download_direct(
                    candidate_url,
                    target_dir,
                    referer=final_page,
                    source_page=final_page,
                    origin_page=origin_value,
                    page_title=resolved_page_title,
                    title=resolved_page_title,
                    publisher=page_publisher,
                    creator=page_creator,
                    angle=angle,
                    shot=shot,
                    license_str=legacy_license_str,
                    license_url=license_url,
                    license_signal=page_signal,
                    license_signals=page_signals,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    method="embedded-direct",
                    transcode=transcode,
                    extra=extra,
                    require_extension=False,
                )
            else:
                if not ytdlp_resolved:
                    ytdlp = find_ytdlp(allow_install=allow_install)
                    ytdlp_resolved = True
                if not ytdlp:
                    raise RuntimeError("yt-dlp is needed for this iframe/stream/section and is not available")
                record = download_via_ytdlp(
                    candidate_url,
                    target_dir,
                    section=section,
                    max_height=max_height,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    ytdlp=ytdlp,
                    allow_install=False,
                    referer=final_page,
                    source_url=final_page,
                    timeout=timeout,
                    transcode=transcode,
                    title=resolved_page_title,
                    publisher=page_publisher,
                    creator=page_creator,
                    origin_page=origin_value,
                    page_title=resolved_page_title,
                    angle=angle,
                    shot=shot,
                )
                entry = record["entry"]
                entry["method"] = "embedded-ytdlp"
                entry["embedded_source"] = source_label
                entry["embedded_on"] = final_page
                entry["embedded_url"] = candidate_url
                entry["page_title"] = resolved_page_title
                if page_signals:
                    is_external_player = kind == "iframe" or embed.is_known_player(candidate_url)
                    candidate_page_signals = page_signals
                    if is_external_player:
                        candidate_page_signals = [
                            licensing.mark_embedded_player_caution(sig) for sig in page_signals
                        ]
                    has_primary = _entry_has_primary_signal(entry)
                    if not has_primary and not is_external_player and page_signal is not None:
                        # Page-hosted stream/section: page signal is the best available evidence,
                        # but it stays page-level and is never upgraded to media-level.
                        primary = candidate_page_signals[0]
                        entry.update(licensing.entry_fields(primary, candidate_page_signals))
                        if not entry.get("license_url"):
                            entry["license_url"] = primary.get("url") or license_url
                        entry["license"] = _legacy_signal_text(primary)
                        _append_secondary_license_note(entry)
                    elif not has_primary:
                        # External player (e.g. YouTube iframe): the page's licence signal is
                        # recorded separately and never replaces the player's own metadata.
                        primary = licensing.no_license_signal(
                            source="none",
                            scope="unknown",
                            confidence="low",
                            reason=(
                                "No licence metadata for the embedded player video itself; page-level "
                                "licence signal(s) were found on the page but are recorded separately "
                                "and not treated as a licence for the embedded video. Verify at source."
                            ),
                        )
                        merged = licensing.merge_signals(
                            entry.get("license_signals"), candidate_page_signals
                        )
                        entry.update(licensing.entry_fields(primary, merged))
                        _append_secondary_license_note(entry)
                    else:
                        # Keep the platform/yt-dlp primary signal; never overwrite it with a
                        # page-level link. Secondary page signals stay in license_signals.
                        merged = licensing.merge_signals(
                            entry.get("license_signals"), candidate_page_signals
                        )
                        entry["license_signals"] = merged
                        _append_secondary_license_note(entry)
                if render:
                    entry["rendered"] = True
            records.append(record)
        except Exception as exc:  # noqa: BLE001
            failures.append(
                f"{source_label} ({kind}) {_one_line(candidate_url, 100)}: {_summarize_exception(exc, 280)}"
            )

    if not records:
        if skipped_login:
            failures.append(
                "skipped login/challenge URL(s): "
                + ", ".join(_one_line(url, 100) for url in skipped_login[:3])
            )
        raise RuntimeError("embedded candidates failed: " + " | ".join(failures[:4]))
    return records


def _is_probable_media_type(content_type: str) -> bool:
    ctype = (content_type or "").lower().split(";")[0].strip()
    return ctype in _KNOWN_MEDIA_TYPES or ctype.startswith(("video/", "audio/", "image/"))


def _is_no_license(value: Any) -> bool:
    text = str(value or "")
    return not text.strip() or text == NO_LICENSE or "not detected" in text.lower()


def _entry_has_primary_signal(entry: dict) -> bool:
    source = entry.get("license_source")
    if source and source != "none":
        return True
    if entry.get("license_spdx") or entry.get("license_label"):
        return True
    return not _is_no_license(entry.get("license"))


def _enrich_page_license(entry: dict, page_url: str) -> None:
    """Recover source-page rights signals when yt-dlp handled an HTML page directly.

    Page-level rights evidence (Wikimedia Commons templates, Library of Congress
    rights statements, licence links/statements) is parsed even when the entry
    already carries uploader/platform metadata. It is recorded as secondary and
    never overwrites the player/platform primary signal.
    """
    try:
        final_page, html_text = embed.fetch_html(page_url, timeout=10, max_bytes=3_000_000)
        extracted = embed.extract_embedded(html_text, final_page)
    except Exception:  # noqa: BLE001 - enrichment is best-effort
        return
    license_url = extracted.get("license_url")
    page_signal = extracted.get("license") if isinstance(extracted.get("license"), dict) else None
    page_signals = licensing.merge_signals(extracted.get("license_signals"), page_signal)
    if page_signal is None:
        # Backward-compatible path for extractors that only return license_url.
        if not license_url:
            return
        if not entry.get("license_url"):
            entry["license_url"] = license_url
        if _is_no_license(entry.get("license")):
            entry["license"] = DETECTED_LICENSE
        if "license_scope" not in entry:
            derived = licensing.signal_from_evidence(
                url=license_url,
                scope="page-level",
                confidence="medium",
                source="page-link",
                reason=(
                    "Licence URL detected on the page by a legacy extractor; page-level signal only."
                ),
                rights_basis="page",
            )
            entry.update(licensing.entry_fields(derived))
        entry["license_checked_on"] = final_page
        entry.setdefault("embedded_on", final_page)
        _append_secondary_license_note(entry)
        return
    if not license_url and not page_signals:
        return
    entry["license_checked_on"] = final_page
    entry.setdefault("embedded_on", final_page)
    if not _entry_has_primary_signal(entry):
        entry.update(licensing.entry_fields(page_signal, page_signals))
        entry["license_url"] = license_url or page_signal.get("url")
        entry["license"] = _legacy_signal_text(page_signal)
        _append_secondary_license_note(entry)
        return
    if "license_scope" not in entry:
        # Legacy yt-dlp entry without structured fields: normalize its own text first so the
        # page signal can only ever be recorded as a secondary signal.
        legacy_signal = licensing.from_ytdlp({"license": entry.get("license")})
        if legacy_signal.get("source") == "none":
            legacy_signal = licensing.from_loose(entry.get("license"), entry.get("license_url")) or legacy_signal
        entry.update(licensing.entry_fields(legacy_signal, page_signals))
        _append_secondary_license_note(entry)
        return
    merged = licensing.merge_signals(entry.get("license_signals"), page_signals)
    entry["license_signals"] = merged
    _append_secondary_license_note(entry)


def _section_filename_base(url: str, title: Optional[str], page_title: Optional[str], section: str) -> str:
    base = _direct_name_base(url, title or page_title or None).rstrip(".")
    tag = section.replace(":", ".")
    return f"{base} [{tag}]"


def _download_partial_native(
    url: str,
    out_dir: Any,
    section: str,
    *,
    max_mb: int = 0,
    max_duration: int = 0,
    max_height: int = DEFAULT_MAX_HEIGHT,
    transcode: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    origin_page: Optional[str] = None,
    page_title: Optional[str] = None,
    angle: Optional[str] = None,
    shot: Optional[str] = None,
) -> dict:
    """Download only the requested section with the native partial engines.

    Raises ``partial.PartialFallback`` when the URL/container is not supported
    so the caller can use the legacy yt-dlp + ffmpeg path.
    """
    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    cap = int(max_mb) * 1024 * 1024 if max_mb and int(max_mb) > 0 else 0
    ffmpeg = find_ffmpeg()
    if transcode == "h264" and (not ffmpeg or not shutil.which("ffprobe")):
        raise RuntimeError("--transcode h264 needs both ffmpeg and ffprobe on PATH")
    filename_base = _section_filename_base(url, title, page_title, section)
    try:
        result = partial.partial_download(
            url,
            target_dir,
            section,
            filename_base=filename_base,
            title=title,
            max_bytes=cap,
            ffmpeg=ffmpeg,
            user_agent=_effective_media_ua(),
            timeout=30,
            retries=2,
            max_height=max_height,
        )
    except partial.PartialLimitError as exc:
        raise DownloadLimitError(
            f"partial download stopped by --max-mb {max_mb}: {exc}. {_size_limit_guidance()}"
        ) from exc
    file_path = Path(result["path"])
    try:
        probe = _probe_media(file_path)
        limit = max(0, int(max_duration or 0))
        if limit:
            actual_duration = probe.get("duration")
            if actual_duration is None:
                estimated = result.get("duration_estimate")
                if isinstance(estimated, (int, float)):
                    actual_duration = float(estimated)
            if isinstance(actual_duration, (int, float)) and actual_duration > limit:
                _unlink_quiet(file_path)
                raise DurationLimitError(
                    f"downloaded media is {float(actual_duration):.1f}s, longer than --max-duration {limit}s; "
                    f"removed it. {_duration_limit_guidance(limit, actual_duration)}"
                )
        if cap and file_path.stat().st_size > cap:
            _unlink_quiet(file_path)
            raise DownloadLimitError(
                f"downloaded file is larger than --max-mb {max_mb}; removed it. {_size_limit_guidance()}"
            )
        transcode_fields: dict[str, Any] = {}
        if transcode == "h264" and probe.get("video_codec") and not probe.get("editor_ready"):
            if not ffmpeg or not shutil.which("ffprobe"):
                raise RuntimeError("--transcode h264 needs both ffmpeg and ffprobe on PATH")
            source_codecs = {
                key: probe.get(key) for key in ("video_codec", "audio_codec", "container") if probe.get(key)
            }
            try:
                old_path = file_path
                file_path = _transcode_to_h264(file_path, ffmpeg)
            except Exception as exc:  # noqa: BLE001
                eprint(f"[sa] warning: transcode to H.264 failed ({exc}); keeping {file_path.name}")
                transcode_fields = {"transcode": "h264", "transcode_failed": str(exc)[:240]}
            else:
                new_probe = _probe_media(file_path)
                if new_probe.get("video_codec"):
                    probe = new_probe
                transcode_fields = {"transcode": "h264", "transcode_source": source_codecs}
                eprint(f"[sa] transcoded {old_path.name} -> {file_path.name} (H.264/AAC MP4)")
        _warn_if_not_editor_ready(file_path, probe)
        duration = probe.get("duration")
        if duration is None:
            duration = result.get("duration_estimate")
        origin = origin_page if _is_http_url(str(origin_page or "")) else None
        page = origin or url
        resolved_publisher = _normalize_publisher(publisher, page) or _readable_publisher(page, url)
        resolved_creator = _normalize_publisher(creator, page) or resolved_publisher
        resolved_title = _readable_media_title(title, page, fallback=file_path.stem)
        entry = {
            "file": file_path.name,
            "source_url": url,
            "direct_url": url,
            "title": resolved_title,
            "publisher": resolved_publisher,
            "creator": resolved_creator,
            "license": NO_LICENSE,
            "license_url": None,
            "rights_note": RIGHTS_NOTE,
            "section": section,
            "method": result.get("method") or "partial",
            "downloaded_at": utc_now(),
            "bytes": file_path.stat().st_size,
            "duration": duration,
            "source_duration": result.get("source_duration"),
            "angle": angle,
            "shot": shot,
            "section_engine": result.get("section_engine"),
            "section_aligned_start": result.get("section_aligned_start"),
            "section_aligned_end": result.get("section_aligned_end"),
            "section_exact": result.get("section_exact"),
            "section_keyframe_aligned": result.get("section_keyframe_aligned"),
            "section_pre_roll": result.get("section_pre_roll"),
            "section_bytes_transferred": result.get("bytes_transferred"),
            "section_requests": result.get("requests"),
        }
        if result.get("section_warning"):
            entry["section_warning"] = result["section_warning"]
        for key in (
            "hls_variant",
            "hls_segments_selected",
            "hls_segments_total",
            "dash_representations",
            "dash_segments_selected",
            "dash_segments_total",
        ):
            if result.get(key) is not None:
                entry[key] = result[key]
        if origin:
            entry["origin_page"] = origin
        if page_title:
            entry["page_title"] = _one_line(page_title, 200)
        if result.get("source_duration_start") is not None:
            entry["section_source_start"] = result.get("source_duration_start")
        entry.update(_media_manifest_fields(probe))
        if not entry.get("container") and result.get("container"):
            entry["container"] = result["container"]
        entry.update(transcode_fields)
        entry.update(licensing.entry_fields(None))
        return {"entry": entry, "path": str(file_path)}
    except Exception:
        # Never leave an unmanifested partial output behind when this wrapper fails.
        _unlink_quiet(file_path)
        raise


def download_any(
    url: str,
    out_dir: Any,
    *,
    embedded: bool = False,
    section: Optional[str] = None,
    max_height: int = DEFAULT_MAX_HEIGHT,
    max_mb: int = DEFAULT_MAX_MB,
    max_duration: int = 0,
    limit: int = 1,
    allow_install: bool = True,
    timeout: int = 900,
    transcode: Optional[str] = None,
    render: bool = False,
    render_backend: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    origin_page: Optional[str] = None,
    page_title: Optional[str] = None,
    source_page: Optional[str] = None,
    angle: Optional[str] = None,
    shot: Optional[str] = None,
) -> list[dict]:
    """Download from a direct URL, a yt-dlp-supported site, or embedded page media."""
    url = _encode_url(url)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("URL must start with http:// or https://")
    if _is_login_or_challenge_url(url):
        raise RuntimeError(
            "URL looks like a login, sign-in, account or challenge page; skipped "
            "(Source Anything does not follow logins or bypass challenges)"
        )
    section = normalize_section(section)
    source_context: Optional[dict] = None
    if source_page:
        source_page = _encode_url(str(source_page).strip())
        if not _is_http_url(source_page):
            raise ValueError("--source-page must start with http:// or https://")
        source_context = _fetch_source_page_context(
            source_page, timeout=SOURCE_PAGE_TIMEOUT, retries=1
        )
        if not origin_page:
            origin_page = source_context.get("page_url") or source_page
        if not page_title and source_context.get("page_title"):
            page_title = source_context.get("page_title")
        if not publisher and source_context.get("publisher"):
            publisher = source_context.get("publisher")
        if not creator and source_context.get("creator"):
            creator = source_context.get("creator")
    attribution: dict[str, Any] = {
        "title": title,
        "publisher": publisher,
        "creator": creator,
        "origin_page": origin_page,
        "page_title": page_title,
        "angle": angle,
        "shot": shot,
    }

    def finish(records: list[dict]) -> list[dict]:
        if source_context is not None:
            for record in records or []:
                entry = record.get("entry") if isinstance(record, dict) else None
                if isinstance(entry, dict):
                    _apply_source_page_context(entry, source_context)
        return records

    if render and not _looks_media(url):
        # Explicit --render: go straight to the optional browser renderer for
        # page URLs (direct media and stream URLs do not need a browser).
        return finish(download_embedded_page(
            url,
            out_dir,
            limit=limit,
            section=section,
            max_height=max_height,
            max_mb=max_mb,
            max_duration=max_duration,
            allow_install=allow_install,
            timeout=timeout,
            transcode=transcode,
            render=True,
            render_backend=render_backend,
            **attribution,
        ))

    if embedded and not _looks_media(url):
        # In pure embedded mode only HTML pages are expected here; direct media
        # URLs (including .jpg/.png) fall through to the direct-download path.
        try:
            return finish(download_embedded_page(
                url,
                out_dir,
                limit=limit,
                section=section,
                max_height=max_height,
                max_mb=max_mb,
                max_duration=max_duration,
                allow_install=allow_install,
                timeout=timeout,
                transcode=transcode,
                **attribution,
            ))
        except embed.NotHtmlError as exc:
            if _is_probable_media_type(exc.content_type):
                try:
                    record = download_direct(
                        url,
                        out_dir,
                        source_page=url,
                        max_mb=max_mb,
                        max_duration=max_duration,
                        method="direct",
                        require_extension=False,
                        transcode=transcode,
                        **attribution,
                    )
                    return finish([record])
                except Exception as direct_exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"URL returned {exc.content_type}, but direct download failed: "
                        f"{_summarize_exception(direct_exc)}"
                    ) from direct_exc
            raise RuntimeError(
                f"URL is not an HTML page ({exc.content_type or 'unknown content type'}); "
                "use auto mode for direct media"
            ) from exc

    if section and (_looks_direct(url) or _looks_stream(url)):
        try:
            partial_record = _download_partial_native(
                url,
                out_dir,
                section,
                max_mb=max_mb,
                max_duration=max_duration,
                max_height=max_height,
                transcode=transcode,
                title=title,
                publisher=publisher,
                creator=creator,
                origin_page=origin_page,
                page_title=page_title,
                angle=angle,
                shot=shot,
            )
            if not source_context:
                partial_commons = _commons_context_for_url(
                    url, timeout=SOURCE_PAGE_TIMEOUT, retries=1
                )
                if partial_commons:
                    _apply_source_page_context(partial_record["entry"], partial_commons)
            return finish([partial_record])
        except partial.PartialFallback as exc:
            eprint(
                f"[sa] native partial engine not applicable ({exc}); "
                "falling back to yt-dlp + ffmpeg (may transfer more data) ..."
            )
        except partial.PartialDRMError as exc:
            raise RuntimeError(f"partial download stopped: {exc}") from exc
        except partial.PartialLimitError as exc:
            raise DownloadLimitError(f"partial download stopped: {exc}. {_size_limit_guidance()}") from exc
        except partial.PartialRangeError as exc:
            raise RuntimeError(f"section: {exc}") from exc
        except partial.PartialError as exc:
            raise RuntimeError(f"partial download failed: {exc}") from exc

    if _looks_direct(url) and not section:
        try:
            return finish([
                download_direct(
                    url,
                    out_dir,
                    source_page=url,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    method="direct",
                    transcode=transcode,
                    **attribution,
                )
            ])
        except DirectDownloadError as direct_exc:
            if not direct_exc.fallback:
                raise RuntimeError(_direct_error_message(direct_exc)) from direct_exc
            binary = find_ytdlp(allow_install=allow_install)
            if binary:
                try:
                    return finish([
                        download_via_ytdlp(
                            url,
                            out_dir,
                            max_height=max_height,
                            max_mb=max_mb,
                            max_duration=max_duration,
                            ytdlp=binary,
                            allow_install=False,
                            source_url=url,
                            timeout=timeout,
                            transcode=transcode,
                            **attribution,
                        )
                    ])
                except (DownloadLimitError, DurationLimitError) as ytdlp_exc:
                    raise RuntimeError(f"download stopped: {ytdlp_exc}") from ytdlp_exc
                except Exception as ytdlp_exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"direct download failed ({_summarize_exception(direct_exc)}); "
                        f"yt-dlp fallback failed ({_summarize_exception(ytdlp_exc)})"
                    ) from ytdlp_exc
            raise RuntimeError(_direct_error_message(direct_exc)) from direct_exc

    ytdlp = find_ytdlp(allow_install=allow_install)
    ytdlp_error: Optional[str] = None
    if ytdlp:
        try:
            record = download_via_ytdlp(
                url,
                out_dir,
                section=section,
                max_height=max_height,
                max_mb=max_mb,
                max_duration=max_duration,
                ytdlp=ytdlp,
                allow_install=False,
                source_url=url,
                timeout=timeout,
                transcode=transcode,
                **attribution,
            )
            _enrich_page_license(record["entry"], url)
            if not source_context:
                commons_context = _commons_context_for_url(
                    url, timeout=SOURCE_PAGE_TIMEOUT, retries=1
                )
                if commons_context:
                    _apply_source_page_context(record["entry"], commons_context)
            return finish([record])
        except (DownloadLimitError, DurationLimitError):
            raise
        except Exception as exc:  # noqa: BLE001
            ytdlp_error = _summarize_exception(exc, 300)
            _verbose_log("yt-dlp error", str(exc))
            if _looks_stream(url) or section:
                if ytdlp_error.lower().startswith("yt-dlp failed:"):
                    raise RuntimeError(ytdlp_error) from exc
                raise RuntimeError(f"yt-dlp failed: {ytdlp_error}") from exc
            eprint(
                f"[sa] yt-dlp could not handle this URL ({_one_line(ytdlp_error, 160)}); "
                "trying embedded HTML extraction ..."
            )

    if _looks_stream(url) or section:
        raise RuntimeError(ytdlp_error or "yt-dlp/ffmpeg is needed for stream URLs and section downloads")

    try:
        return finish(download_embedded_page(
            url,
            out_dir,
            limit=limit,
            section=section,
            max_height=max_height,
            max_mb=max_mb,
            max_duration=max_duration,
            allow_install=allow_install,
            timeout=timeout,
            transcode=transcode,
            render=render,
            render_backend=render_backend,
            **attribution,
        ))
    except embed.NotHtmlError:
        # The URL was actually a direct media endpoint without a media extension.
        try:
            return finish([
                download_direct(
                    url,
                    out_dir,
                    source_page=url,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    method="direct",
                    require_extension=False,
                    transcode=transcode,
                    **attribution,
                )
            ])
        except Exception as direct_exc:  # noqa: BLE001
            raise RuntimeError(
                f"URL returned non-HTML content and direct download failed: {_summarize_exception(direct_exc)}"
            ) from direct_exc
    except Exception as embedded_exc:  # noqa: BLE001
        message = f"download failed: {_summarize_exception(embedded_exc, 280)}"
        if ytdlp_error:
            message += f"; yt-dlp: {_one_line(ytdlp_error, 200)}"
        raise RuntimeError(message) from embedded_exc


# --------------------------------------------------------------------------
# Open-source result downloads
# --------------------------------------------------------------------------

def _pick_nasa_file(assets_url: str, kind: str) -> str:
    payload = scout.get_json(assets_url, timeout=30)
    hrefs = [
        item.get("href")
        for item in ((payload.get("collection") or {}).get("items") or [])
        if isinstance(item, dict) and item.get("href")
    ]
    if kind == "video":
        matches = [href for href in hrefs if str(href).lower().split("?")[0].endswith((".mp4", ".mov", ".webm"))]
        matches.sort(key=lambda href: 0 if "~large" in href else 1 if "~orig" in href else 2 if "~medium" in href else 3)
    else:
        matches = [href for href in hrefs if str(href).lower().split("?")[0].endswith((".jpg", ".jpeg", ".png"))]
        matches.sort(key=lambda href: 0 if "~large" in href else 1 if "~medium" in href else 2 if "~orig" in href else 3)
    if not matches:
        raise RuntimeError(f"NASA asset manifest has no usable {kind} file")
    return str(matches[0])


def _archive_metadata(identifier: str, timeout: int = 30, retries: int = 1) -> dict:
    return scout.get_json(
        "https://archive.org/metadata/" + urllib.parse.quote(identifier, safe=""),
        timeout=timeout,
        retries=retries,
    )


def _archive_video_candidates(meta: dict) -> list[tuple[int, str, dict]]:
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
    candidates.sort(key=lambda triple: (triple[0], len(triple[1])))
    return candidates


def _pick_archive_video_details(meta: dict) -> tuple[str, dict, list[tuple[int, str, dict]]]:
    candidates = _archive_video_candidates(meta)
    if not candidates:
        raise RuntimeError("Internet Archive item has no downloadable video derivative")
    _score, name, item = candidates[0]
    return name, item, candidates


def _pick_archive_video(identifier: str) -> str:
    meta = _archive_metadata(identifier, timeout=30)
    name, _item, _candidates = _pick_archive_video_details(meta)
    return "https://archive.org/download/" + urllib.parse.quote(identifier, safe="") + "/" + urllib.parse.quote(name, safe="/")


def _archive_identifier_from_result(result: dict) -> Optional[str]:
    identifier = result.get("identifier")
    if identifier:
        return str(identifier).strip()
    page = str(result.get("page_url") or "")
    match = re.search(r"archive\.org/details/([^/?#]+)", page, re.IGNORECASE)
    if match:
        return urllib.parse.unquote(match.group(1)).strip()
    return None


def open_result_has_usable_media(result: dict) -> bool:
    """True when auto-download can resolve this candidate to a direct media URL."""
    if not isinstance(result, dict):
        return False
    if result.get("auto_downloadable") is False:
        return False
    media = str(result.get("media_url") or "").strip()
    if media and _is_http_url(_encode_url(media)):
        return True
    source = str(result.get("source") or "").strip().lower()
    if source == "nasa":
        if result.get("assets_url"):
            return True
        return bool(re.search(r"/details/([^/?#]+)", str(result.get("page_url") or "")))
    return False


def _checked_media_url(url: str) -> str:
    encoded = _encode_url(url)
    if not _is_http_url(encoded):
        raise RuntimeError("resolved media URL is not http(s)")
    return encoded


def resolve_open_media_url(result: dict) -> str:
    """Resolve a scout result to a direct http(s) media URL, or raise."""
    direct = result.get("media_url")
    if direct:
        return _checked_media_url(str(direct))
    source = result.get("source")
    if source == "nasa":
        assets_url = result.get("assets_url")
        if not assets_url:
            page_url = str(result.get("page_url") or "")
            match = re.search(r"/details/([^/?#]+)", page_url)
            if not match:
                raise RuntimeError("NASA result has no asset manifest URL")
            assets_url = "https://images-api.nasa.gov/asset/" + urllib.parse.quote(
                urllib.parse.unquote(match.group(1)), safe=""
            )
        return _checked_media_url(_pick_nasa_file(str(assets_url), str(result.get("kind") or "video")))
    if source == "archive":
        if result.get("kind") != "video":
            raise RuntimeError("Internet Archive image results are not auto-resolved; pass the direct file URL")
        identifier = _archive_identifier_from_result(result)
        if not identifier:
            raise RuntimeError("Internet Archive result has no item identifier")
        return _checked_media_url(_pick_archive_video(identifier))
    raise RuntimeError("result has no direct media URL; open the source page")


def download_open_result(
    result: dict,
    out_dir: Any,
    *,
    max_mb: int = 0,
    max_duration: int = 0,
    max_height: int = 1080,
    timeout: int = 900,
    allow_install: bool = True,
    transcode: Optional[str] = None,
    pick_reason: Optional[str] = None,
) -> dict:
    """Download one scout result (Wikimedia, Openverse, NASA, Archive, stock).

    Explicit downloads are never refused because a licence signal is unknown or
    unclear: the signal is recorded in the manifest for the user to evaluate.
    """
    direct = resolve_open_media_url(result)
    source = str(result.get("source") or "open")
    signal = licensing.from_open_source(source, result.get("license"), result.get("license_url"))
    extra: dict = {
        "open_source": source,
        "open_kind": result.get("kind"),
    }
    for key in ("license_tier", "width", "height", "duration", "identifier"):
        if result.get(key) is not None:
            extra[f"open_{key}"] = result.get(key)
    if result.get("rank_reason"):
        extra["open_rank_reason"] = result.get("rank_reason")
    if pick_reason:
        extra["open_pick_reason"] = pick_reason
    record = download_direct(
        direct,
        out_dir,
        referer=result.get("page_url"),
        source_page=result.get("page_url") or direct,
        title=result.get("title"),
        publisher=result.get("provider") or source,
        creator=result.get("author"),
        license_str=result.get("license"),
        license_url=result.get("license_url"),
        license_signal=signal,
        max_mb=max_mb,
        max_duration=max_duration,
        method="open-direct",
        require_extension=False,
        transcode=transcode,
        extra=extra,
    )
    return record


# --------------------------------------------------------------------------
# find orchestration
# --------------------------------------------------------------------------

def parse_find_sources(value: str) -> list[str]:
    requested = [raw.strip().lower() for raw in (value or "").split(",") if raw.strip()]
    if not requested or "all" in requested:
        return list(ALL_FIND_SOURCES)
    chosen: list[str] = []
    for raw in requested:
        if raw == "stock":
            targets = scout.configured_stock_sources() or list(STOCK_SOURCES)
            for name in targets:
                if name not in chosen:
                    chosen.append(name)
            continue
        name = SOURCE_ALIASES.get(raw, raw)
        if name not in ALL_FIND_SOURCE_CHOICES:
            raise argparse.ArgumentTypeError(
                f"unknown source '{raw}' (choose from: {', '.join(ALL_FIND_SOURCE_CHOICES)}, stock, all)"
            )
        if name not in chosen:
            chosen.append(name)
    return [source for source in ALL_FIND_SOURCE_CHOICES if source in chosen]


def _angle_query(subject: str, angle: Optional[str]) -> str:
    return f"{subject} {angle}".strip() if angle else subject


def _filter_open_results(results: list[dict], subject: str) -> list[dict]:
    """Drop open-source hits whose titles ignore the subject, then rank the rest.

    Archive and NASA keyword search match descriptions, which produces noisy
    candidates (a turboprop model for "Lewis Hamilton"). Requiring significant
    subject tokens in the title keeps the list focused; ordering then comes from
    ``scout.rank_open_results`` (open-licence tier first, then quality and
    title/metadata relevance, best across alias/translation variants). Stock
    API results (Pexels/Pixabay/Unsplash) are already provider-ranked for the
    query and are not subject to the title-coverage gate. Nothing is hidden or
    blocked on licensing grounds; returned fields are unchanged.
    """
    if not scout.tokenize(subject):
        return results
    stock = [
        item
        for item in results
        if isinstance(item, dict) and str(item.get("source") or "").lower() in STOCK_SOURCES
    ]
    regular = [
        item
        for item in results
        if not (isinstance(item, dict) and str(item.get("source") or "").lower() in STOCK_SOURCES)
    ]
    ranked = scout.rank_open_results(regular, subject, min_coverage=0.6, min_proximity=0.5) if regular else []
    if stock:
        ranked.extend(scout.rank_open_results(stock, subject))
    return ranked


def _annotate_open_results(results: list[dict], subject: str) -> list[dict]:
    """Attach ranking evidence, a human pick reason and download usability."""
    for item in results:
        if not isinstance(item, dict):
            continue
        raw_title = _one_line(item.get("title"), 200)
        if raw_title.lower().startswith("file:"):
            item["title"] = raw_title[5:].strip() or raw_title
        evidence = scout.explain_open_result(item, subject)
        if not item.get("license_tier"):
            item["license_tier"] = evidence.get("license_tier")
        if not item.get("license_spdx"):
            item["license_spdx"] = evidence.get("license_spdx")
        item["license_subtier"] = evidence.get("license_subtier")
        item["resolution_tier"] = evidence.get("resolution_tier")
        item["resolution_penalty"] = evidence.get("resolution_penalty")
        item["original_source"] = evidence.get("original_source")
        item["archive_reupload"] = evidence.get("archive_reupload")
        item["rank_score"] = evidence.get("score")
        item["rank_reason"] = evidence.get("reason")
        item["downloadable"] = open_result_has_usable_media(item)
        size = _open_result_size_estimate(item)
        if size.get("bytes") is not None:
            item["estimated_bytes"] = size["bytes"]
            item["estimated_size_source"] = size.get("source")
    return results


_URL_PREFIX_RE = re.compile(r"^(https?://\S+?):\s+(.+)$")


def _url_lookup_key(url: Any) -> str:
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return str(url or "")
    return urllib.parse.urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, "")
    )


def _group_research_errors(items: list[dict]) -> list[dict]:
    """Merge identical research errors (and repeated install guidance) into one entry.

    Research inspection errors are stored as ``<url>: <detail>``; pages that fail for the
    same reason are grouped so the full render/install hint is printed once, with the
    affected URLs counted/examples listed.
    """
    grouped: list[dict] = []
    index: dict[tuple[str, str], dict] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        raw_source = str(item.get("source") or "error").strip() or "error"
        source = raw_source if raw_source.startswith("research:") else "research:" + raw_source
        raw = _one_line(item.get("message") or "", 400)
        if not raw:
            continue
        url = None
        detail = raw
        match = _URL_PREFIX_RE.match(raw)
        if match:
            url, detail = match.group(1), match.group(2)
        key = (source, detail.lower())
        existing = index.get(key)
        if existing is None:
            entry = {"source": source, "message": raw, "_detail": detail, "_count": 1}
            if url:
                entry["_urls"] = [url]
            index[key] = entry
            grouped.append(entry)
        else:
            existing["_count"] = int(existing.get("_count") or 1) + 1
            urls = existing.setdefault("_urls", [])
            if url and url not in urls:
                urls.append(url)
    for entry in grouped:
        detail = entry.pop("_detail", entry.get("message", ""))
        count = int(entry.pop("_count", 1) or 1)
        urls = entry.pop("_urls", None)
        if urls and len(urls) > 1:
            examples = ", ".join(urls[:3]) + (f" (+{len(urls) - 3} more)" if len(urls) > 3 else "")
            entry["message"] = _one_line(
                f"{detail} (same error for {max(count, len(urls))} URLs: {examples})", 500
            )
            entry["count"] = max(count, len(urls))
            entry["urls"] = urls[:20]
        elif count > 1:
            entry["message"] = _one_line(f"{detail} (repeated {count} times)", 500)
            entry["count"] = count
    return grouped


def _duration_skip_error(
    *,
    source: str,
    angle: Optional[str],
    url: Optional[str],
    title: Optional[str],
    duration: Any,
    max_duration: int,
    extra: Optional[dict] = None,
) -> dict:
    clean_title = _one_line(title, 120) or "(untitled)"
    seconds = float(duration)
    message = (
        f"skipped \"{clean_title}\" ({human_duration(duration)}, {seconds:.0f}s): longer than "
        f"--max-duration {max_duration}s. {_duration_limit_guidance(max_duration, seconds)}"
        + (f" URL: {url}" if url else "")
    )
    entry: dict = {
        "source": source,
        "angle": angle,
        "url": url,
        "title": clean_title,
        "duration": duration,
        "limit": max_duration,
        "limit_type": "max_duration",
        "reason": "duration_limit",
        "suggested_max_duration": int(seconds) + 1,
        "message": message,
    }
    if extra:
        entry.update(extra)
    return entry


def _limit_error_fields(exc: BaseException, max_duration: int, max_mb: int) -> Optional[dict]:
    """Structured limit reason for download errors (None when not a cap rejection)."""
    message = _summarize_exception(exc, 400)
    if isinstance(exc, DurationLimitError) or re.search(
        r"(?:longer than|exceeds) --max-duration \d+", message
    ):
        return {
            "limit": max_duration,
            "limit_type": "max_duration",
            "reason": "duration_limit",
            "message": message,
        }
    if isinstance(exc, DownloadLimitError) or re.search(
        r"(?:larger than|exceeds|within) --max-mb \d+", message
    ):
        return {
            "limit": max_mb,
            "limit_type": "max_mb",
            "reason": "size_limit",
            "message": message,
        }
    return None


def run_find(
    subject_arg: str,
    *,
    pack: Optional[str] = None,
    angles_arg: Optional[str] = None,
    shots: bool = False,
    kind: str = "all",
    sources: Optional[list[str]] = None,
    per_angle: int = 3,
    open_limit: int = 5,
    download_n: int = 0,
    download_open_n: int = 0,
    max_duration: int = FIND_DEFAULT_MAX_DURATION,
    out_dir: Optional[str] = None,
    max_height: int = DEFAULT_MAX_HEIGHT,
    max_mb: int = DEFAULT_MAX_MB,
    min_confidence: Optional[float] = None,
    min_height: Any = verify.AUTO_MIN_HEIGHT,
    allow_install: bool = True,
    timeout: int = 900,
    transcode: Optional[str] = None,
    deep: bool = False,
    deep_timeout: int = 45,
    user_words: Optional[str] = None,
    research_enabled: bool = False,
    research_limit: int = 12,
    download_research_n: int = 0,
    project_name: Optional[str] = None,
    download_commentary: bool = False,
    allow_conditional: bool = False,
    allow_probable_official_downloads: bool = False,
    entity_override: Optional[str] = None,
    probe_probable_official: bool = False,
    archive: bool = False,
    total_mb: int = FIND_DEFAULT_TOTAL_MB,
    dry_run: bool = False,
    contact_sheet: bool = True,
) -> dict:
    scout.load_project_env()
    _drain_cleaned_partials()
    subject, auto_shots = split_best_shots_subject(subject_arg)
    if auto_shots and not pack and not angles_arg and not shots:
        shots = True
    pack_name, angles = resolve_angles(pack, angles_arg, shots)
    angles_effective: list[Optional[str]] = list(angles) if angles else [None]
    selected_sources = [str(source).strip().lower() for source in (sources or list(ALL_FIND_SOURCES)) if str(source).strip()]
    if "stock" in selected_sources:
        selected_sources = [source for source in selected_sources if source != "stock"]
        for provider in scout.configured_stock_sources() or list(STOCK_SOURCES):
            if provider not in selected_sources:
                selected_sources.append(provider)
    if sources is None or selected_sources == list(ALL_FIND_SOURCES):
        # Default/all search: add optional stock providers only when their keys exist.
        for provider in STOCK_SOURCES:
            if provider not in selected_sources and scout.stock_configured(provider):
                selected_sources.append(provider)
    stock_requested = [source for source in selected_sources if source in STOCK_SOURCES]
    active_stock = [source for source in stock_requested if scout.stock_configured(source)]
    unconfigured_stock = [source for source in stock_requested if source not in active_stock]
    open_sources = [source for source in selected_sources if source in OPEN_SOURCES] + active_stock
    do_youtube = "youtube" in selected_sources
    per_angle = max(1, min(10, int(per_angle)))
    open_limit = max(1, min(25, int(open_limit)))
    download_n = max(0, min(20, int(download_n)))
    download_open_n = max(0, min(20, int(download_open_n)))
    download_research_n = max(0, min(20, int(download_research_n or 0)))
    max_duration = max(0, int(max_duration or 0))
    if min_confidence is not None:
        try:
            min_confidence = max(0.0, min(1.0, float(min_confidence)))
        except (TypeError, ValueError):
            min_confidence = None
    archive = bool(archive)
    dry_run = bool(dry_run)
    try:
        total_mb = max(0, int(total_mb or 0))
    except (TypeError, ValueError):
        total_mb = FIND_DEFAULT_TOTAL_MB
    min_height_auto = (
        min_height is None
        or (isinstance(min_height, str) and min_height.strip().lower() == verify.AUTO_MIN_HEIGHT)
    )
    if min_height_auto:
        min_height_explicit: Optional[int] = None
    else:
        min_height_explicit = verify.resolve_min_height(min_height, archive=False)
    research_limit = max(1, min(50, int(research_limit)))

    stock_info = scout.stock_guidance(subject)
    stock_info["requested"] = stock_requested
    stock_info["active"] = active_stock
    stock_info["unconfigured_requested"] = unconfigured_stock

    errors: list[dict] = []
    if unconfigured_stock:
        missing_labels = []
        for provider in unconfigured_stock:
            meta = scout.STOCK_PROVIDERS.get(provider) or {}
            env_names = "/".join(meta.get("env") or ())
            missing_labels.append(f"{provider} (set {env_names})" if env_names else provider)
        errors.append(
            {
                "source": "stock",
                "message": (
                    "stock source(s) not configured: "
                    + ", ".join(missing_labels)
                    + "; set the key in the environment or a project .env, or run `sa.py doctor --check-stock`. "
                    "Keyless automated coverage is lanes 2 and 4. See stock.prompt for a ready stock-search prompt."
                ),
            }
        )
    ytdlp: Optional[str] = None
    if do_youtube:
        ytdlp = find_ytdlp(allow_install=allow_install)
        if not ytdlp:
            errors.append(
                {
                    "source": "youtube",
                    "message": "yt-dlp is not available; YouTube search was skipped (install yt-dlp, set YT_DLP, or allow auto-install)",
                }
            )

    fetch_n = min(20, max(8, per_angle * 4))
    raw_by_angle: dict[Optional[str], list[dict]] = {}
    open_payload: Optional[dict] = None
    open_error: Optional[str] = None
    research_payload: Optional[dict] = None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        open_future = None
        if open_sources:
            open_future = pool.submit(scout.scout, subject, kind, open_sources, open_limit, 10, 1)
        research_future = None
        if research_enabled:
            research_kwargs: dict = {"limit": research_limit}
            if entity_override:
                research_kwargs["entity_override"] = entity_override
            if probe_probable_official:
                research_kwargs["probe_probable_official"] = True
            if allow_probable_official_downloads:
                research_kwargs["allow_probable_official_downloads"] = True
            research_future = pool.submit(research.research, subject, **research_kwargs)
        youtube_futures = {}
        if do_youtube and ytdlp:
            for angle in angles_effective:
                future = pool.submit(yt_search, ytdlp, _angle_query(subject, angle), fetch_n, 90)
                youtube_futures[future] = angle
        for future, angle in youtube_futures.items():
            try:
                raw_by_angle[angle] = future.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "source": "youtube",
                        "angle": angle or "general",
                        "message": _summarize_exception(exc, 300),
                    }
                )
                raw_by_angle[angle] = []
        if open_future is not None:
            try:
                open_payload = open_future.result()
                raw_open_results = [
                    dict(item)
                    for item in (open_payload.get("results") or [])
                    if isinstance(item, dict)
                ]
                filtered = _filter_open_results(raw_open_results, subject)
                open_payload["results"] = _annotate_open_results(filtered, subject)
                for item in open_payload.get("errors") or []:
                    label = "open:" + str(item.get("source") or "?")
                    if item.get("kind"):
                        label += "/" + str(item["kind"])
                    errors.append({"source": label, "message": str(item.get("message") or "")[:300]})
            except Exception as exc:  # noqa: BLE001
                open_error = _summarize_exception(exc, 300)
                errors.append({"source": "open", "message": open_error})
        if research_future is not None:
            try:
                research_payload = research_future.result()
            except Exception as exc:  # noqa: BLE001
                message = _summarize_exception(exc, 300)
                research_payload = {
                    "subject": subject,
                    "entity": {"subject": subject, "name": subject, "resolved": False},
                    "sources": [],
                    "sites": [],
                    "candidates": [],
                    "errors": [{"source": "research", "message": message}],
                    "provider": None,
                }

    shots_intent = bool(auto_shots or pack_name in ("generic", "broll"))
    angle_payloads, intents = _rank_by_angles(
        raw_by_angle,
        angles_effective,
        subject,
        per_angle,
        pack=pack_name,
        shots=shots_intent,
        user_words=user_words,
        archive=archive,
    )
    archive_intent = bool(archive or any(intent.archive for intent in intents.values()))
    if min_height_explicit is not None:
        effective_min_height = min_height_explicit
    else:
        effective_min_height = (
            verify.ARCHIVE_MIN_HEIGHT if archive_intent else verify.DEFAULT_MIN_HEIGHT
        )

    def _gate_min_height_for(candidate: dict) -> int:
        if min_height_explicit is not None:
            return min_height_explicit
        if archive_intent:
            return verify.ARCHIVE_MIN_HEIGHT
        if verify.archive_source_match(candidate):
            return verify.ARCHIVE_MIN_HEIGHT
        return verify.DEFAULT_MIN_HEIGHT
    probe_stats = {"probed": 0, "resolved": 0, "failed": 0, "cached": 0}
    if do_youtube and ytdlp:
        probe_stats = _probe_finalist_resolutions(
            angle_payloads, intents, angles_effective, ytdlp, timeout=20
        )
    deep_checked = 0
    if deep:
        if do_youtube and ytdlp:
            deep_timeout = max(5, min(300, int(deep_timeout or 45)))
            deep_checked = _deep_enrich(angle_payloads, intents, angles_effective, ytdlp, deep_timeout)
        elif not do_youtube:
            errors.append(
                {
                    "source": "deep",
                    "message": "deep verification only applies to YouTube candidates; skipped because YouTube is not in --sources",
                }
            )

    # Annotate every finalist with auto-download eligibility and reasons
    # (candidates are never hidden; gates only affect --download selection).
    for angle, angle_obj in zip(angles_effective, angle_payloads):
        intent = intents.get(angle)
        for candidate in angle_obj.get("candidates") or []:
            gate_min_height = _gate_min_height_for(candidate)
            gate = _auto_download_gate(
                candidate,
                min_confidence=min_confidence,
                min_height=gate_min_height,
                max_duration=max_duration,
                intent=intent,
                download_commentary=bool(download_commentary),
            )
            notes = list(gate["notes"])
            if (
                min_height_auto
                and not archive_intent
                and gate_min_height == verify.ARCHIVE_MIN_HEIGHT
                and verify.DEFAULT_MIN_HEIGHT != verify.ARCHIVE_MIN_HEIGHT
            ):
                notes.append(
                    "archive source; --min-height auto resolved to "
                    f"{verify.ARCHIVE_MIN_HEIGHT}px"
                )
            candidate["auto_download"] = {
                "eligible": gate["allowed"],
                "reasons": gate["reasons"],
                "notes": notes,
                "min_confidence": gate["min_confidence"],
                "min_height": gate_min_height,
                "min_height_mode": "auto" if min_height_auto else "explicit",
                "download_commentary": bool(download_commentary),
                "authentic_required": gate.get("authentic_required", False),
                "authentic_source": gate.get("authentic_source", False),
                "content_type": gate.get("content_type"),
                "thumbnail": gate.get("thumbnail"),
                "needs_visual_review": True,
            }
            size = _candidate_size_estimate(candidate)
            candidate["estimated_bytes"] = size.get("bytes")
            candidate["estimated_size_source"] = size.get("source")

    base_intent = intents[angles_effective[0]].summary() if angles_effective else None
    payload: dict = {
        "subject": subject,
        "pack": pack_name,
        "sources": selected_sources,
        "youtube_searched": bool(do_youtube and ytdlp),
        "open_searched": bool(open_sources),
        "angles": angle_payloads,
        "open": open_payload,
        "stock": stock_info,
        "errors": errors,
        "downloads": [],
        "download_errors": [],
        "download_skips": [],
        "verification": {
            "engine": "verify",
            "deep": bool(deep),
            "deep_checked": deep_checked,
            "resolution_probes": probe_stats.get("probed", 0),
            "resolution_resolved": probe_stats.get("resolved", 0),
            "resolution_probe_failures": probe_stats.get("failed", 0),
            "download_commentary": bool(download_commentary),
            "min_height": effective_min_height,
            "min_height_requested": min_height if isinstance(min_height, (str, int)) else verify.AUTO_MIN_HEIGHT,
            "min_height_mode": "auto" if min_height_auto else "explicit",
            "archive_intent": archive_intent,
            "total_mb": total_mb,
            "dry_run": dry_run,
            "intent": base_intent,
        },
    }
    if open_error:
        payload["open_error"] = open_error
    if research_payload is not None:
        payload["research"] = research_payload
        errors.extend(_group_research_errors(research_payload.get("errors") or []))

    if dry_run:
        payload["dry_run"] = True
        payload["plan"] = []
        payload["projected_total_bytes"] = 0
        payload["projected_total_mb"] = 0.0
        payload["budget"] = {
            "total_mb": total_mb,
            "total_bytes": total_mb * 1024 * 1024 if total_mb > 0 else 0,
            "used_bytes": 0,
            "remaining_bytes": total_mb * 1024 * 1024 if total_mb > 0 else None,
            "unlimited": total_mb <= 0,
            "projected": True,
            "skipped": [],
        }
    if download_n <= 0 and download_open_n <= 0 and download_research_n <= 0:
        return payload

    target_dir = _resolve_find_out_dir(subject, out_dir)
    payload["out_dir"] = str(target_dir)
    manifest_entries: list[dict] = []
    download_log: list[dict] = []
    download_errors: list[dict] = []
    download_skips: list[dict] = []
    limit_skips: list[dict] = []
    total_bytes = total_mb * 1024 * 1024 if total_mb > 0 else 0
    budget_used = {"bytes": 0}
    budget_skips: list[dict] = []
    plan: list[dict] = []
    download_notes: list[dict] = []
    clean_project = _one_line(project_name, 120)
    find_project = clean_project or subject
    replace_project = bool(clean_project)
    manifest_error_recorded = False

    def _record_note(source: str, angle: str, url: Any, title: Any, note: str) -> None:
        download_notes.append(
            {
                "source": source,
                "angle": angle,
                "url": url,
                "title": _one_line(title, 120),
                "note": note,
            }
        )

    def _check_total_budget(
        projected_bytes: Optional[int],
        *,
        source: str,
        angle: str,
        url: Any,
        title: Any,
        extra: Optional[dict] = None,
    ) -> Optional[dict]:
        if not total_bytes or projected_bytes is None:
            return None
        used = budget_used["bytes"]
        if used + int(projected_bytes) <= total_bytes:
            return None
        remaining = max(0, total_bytes - used)
        message = (
            f"projected size {human_bytes(projected_bytes)} would exceed remaining --total-mb {total_mb} "
            f"budget ({human_bytes(remaining)} remaining; {human_bytes(used)} already selected); "
            "raise --total-mb (or 0 for unlimited) or pass --max-duration/--max-mb"
        )
        entry = {
            "source": source,
            "angle": angle,
            "url": url,
            "title": _one_line(title, 120),
            "reason": "total_budget",
            "limit_type": "total_mb",
            "limit": total_mb,
            "projected_bytes": int(projected_bytes),
            "budget_used_bytes": used,
            "budget_remaining_bytes": remaining,
            "message": message,
        }
        if extra:
            entry.update(extra)
        budget_skips.append(entry)
        return entry

    def _plan_entry(
        *,
        source: str,
        angle: str,
        url: Any,
        title: Any,
        projected_bytes: Optional[int],
        estimated_source: Optional[str],
        extra: Optional[dict] = None,
    ) -> dict:
        entry = {
            "source": source,
            "angle": angle,
            "url": url,
            "title": _one_line(title, 120),
            "projected_bytes": projected_bytes,
            "estimated_size_source": estimated_source,
        }
        if extra:
            entry.update(extra)
        plan.append(entry)
        if projected_bytes is not None:
            budget_used["bytes"] += int(projected_bytes)
        return entry

    find_state_path = target_dir / "find-state.json"
    active_download: dict = {"source": None, "angle": None, "url": None, "title": None}
    cleaned_parts: list[str] = []

    def _download_summary_now() -> dict:
        youtube_files = sum(
            1 for item in download_log
            if item.get("angle") != "research" and not str(item.get("angle") or "").startswith("open:")
        )
        open_files = sum(1 for item in download_log if str(item.get("angle") or "").startswith("open:"))
        research_files = sum(1 for item in download_log if item.get("angle") == "research")
        return {
            "youtube": youtube_files,
            "open": open_files,
            "research": research_files,
            "total": len(download_log),
            "requested": {
                "youtube_per_angle": download_n,
                "open": download_open_n,
                "research": download_research_n,
            },
        }

    def _set_active(source: Optional[str] = None, angle: Optional[str] = None,
                    url: Any = None, title: Any = None) -> None:
        active_download.update(
            {"source": source, "angle": angle, "url": url, "title": _one_line(title, 120) if title else None}
        )

    def write_find_state(state: str = "running", **extra: Any) -> None:
        """Atomically write incremental find state so an interrupt still leaves a summary."""
        if dry_run:
            return
        if state == "completed" and not download_log and not find_state_path.exists():
            return
        snapshot = {
            "version": VERSION,
            "state": state,
            "interrupted": state == "interrupted",
            "subject": subject,
            "pack": pack_name,
            "sources": selected_sources,
            "out_dir": str(target_dir),
            "updated_at": utc_now(),
            "manifest": payload.get("manifest"),
            "credits": payload.get("credits"),
            "verification": payload.get("verification"),
            "downloads": list(download_log),
            "download_errors": list(download_errors),
            "download_skips": list(download_skips),
            "download_notes": list(download_notes),
            "limit_skips": list(limit_skips),
            "download_summary": _download_summary_now(),
            "budget": {
                "total_mb": total_mb,
                "total_bytes": total_bytes,
                "used_bytes": budget_used["bytes"],
                "remaining_bytes": max(0, total_bytes - budget_used["bytes"]) if total_bytes else None,
                "unlimited": total_bytes <= 0,
                "projected": dry_run,
                "skips": list(budget_skips),
            },
            "active_download": dict(active_download) if active_download.get("url") else None,
            "partial_files_cleaned": list(cleaned_parts),
            "resume_hint": (
                "Completed files are already listed in sources.json/CREDITS.md; re-run the command to "
                "continue, or inspect this state file for the active candidate."
            ),
        }
        snapshot.update(extra)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(find_state_path, json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
        except Exception:  # noqa: BLE001 - state reporting must never break downloads
            pass

    def persist_entry(entry: dict) -> None:
        """Write/append the manifest and regenerate CREDITS after every successful download."""
        nonlocal manifest_error_recorded
        manifest_entries.append(entry)
        try:
            manifest_path, credits_path = write_manifest(
                target_dir, [entry], project=find_project, replace_project=replace_project
            )
        except Exception as exc:  # noqa: BLE001
            if not manifest_error_recorded:
                manifest_error_recorded = True
                download_errors.append(
                    {
                        "source": "manifest",
                        "message": (
                            f"files were downloaded to {target_dir}, but writing sources.json/CREDITS.md failed: {exc}"
                        ),
                    }
                )
        else:
            payload["manifest"] = str(manifest_path)
            payload["credits"] = str(credits_path)

    if not dry_run and target_dir.exists():
        cleaned_parts.extend(_cleanup_stale_parts(target_dir))

    if download_n > 0:
        if not do_youtube:
            download_errors.append({"source": "youtube", "message": "download skipped: YouTube is not in --sources"})
        elif not ytdlp:
            download_errors.append({"source": "youtube", "message": "download skipped: yt-dlp is not available"})
        else:
            for angle, angle_obj in zip(angles_effective, angle_payloads):
                intent = intents.get(angle)
                obtained = 0
                if not angle_obj["candidates"]:
                    download_errors.append(
                        {"source": "youtube", "angle": angle_obj["name"], "message": "no candidates to download"}
                    )
                    continue
                skipped_gate = 0
                resolution_only_high_conf = 0
                resolution_fallbacks: list[tuple[dict, int]] = []
                selected: list[tuple[dict, int]] = []
                for candidate in angle_obj["candidates"]:
                    gate_min_height = _gate_min_height_for(candidate)
                    gate = _auto_download_gate(
                        candidate,
                        min_confidence=min_confidence,
                        min_height=gate_min_height,
                        max_duration=max_duration,
                        intent=intent,
                        download_commentary=bool(download_commentary),
                    )
                    if not gate["allowed"]:
                        skipped_gate += 1
                        quality = candidate.get("quality") or {}
                        resolution = quality.get("resolution") or {}
                        gate_reasons = list(gate["reasons"])
                        download_skips.append(
                            {
                                "source": "youtube",
                                "angle": angle_obj["name"],
                                "url": candidate.get("url"),
                                "title": candidate.get("title"),
                                "confidence": candidate.get("confidence"),
                                "height": resolution.get("height"),
                                "flags": list(quality.get("flags") or []),
                                "content_type": gate.get("content_type"),
                                "authentic_source": gate.get("authentic_source"),
                                "thumbnail": gate.get("thumbnail"),
                                "needs_visual_review": True,
                                "reasons": gate_reasons,
                            }
                        )
                        if any("exceeds --max-duration" in reason for reason in gate_reasons):
                            duration = candidate.get("duration")
                            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                                skip = _duration_skip_error(
                                    source="youtube",
                                    angle=angle_obj["name"],
                                    url=candidate.get("url"),
                                    title=candidate.get("title"),
                                    duration=duration,
                                    max_duration=max_duration,
                                )
                                candidate["download_skipped"] = {
                                    "reason": "duration_limit",
                                    "limit": max_duration,
                                    "duration": duration,
                                    "message": skip["message"],
                                }
                                limit_skips.append(skip)
                                download_errors.append(skip)
                        resolution_only = bool(gate_reasons) and all(
                            "below --min-height" in reason for reason in gate_reasons
                        )
                        confidence = candidate.get("confidence")
                        if (
                            resolution_only
                            and min_height_auto
                            and isinstance(confidence, (int, float))
                            and not isinstance(confidence, bool)
                            and confidence >= max(0.85, float(verify.min_confidence_for_intent(intent, min_confidence) or 0.0))
                        ):
                            resolution_only_high_conf += 1
                            if bool(candidate.get("verified")) or verify.archive_source_match(candidate):
                                resolution_fallbacks.append((candidate, gate_min_height))
                        continue
                    selected.append((candidate, gate_min_height))
                fallback_candidate: Optional[dict] = None
                if not selected and resolution_fallbacks:
                    fallback_candidate, fallback_min_height = sorted(
                        resolution_fallbacks,
                        key=lambda pair: (
                            verify.archive_source_match(pair[0]),
                            float(pair[0].get("confidence") or 0.0),
                            float(pair[0].get("score") or 0.0),
                        ),
                        reverse=True,
                    )[0]
                    selected.append((fallback_candidate, fallback_min_height))
                    auto = fallback_candidate.get("auto_download")
                    if isinstance(auto, dict):
                        auto["fallback_selected"] = True
                        auto["fallback_reason"] = (
                            "all high-confidence candidates were skipped only on resolution; "
                            "selected as auto fallback (use --min-height 480 (or 720) for archive footage)"
                        )
                    _record_note(
                        "youtube",
                        angle_obj["name"],
                        fallback_candidate.get("url"),
                        fallback_candidate.get("title"),
                        "auto fallback selected the highest-confidence candidate skipped only on resolution; "
                        "use --min-height 480 (or 720) for archive footage",
                    )
                for candidate, _gate_min_height in selected:
                    if obtained >= download_n:
                        break
                    size = _candidate_size_estimate(candidate)
                    projected = size.get("bytes")
                    estimated_source = size.get("source")
                    candidate["estimated_bytes"] = projected
                    candidate["estimated_size_source"] = estimated_source
                    if projected is None:
                        _record_note(
                            "youtube",
                            angle_obj["name"],
                            candidate.get("url"),
                            candidate.get("title"),
                            "size unknown; --total-mb budget could not be projected",
                        )
                    resolution = (candidate.get("quality") or {}).get("resolution") or {}
                    budget_skip = _check_total_budget(
                        projected,
                        source="youtube",
                        angle=angle_obj["name"],
                        url=candidate.get("url"),
                        title=candidate.get("title"),
                        extra={
                            "confidence": candidate.get("confidence"),
                            "height": resolution.get("height"),
                        },
                    )
                    if budget_skip:
                        skip_message = budget_skip["message"]
                        candidate["download_skipped"] = {
                            "reason": "total_budget",
                            "limit": total_mb,
                            "projected_bytes": projected,
                            "message": skip_message,
                        }
                        download_skips.append(
                            {
                                "source": "youtube",
                                "angle": angle_obj["name"],
                                "url": candidate.get("url"),
                                "title": candidate.get("title"),
                                "confidence": candidate.get("confidence"),
                                "height": resolution.get("height"),
                                "flags": list((candidate.get("quality") or {}).get("flags") or []),
                                "reasons": [skip_message],
                                "reason": "total_budget",
                                "projected_bytes": projected,
                                "budget_remaining_bytes": budget_skip["budget_remaining_bytes"],
                            }
                        )
                        continue
                    if dry_run:
                        _plan_entry(
                            source="youtube",
                            angle=angle_obj["name"],
                            url=candidate.get("url"),
                            title=candidate.get("title"),
                            projected_bytes=projected,
                            estimated_source=estimated_source,
                            extra={
                                "confidence": candidate.get("confidence"),
                                "height": resolution.get("height"),
                                "duration": candidate.get("duration"),
                                "fallback": candidate is fallback_candidate,
                            },
                        )
                        obtained += 1
                        continue
                    _set_active("youtube", angle_obj["name"], candidate.get("url"), candidate.get("title"))
                    write_find_state("running")
                    try:
                        record = download_via_ytdlp(
                            candidate["url"],
                            target_dir,
                            max_height=max_height,
                            max_mb=max_mb,
                            max_duration=max_duration,
                            ytdlp=ytdlp,
                            allow_install=False,
                            source_url=candidate["url"],
                            timeout=timeout,
                            transcode=transcode,
                            title=candidate.get("title"),
                            page_title=candidate.get("title"),
                            angle=angle_obj["name"],
                        )
                        record["entry"]["angle"] = angle_obj["name"]
                        quality = candidate.get("quality") or {}
                        thumbnail = candidate.get("thumbnail") or quality.get("thumbnail")
                        entry = record["entry"]
                        entry["content_type"] = candidate.get("content_type") or quality.get("content_type")
                        entry["authentic_source"] = bool(
                            candidate.get("authentic_source")
                            if candidate.get("authentic_source") is not None
                            else quality.get("authentic_source")
                        )
                        entry["needs_visual_review"] = True
                        if thumbnail:
                            entry["thumbnail"] = thumbnail
                        record["needs_visual_review"] = True
                        if thumbnail:
                            record["thumbnail"] = thumbnail
                        record["content_type"] = entry.get("content_type")
                        record["authentic_source"] = entry.get("authentic_source")
                        _attach_visual_evidence(record, target_dir, enabled=contact_sheet)
                        persist_entry(entry)
                        actual_bytes = record.get("entry", {}).get("bytes")
                        if not isinstance(actual_bytes, (int, float)) or isinstance(actual_bytes, bool) or actual_bytes < 0:
                            try:
                                actual_bytes = Path(record.get("path") or "").stat().st_size
                            except OSError:
                                actual_bytes = projected or 0
                        budget_used["bytes"] += int(actual_bytes or 0)
                        download_log.append({"angle": angle_obj["name"], **record})
                        obtained += 1
                        _set_active()
                        write_find_state("running")
                    except Exception as exc:  # noqa: BLE001
                        _set_active()
                        error = {
                            "source": "youtube",
                            "angle": angle_obj["name"],
                            "url": candidate.get("url"),
                            "title": _one_line(candidate.get("title"), 120),
                            "message": _summarize_exception(exc, 380),
                        }
                        limit_error = _limit_error_fields(exc, max_duration, max_mb)
                        if limit_error:
                            error.update(limit_error)
                            error["duration"] = candidate.get("duration")
                            limit_skips.append(dict(error))
                            candidate["download_skipped"] = {
                                "reason": error["reason"],
                                "limit": error["limit"],
                                "duration": candidate.get("duration"),
                                "message": error["message"],
                            }
                        download_errors.append(error)
                        write_find_state("running")
                if obtained > 0:
                    for error in download_errors:
                        if error.get("source") == "youtube" and error.get("angle") == angle_obj["name"]:
                            error["fallback_succeeded"] = True
                budget_skipped_here = [
                    entry for entry in budget_skips
                    if entry.get("source") == "youtube" and entry.get("angle") == angle_obj["name"]
                ]
                if obtained == 0 and budget_skipped_here and not dry_run:
                    download_errors.append(
                        {
                            "source": "youtube",
                            "angle": angle_obj["name"],
                            "message": (
                                f"no candidates downloaded: {len(budget_skipped_here)} skipped by --total-mb "
                                f"{total_mb} budget (see budget.skips and download_skips)"
                            ),
                        }
                    )
                if resolution_only_high_conf and obtained == 0 and not dry_run:
                    download_errors.append(
                        {
                            "source": "youtube",
                            "angle": angle_obj["name"],
                            "message": (
                                f"all {resolution_only_high_conf} high-confidence candidate(s) were skipped only on "
                                f"resolution (--min-height); use --min-height 480 (or 720) for archive footage "
                                "or pass --min-height auto"
                            ),
                        }
                    )
                elif skipped_gate and obtained == 0 and not dry_run and not budget_skipped_here:
                    download_errors.append(
                        {
                            "source": "youtube",
                            "angle": angle_obj["name"],
                            "message": f"no candidates downloaded: {skipped_gate} skipped by auto-download gates (see download_skips)",
                        }
                    )

    if download_open_n > 0 and not open_payload:
        download_errors.append({"source": "open", "message": "download skipped: no open sources selected"})

    if download_open_n > 0 and open_payload:
        obtained = 0
        results = open_payload.get("results") or []
        usable = [item for item in results if open_result_has_usable_media(item)]
        skipped_unusable = len(results) - len(usable)
        skipped_resolution = 0
        open_notes: list[dict] = []
        if skipped_unusable:
            open_payload["skipped_unusable"] = skipped_unusable
        if not results:
            download_errors.append({"source": "open", "message": "no open-source candidates to download"})
        elif not usable:
            download_errors.append(
                {"source": "open", "message": "no open-source candidates with usable media to download"}
            )
        # Resolution gate is evaluated for every usable open result so skipped
        # SD items are reported even when a higher-ranked HD pick fills the slot.
        open_min_height = int(effective_min_height) if effective_min_height else 0
        eligible_usable: list[dict] = []
        for result in usable:
            open_angle = f"open:{result.get('source')}"
            open_url = result.get("page_url") or result.get("media_url")
            result_height = result.get("height")
            result_width = result.get("width")
            if open_min_height > 0:
                if isinstance(result_height, (int, float)) and not isinstance(result_height, bool) and result_height > 0:
                    if int(result_height) < open_min_height:
                        if result_width:
                            label = f"{int(result_width)}x{int(result_height)}"
                        else:
                            label = f"{int(result_height)}p"
                        reason = _resolution_gate_reason(label, open_min_height)
                        skip_message = (
                            f"skipped \"{_one_line(result.get('title'), 120)}\": {reason}"
                        )
                        result["download_skipped"] = {
                            "reason": "resolution_limit",
                            "min_height": open_min_height,
                            "height": int(result_height),
                            "width": int(result_width) if isinstance(result_width, (int, float)) and result_width > 0 else None,
                            "message": skip_message,
                        }
                        download_skips.append(
                            {
                                "source": result.get("source") or "open",
                                "open_source": result.get("source"),
                                "angle": open_angle,
                                "url": open_url,
                                "title": result.get("title"),
                                "width": result.get("width"),
                                "height": result_height,
                                "reasons": [reason],
                                "rank_reason": result.get("rank_reason"),
                                "notes": [
                                    f"below --min-height {open_min_height}px delivery gate; "
                                    "item stays listed for explicit download"
                                ],
                                "reason": "resolution_limit",
                                "message": skip_message,
                            }
                        )
                        skipped_resolution += 1
                        continue
                else:
                    resolution_note = "resolution unknown; --min-height could not be verified"
                    result["download_note"] = resolution_note
                    open_notes.append(
                        {
                            "source": result.get("source"),
                            "url": open_url,
                            "title": _one_line(result.get("title"), 120),
                            "note": resolution_note,
                        }
                    )
                    _record_note(
                        result.get("source") or "open",
                        open_angle,
                        open_url,
                        result.get("title"),
                        resolution_note,
                    )
            eligible_usable.append(result)
        # Default open auto-download selects only open-licence-tier candidates.
        # Conditional/unknown tiers need explicit --allow-conditional, and budget
        # exhaustion never silently falls through to a non-open licence.
        open_tier: list[dict] = []
        other_tier: list[dict] = []
        for result in eligible_usable:
            tier = str(result.get("license_tier") or "").strip().lower()
            if not tier:
                evidence = scout.explain_open_result(result, subject)
                tier = str(evidence.get("license_tier") or "unknown").strip().lower()
                result["license_tier"] = tier
            if tier == "open":
                open_tier.append(result)
            else:
                other_tier.append(result)
        non_open_skipped = 0
        if not allow_conditional:
            for result in other_tier:
                tier = str(result.get("license_tier") or "unknown").strip().lower()
                open_angle = f"open:{result.get('source')}"
                open_url = result.get("page_url") or result.get("media_url")
                message = (
                    f"licence tier {tier} requires --allow-conditional for open auto-download "
                    f"(licence: {_one_line(result.get('license'), 80) or 'unknown'}); item stays listed "
                    "for explicit `sa.py download`"
                )
                result["download_skipped"] = {
                    "reason": "license_tier",
                    "license_tier": tier,
                    "license": result.get("license"),
                    "message": message,
                }
                download_skips.append(
                    {
                        "source": result.get("source") or "open",
                        "open_source": result.get("source"),
                        "angle": open_angle,
                        "url": open_url,
                        "title": result.get("title"),
                        "width": result.get("width"),
                        "height": result.get("height"),
                        "license_tier": tier,
                        "license": result.get("license"),
                        "reasons": [message],
                        "rank_reason": result.get("rank_reason"),
                        "reason": "license_tier",
                        "message": message,
                    }
                )
                non_open_skipped += 1
            ordered_results = open_tier
        else:
            ordered_results = open_tier + other_tier
        for result in ordered_results:
            if obtained >= download_open_n:
                break
            open_angle = f"open:{result.get('source')}"
            open_url = result.get("page_url") or result.get("media_url")
            result_height = result.get("height")
            result_width = result.get("width")
            resolution_note = result.get("download_note")
            result_duration = result.get("duration")
            if max_duration and isinstance(result_duration, (int, float)) and result_duration > max_duration:
                skip = _duration_skip_error(
                    source=result.get("source") or "open",
                    angle=open_angle,
                    url=open_url,
                    title=result.get("title"),
                    duration=result_duration,
                    max_duration=max_duration,
                )
                result["download_skipped"] = {
                    "reason": "duration_limit",
                    "limit": max_duration,
                    "duration": result_duration,
                    "message": skip["message"],
                }
                limit_skips.append(skip)
                download_errors.append(skip)
                continue
            size = _open_result_size_estimate(result)
            projected = size.get("bytes")
            estimated_source = size.get("source")
            if projected is None:
                _record_note(
                    result.get("source") or "open",
                    open_angle,
                    open_url,
                    result.get("title"),
                    "size unknown; --total-mb budget could not be projected",
                )
            budget_skip = _check_total_budget(
                projected,
                source=result.get("source") or "open",
                angle=open_angle,
                url=open_url,
                title=result.get("title"),
                extra={"height": result_height, "width": result_width},
            )
            if budget_skip:
                skip_message = budget_skip["message"]
                result["download_skipped"] = {
                    "reason": "total_budget",
                    "limit": total_mb,
                    "projected_bytes": projected,
                    "message": skip_message,
                }
                download_skips.append(
                    {
                        "source": result.get("source") or "open",
                        "open_source": result.get("source"),
                        "angle": open_angle,
                        "url": open_url,
                        "title": result.get("title"),
                        "height": result_height,
                        "reasons": [skip_message],
                        "reason": "total_budget",
                        "projected_bytes": projected,
                        "budget_remaining_bytes": budget_skip["budget_remaining_bytes"],
                    }
                )
                continue
            pick_reason = result.get("rank_reason") or scout.explain_open_result(result, subject).get(
                "reason"
            )
            if resolution_note and resolution_note not in str(pick_reason):
                pick_reason = f"{pick_reason}; {resolution_note}"
            if dry_run:
                _plan_entry(
                    source=result.get("source") or "open",
                    angle=open_angle,
                    url=open_url,
                    title=result.get("title"),
                    projected_bytes=projected,
                    estimated_source=estimated_source,
                    extra={
                        "height": result_height,
                        "width": result_width,
                        "duration": result_duration,
                        "pick_reason": pick_reason,
                        "notes": [resolution_note] if resolution_note else [],
                    },
                )
                obtained += 1
                continue
            _set_active(result.get("source") or "open", open_angle, open_url, result.get("title"))
            write_find_state("running")
            try:
                record = download_open_result(
                    result,
                    target_dir,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    max_height=max_height,
                    timeout=timeout,
                    allow_install=allow_install,
                    transcode=transcode,
                    pick_reason=pick_reason,
                )
                record["entry"]["angle"] = open_angle
                _attach_visual_evidence(record, target_dir, enabled=contact_sheet)
                persist_entry(record["entry"])
                actual_bytes = record.get("entry", {}).get("bytes")
                if not isinstance(actual_bytes, (int, float)) or isinstance(actual_bytes, bool) or actual_bytes < 0:
                    try:
                        actual_bytes = Path(record.get("path") or "").stat().st_size
                    except OSError:
                        actual_bytes = projected or 0
                budget_used["bytes"] += int(actual_bytes or 0)
                log_item = {"angle": open_angle, "pick_reason": pick_reason, **record}
                if resolution_note:
                    log_item["notes"] = [resolution_note]
                download_log.append(log_item)
                obtained += 1
                _set_active()
                write_find_state("running")
            except Exception as exc:  # noqa: BLE001
                _set_active()
                error = {
                    "source": result.get("source") or "open",
                    "angle": open_angle,
                    "url": open_url,
                    "title": _one_line(result.get("title"), 120),
                    "message": _summarize_exception(exc, 380),
                }
                limit_error = _limit_error_fields(exc, max_duration, max_mb)
                if limit_error:
                    error.update(limit_error)
                    limit_skips.append(dict(error))
                download_errors.append(error)
                write_find_state("running")
        if open_notes:
            open_payload["download_notes"] = open_notes
        open_payload["min_height"] = int(effective_min_height)
        open_payload["allow_conditional"] = bool(allow_conditional)
        if non_open_skipped:
            open_payload["skipped_license_tier"] = non_open_skipped
            if obtained == 0 and not dry_run:
                download_errors.append(
                    {
                        "source": "open",
                        "message": (
                            f"no open-licence-tier candidates downloaded: {non_open_skipped} "
                            "conditional/unknown-licence item(s) require --allow-conditional "
                            "(see download_skips)"
                        ),
                    }
                )
        if skipped_resolution:
            open_payload["skipped_resolution"] = skipped_resolution
            if obtained == 0 and not dry_run:
                download_errors.append(
                    {
                        "source": "open",
                        "message": (
                            f"no open-source candidates downloaded: {skipped_resolution} skipped by "
                            f"--min-height {int(effective_min_height)}px (see download_skips)"
                        ),
                    }
                )
        if obtained == 0 and not dry_run:
            open_budget_skips = [
                entry for entry in budget_skips
                if entry.get("source") not in ("youtube", "research")
            ]
            if open_budget_skips:
                download_errors.append(
                    {
                        "source": "open",
                        "message": (
                            f"no open-source candidates downloaded: {len(open_budget_skips)} skipped by "
                            f"--total-mb {total_mb} budget (see budget.skips and download_skips)"
                        ),
                    }
                )

    def _research_auto_download_candidate(candidate: dict) -> bool:
        if not isinstance(candidate, dict):
            return False
        if not candidate.get("downloadable") or candidate.get("kind") not in ("page", "media", "embed", "stream"):
            return False
        if "auto_download" in candidate:
            return bool(candidate.get("auto_download"))
        entity = (payload.get("research") or {}).get("entity") or {}
        allowed, _ = research.assess_auto_download(candidate, entity, subject)
        return bool(allowed)

    if download_research_n > 0 and not research_enabled:
        download_errors.append(
            {"source": "research", "message": "download skipped: --download-research requires --research"}
        )
    if research_enabled and download_research_n > 0:
        research_section = payload.get("research") or {}
        research_candidates = sorted(
            [
                cand
                for cand in (research_section.get("candidates") or [])
                if _research_auto_download_candidate(cand)
            ],
            key=_research_candidate_priority,
        )
        if not research_candidates:
            download_errors.append(
                {
                    "source": "research",
                    "message": "no auto-download research candidates (leads are listed only; use sa.py download URL for a specific lead)",
                }
            )
        entity_name = (research_section.get("entity") or {}).get("name") or subject
        page_titles: dict[str, str] = {}
        for site in research_section.get("sites") or []:
            site_title = _one_line(site.get("title"), 200)
            if site_title:
                for key in (site.get("url"), site.get("final_url")):
                    if key:
                        page_titles[_url_lookup_key(key)] = site_title
            for page in site.get("pages_inspected") or []:
                inspected_title = _one_line(page.get("title"), 200)
                if inspected_title:
                    for key in (page.get("url"), page.get("final_url")):
                        if key:
                            page_titles[_url_lookup_key(key)] = inspected_title
        known_media_keys = {
            research._dedupe_key(research.canonical_url(str(c.get("url") or "")) or "")
            for c in research_candidates
            if str(c.get("kind") or "").lower() in ("media", "stream")
        }
        selected_keys: set[str] = set()
        size_cache: dict[str, dict] = {}
        resolution_cache: dict[str, dict] = {}
        obtained = 0
        for original_candidate in research_candidates:
            if obtained >= download_research_n:
                break
            candidate = original_candidate
            candidate_kind = str(candidate.get("kind") or "").lower()
            if candidate_kind == "page":
                page_url = str(candidate.get("url") or "")
                cache_key = research._dedupe_key(research.canonical_url(page_url) or page_url)
                if cache_key not in resolution_cache:
                    resolution_cache[cache_key] = _resolve_research_page_candidate(candidate)
                resolution = resolution_cache[cache_key]
                resolved = resolution.get("resolved") if isinstance(resolution, dict) else None
                if resolved:
                    resolved_url = str(resolved.get("url") or "")
                    resolved_key = research._dedupe_key(research.canonical_url(resolved_url) or resolved_url)
                    if resolved_key in known_media_keys or resolved_key in selected_keys:
                        page_title = _one_line(candidate.get("title") or page_url, 120)
                        _record_note(
                            "research", "research", page_url, page_title,
                            f"page candidate resolved to already-listed media ({resolved_url}); skipped duplicate",
                        )
                        continue
                    candidate = resolved
                else:
                    reason = str((resolution or {}).get("reason") or "no embedded media")
                    page_title = _one_line(candidate.get("title") or page_url, 120)
                    _record_note(
                        "research", "research", page_url, page_title,
                        f"page/gallery candidate skipped for auto-download: {reason}",
                    )
                    download_skips.append(
                        {
                            "source": "research",
                            "angle": "research",
                            "url": page_url,
                            "title": page_title,
                            "kind": "page",
                            "category": candidate.get("category"),
                            "confidence": candidate.get("confidence"),
                            "reason": "unresolved_page",
                            "reasons": [f"page candidate resolved no embedded media: {reason}"],
                        }
                    )
                    continue
            candidate_url = str(candidate.get("url") or "")
            candidate_key = research._dedupe_key(research.canonical_url(candidate_url) or candidate_url)
            if candidate_key in selected_keys:
                continue
            if str(candidate.get("kind") or "").lower() == "media":
                if not any(candidate.get(k) for k in ("size_bytes", "size", "content_length", "filesize_bytes")):
                    if candidate_key not in size_cache:
                        size_cache[candidate_key] = _probe_remote_size(candidate_url)
                    probe = size_cache[candidate_key]
                    size_bytes = probe.get("bytes") if isinstance(probe, dict) else None
                    if isinstance(size_bytes, int) and size_bytes > 0:
                        candidate["size_bytes"] = size_bytes
                        candidate["size_source"] = str(probe.get("source") or "HTTP header")
                    elif isinstance(probe, dict) and probe.get("error"):
                        candidate.setdefault("size_probe_error", probe.get("error"))
            mode = candidate.get("download_mode") or "auto"
            found_on_value = candidate.get("resolved_from_page") or candidate.get("found_on")
            origin_page = found_on_value if _is_http_url(str(found_on_value or "")) else None
            origin_title = (
                page_titles.get(_url_lookup_key(origin_page))
                if origin_page
                else None
            ) or _one_line(candidate.get("page_title") or candidate.get("origin_title"), 200) or None
            readable_title = _resolve_research_title(candidate, origin_title, entity_name)
            candidate_publisher = _readable_publisher(origin_page, candidate.get("url"))
            size = _research_size_estimate(candidate)
            projected = size.get("bytes")
            estimated_source = size.get("source")
            if projected is None:
                _record_note(
                    "research",
                    "research",
                    candidate.get("url"),
                    readable_title,
                    "size unknown; --total-mb budget could not be projected",
                )
            budget_skip = _check_total_budget(
                projected,
                source="research",
                angle="research",
                url=candidate.get("url"),
                title=readable_title,
                extra={
                    "kind": candidate.get("kind"),
                    "confidence": candidate.get("confidence"),
                    "duration": candidate.get("duration"),
                },
            )
            if budget_skip:
                skip_message = budget_skip["message"]
                original_candidate["download_skipped"] = {
                    "reason": "total_budget",
                    "limit": total_mb,
                    "projected_bytes": projected,
                    "message": skip_message,
                }
                if candidate is not original_candidate:
                    candidate["download_skipped"] = original_candidate["download_skipped"]
                download_skips.append(
                    {
                        "source": "research",
                        "angle": "research",
                        "url": candidate.get("url"),
                        "title": readable_title,
                        "kind": candidate.get("kind"),
                        "confidence": candidate.get("confidence"),
                        "reasons": [skip_message],
                        "reason": "total_budget",
                        "projected_bytes": projected,
                        "budget_remaining_bytes": budget_skip["budget_remaining_bytes"],
                    }
                )
                continue
            if dry_run:
                plan_extra = {
                    "kind": candidate.get("kind"),
                    "confidence": candidate.get("confidence"),
                    "duration": candidate.get("duration"),
                }
                if candidate.get("resolved_from_page"):
                    plan_extra["resolved_from_page"] = candidate.get("resolved_from_page")
                    plan_extra["original_kind"] = "page"
                _plan_entry(
                    source="research",
                    angle="research",
                    url=candidate.get("url"),
                    title=readable_title,
                    projected_bytes=projected,
                    estimated_source=estimated_source,
                    extra=plan_extra,
                )
                selected_keys.add(candidate_key)
                obtained += 1
                continue
            _set_active("research", "research", candidate.get("url"), readable_title)
            write_find_state("running")
            try:
                records = download_any(
                    candidate["url"],
                    target_dir,
                    embedded=(mode == "embedded"),
                    max_height=max_height,
                    max_mb=max_mb,
                    max_duration=max_duration,
                    limit=1,
                    allow_install=allow_install,
                    timeout=timeout,
                    transcode=transcode,
                    title=readable_title,
                    publisher=candidate_publisher,
                    origin_page=origin_page,
                    page_title=origin_title,
                    angle="research",
                )
            except Exception as exc:  # noqa: BLE001
                error = {
                    "source": "research",
                    "kind": candidate.get("kind"),
                    "url": candidate.get("url"),
                    "message": _summarize_exception(exc, 380),
                }
                limit_error = _limit_error_fields(exc, max_duration, max_mb)
                if limit_error:
                    error.update(limit_error)
                    error["title"] = readable_title
                    error["duration"] = candidate.get("duration")
                    limit_skips.append(dict(error))
                download_errors.append(error)
                _set_active()
                write_find_state("running")
                continue
            selected_keys.add(candidate_key)
            for record in records:
                entry = record["entry"]
                entry["angle"] = "research"
                entry.setdefault("shot", None)
                if origin_page:
                    entry.setdefault("origin_page", origin_page)
                if origin_title:
                    entry.setdefault("page_title", origin_title)
                entry["research"] = {
                    "subject": subject,
                    "entity": entity_name,
                    "kind": candidate.get("kind"),
                    "category": candidate.get("category"),
                    "confidence": candidate.get("confidence"),
                    "reason": candidate.get("reason"),
                    "found_on": candidate.get("found_on"),
                    "page_title": candidate.get("page_title") or origin_title,
                    "origin_page": origin_page,
                    "discovered_title": candidate.get("title"),
                    "official": candidate.get("official"),
                }
                if candidate.get("resolved_from_page"):
                    entry["research"]["resolved_from_page"] = candidate.get("resolved_from_page")
                _attach_visual_evidence(record, target_dir, enabled=contact_sheet)
                persist_entry(entry)
                actual_bytes = entry.get("bytes")
                if not isinstance(actual_bytes, (int, float)) or isinstance(actual_bytes, bool) or actual_bytes < 0:
                    try:
                        actual_bytes = Path(record.get("path") or "").stat().st_size
                    except OSError:
                        actual_bytes = 0
                budget_used["bytes"] += int(actual_bytes or 0)
                download_log.append(
                    {
                        "angle": "research",
                        "kind": candidate.get("kind"),
                        "confidence": candidate.get("confidence"),
                        "reason": candidate.get("reason"),
                        **record,
                    }
                )
                obtained += 1
                _set_active()
                write_find_state("running")
                if obtained >= download_research_n:
                    break

    youtube_files = sum(
        1 for item in download_log
        if item.get("angle") != "research" and not str(item.get("angle") or "").startswith("open:")
    )
    open_files = sum(1 for item in download_log if str(item.get("angle") or "").startswith("open:"))
    research_files = sum(1 for item in download_log if item.get("angle") == "research")
    payload["downloads"] = download_log
    payload["download_errors"] = download_errors
    payload["download_skips"] = download_skips
    payload["download_summary"] = {
        "youtube": youtube_files,
        "open": open_files,
        "research": research_files,
        "total": len(download_log),
        "requested": {
            "youtube_per_angle": download_n,
            "open": download_open_n,
            "research": download_research_n,
        },
    }
    payload["download_notes"] = download_notes
    payload["budget"] = {
        "total_mb": total_mb,
        "total_bytes": total_bytes,
        "used_bytes": budget_used["bytes"],
        "remaining_bytes": max(0, total_bytes - budget_used["bytes"]) if total_bytes else None,
        "unlimited": total_bytes <= 0,
        "projected": dry_run,
        "skips": budget_skips,
    }
    if dry_run:
        payload["dry_run"] = True
        payload["plan"] = plan
        payload["projected_total_bytes"] = budget_used["bytes"]
        payload["projected_total_mb"] = round(budget_used["bytes"] / (1024 * 1024), 2)
    if limit_skips:
        payload["limit_skips"] = limit_skips
    write_find_state("completed")
    return payload


# --------------------------------------------------------------------------
# inspect
# --------------------------------------------------------------------------

def ytdlp_probe(ytdlp: str, url: str, timeout: int = 45) -> dict:
    command = [ytdlp, "--skip-download", "--no-warnings", "--no-playlist", "--dump-json", url]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": f"yt-dlp metadata probe timed out after {timeout}s"}
    info: Optional[dict] = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                info = json.loads(line)
            except ValueError:
                continue
    if proc.returncode != 0 or not info:
        return {"error": _summarize_ytdlp_error(proc.stderr or "", proc.stdout or "", proc.returncode)[:240]}
    license_signal = licensing.from_ytdlp(info)
    description_signals = licensing.rights_signals_from_text(
        info.get("description") if isinstance(info.get("description"), str) else None,
        source="yt-dlp:description",
        confidence="medium",
        rights_basis="underlying-work",
        context_label="yt-dlp uploader description",
        pd_phrase="declared in uploader description",
        rights_phrase="declared in uploader description",
    )
    return {
        "title": info.get("title"),
        "uploader": info.get("uploader") or info.get("channel"),
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "width": info.get("width"),
        "height": info.get("height"),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "license": info.get("license"),
        "license_signal": license_signal,
        "license_signals": licensing.merge_signals(license_signal, description_signals),
        "description_signals": description_signals,
        "webpage_url": info.get("webpage_url") or url,
        "formats": len(info.get("formats") or []),
    }


def _combine_inspect_license(report: dict) -> None:
    """Merge source-page rights and yt-dlp platform metadata for inspect output.

    Platform metadata stays primary for a player page; page-level rights evidence
    stays a secondary signal and is never dropped. If the page yielded no licence
    signal, the yt-dlp signal becomes visible at the top level instead of null.
    """
    probe = report.get("yt_dlp")
    if not isinstance(probe, dict) or probe.get("error"):
        return
    yt_signal = probe.get("license_signal")
    if not isinstance(yt_signal, dict) or not licensing._has_evidence(yt_signal):
        return
    if yt_signal.get("source") in (None, "", "none") and not (
        yt_signal.get("spdx") or yt_signal.get("label")
    ):
        return
    page_signals = [
        item for item in (report.get("license_signals") or []) if isinstance(item, dict)
    ]
    page_primary = report.get("license") if isinstance(report.get("license"), dict) else None
    if page_primary and licensing._has_evidence(page_primary):
        if not any(licensing._same_signal(page_primary, item) for item in page_signals):
            page_signals.insert(0, page_primary)

    if page_primary and licensing._has_evidence(page_primary) and page_primary.get("scope") == "media-level":
        primary = page_primary
        extras = licensing.merge_signals(yt_signal, page_signals)
    elif yt_signal.get("scope") == "platform-metadata":
        primary = yt_signal
        extras = licensing.merge_signals(yt_signal, page_signals)
    elif page_primary and licensing._has_evidence(page_primary):
        primary = page_primary
        extras = licensing.merge_signals(yt_signal, page_signals)
    else:
        primary = yt_signal
        extras = licensing.merge_signals(yt_signal, page_signals)

    for extra in probe.get("description_signals") or []:
        if not isinstance(extra, dict) or not licensing._has_evidence(extra):
            continue
        if any(
            (existing.get("label") or "") == (extra.get("label") or "")
            and existing.get("scope") == extra.get("scope")
            for existing in extras
            if isinstance(existing, dict)
        ):
            continue
        extras = licensing.merge_signals(extras, extra)

    report["license"] = primary
    report["license_signals"] = extras
    if primary.get("url") and not report.get("license_url"):
        report["license_url"] = primary.get("url")


def _merge_inspect_source_context(report: dict, context: Optional[dict]) -> None:
    """Record source-page/Commons provenance and page-level signals on an inspect report."""
    if not isinstance(report, dict) or not isinstance(context, dict):
        return
    page_url = context.get("page_url")
    if _is_http_url(str(page_url or "")):
        report["origin_page"] = str(page_url)
        if not report.get("license_checked_on"):
            report["license_checked_on"] = str(page_url)
    if context.get("page_title"):
        report["page_title"] = _one_line(context.get("page_title"), 200)
        if not report.get("title") or context.get("kind") == "commons":
            report["title"] = report["page_title"]
    if context.get("error"):
        report["source_page_error"] = _one_line(context.get("error"), 240)
    signals = [
        item
        for item in (context.get("signals") or [])
        if isinstance(item, dict) and licensing._has_evidence(item)
    ]
    primary = context.get("primary")
    if not (isinstance(primary, dict) and licensing._has_evidence(primary)):
        primary = signals[0] if signals else None
    existing_primary = report.get("license") if isinstance(report.get("license"), dict) else None
    if signals or primary:
        report["license_signals"] = licensing.merge_signals(
            report.get("license_signals"), signals, primary, existing_primary
        )
    if not (existing_primary and licensing._has_evidence(existing_primary)):
        if isinstance(primary, dict) and licensing._has_evidence(primary):
            report["license"] = primary
            if not report.get("license_url"):
                report["license_url"] = primary.get("url") or context.get("license_url")
    elif not report.get("license_url"):
        report["license_url"] = context.get("license_url") or existing_primary.get("url")


def inspect_urls(
    urls: list[str],
    probe_ytdlp: bool = True,
    render: bool = False,
    render_backend: Optional[str] = None,
) -> list[dict]:
    ytdlp = find_ytdlp(allow_install=False) if probe_ytdlp else None
    reports: list[dict] = []
    for url in urls:
        report: dict = {
            "url": url,
            "final_url": None,
            "title": None,
            "license_url": None,
            "license": None,
            "license_signals": [],
            "candidates": [],
            "yt_dlp": None,
            "error": None,
        }
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            report["error"] = "URL must start with http:// or https://"
            reports.append(report)
            continue
        if _is_login_or_challenge_url(url):
            report["error"] = (
                "URL looks like a login, sign-in, account or challenge page; skipped "
                "(Source Anything does not follow logins or bypass challenges)"
            )
            reports.append(report)
            continue
        commons_context = _commons_context_for_url(url)
        if _looks_direct(url):
            report["title"] = Path(parts.path).name
            report["final_url"] = url
            report["candidates"] = [
                {"url": url, "kind": "direct", "source": "url", "priority": 0, "extension": Path(parts.path).suffix.lower()}
            ]
        elif _looks_stream(url):
            report["title"] = Path(parts.path).name
            report["final_url"] = url
            report["candidates"] = [
                {"url": url, "kind": "stream", "source": "url", "priority": 0, "extension": Path(parts.path).suffix.lower()}
            ]
        elif render:
            try:
                rendered = browser_fetch.render_page(url, backend=render_backend)
                report["final_url"] = rendered.get("final_url") or url
                report["title"] = rendered.get("title")
                report["license_url"] = rendered.get("license_url")
                report["candidates"] = rendered.get("candidates") or []
                report["rendered"] = True
                report["render_backend"] = rendered.get("render_backend")
                candidates, skipped_login = _filter_login_candidates(report["candidates"])
                report["candidates"] = candidates
                if skipped_login:
                    report["skipped_candidates"] = [
                        {"url": value, "reason": "login/challenge URL skipped"} for value in skipped_login
                    ]
                if not report["candidates"]:
                    if skipped_login:
                        report["note"] = (
                            "Skipped login/challenge URL(s) (not followed): "
                            + ", ".join(skipped_login[:3])
                        )
                    else:
                        report["note"] = (
                            "Rendered page exposed no direct media, stream or player iframe "
                            "(the player may be DRM-protected or MSE-only); Source Anything does not bypass DRM."
                        )
                elif rendered.get("needs_render"):
                    report["note"] = (
                        "Rendered page still only exposes blob:/MediaSource playback "
                        "(possibly DRM-protected); Source Anything does not bypass DRM."
                    )
            except Exception as exc:  # noqa: BLE001
                _verbose_log("inspect render error", str(exc))
                report["error"] = _summarize_exception(exc, 400)
        else:
            try:
                final_url, html_text = embed.fetch_html(url)
                report["final_url"] = final_url
                extracted = embed.extract_embedded(html_text, final_url)
                report["title"] = extracted.get("title")
                report["license_url"] = extracted.get("license_url")
                report["license"] = extracted.get("license")
                report["license_signals"] = extracted.get("license_signals") or []
                candidates, skipped_login = _filter_login_candidates(extracted.get("candidates") or [])
                report["candidates"] = candidates
                if skipped_login:
                    report["skipped_candidates"] = [
                        {"url": value, "reason": "login/challenge URL skipped"} for value in skipped_login
                    ]
                kinds = {item.get("kind") for item in report["candidates"]}
                if extracted.get("needs_render"):
                    report["needs_render"] = True
                if not report["candidates"]:
                    if skipped_login:
                        report["note"] = (
                            "Skipped login/challenge URL(s) (not followed): "
                            + ", ".join(skipped_login[:3])
                        )
                    elif extracted.get("needs_render"):
                        report["note"] = (
                            "Player uses blob:/MediaSource (JavaScript-only); re-run with --render "
                            "(optional Playwright/Obscura) to capture media URLs."
                        )
                    else:
                        report["note"] = (
                            "No media found in the page HTML (the player may be JavaScript-only); "
                            "retry with --render (optional Playwright/Obscura) or check whether yt-dlp supports this URL."
                        )
                elif "direct" not in kinds and "stream" not in kinds and extracted.get("needs_render"):
                    report["note"] = (
                        "Static extraction only found player metadata; the page also uses blob:/MediaSource "
                        "playback, so --render may capture the actual media."
                    )
            except embed.NotHtmlError as exc:
                report["final_url"] = exc.final_url or url
                report["note"] = f"URL returned {exc.content_type or 'non-HTML'} content; treat it as a direct media URL."
            except Exception as exc:  # noqa: BLE001
                _verbose_log("inspect error", str(exc))
                report["error"] = _summarize_exception(exc, 300)
        if commons_context:
            had_error = report.get("error")
            _merge_inspect_source_context(report, commons_context)
            if had_error and (commons_context.get("signals") or commons_context.get("primary")):
                report["error"] = None
                report["note"] = (
                    f"HTML page extraction failed ({had_error}); Wikimedia Commons metadata "
                    "was fetched via the public API."
                )
        if ytdlp:
            report["yt_dlp"] = ytdlp_probe(ytdlp, url)
            _combine_inspect_license(report)
        reports.append(report)
    return reports


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def _render_codec_suffix(entry: dict) -> str:
    bits = [str(entry.get(key)) for key in ("video_codec", "audio_codec", "container") if entry.get(key)]
    suffix = f" — codecs: {'/'.join(bits)}" if bits else ""
    if entry.get("editor_ready") is False:
        suffix += f" — warning: {_one_line(entry.get('codec_note') or 'not H.264/AAC MP4')}"
    return suffix


def render_download_markdown(payload: dict) -> str:
    lines: list[str] = []
    downloads = payload.get("downloads") or []
    errors = payload.get("errors") or []
    if downloads:
        lines.append(f"Downloaded **{len(downloads)}** file(s) to `{payload.get('out_dir')}`.")
        lines.append("")
        for item in downloads:
            entry = item.get("entry") or {}
            lines.append(
                f"- `{item.get('path')}` — {_one_line(entry.get('title'))} — licence signal: "
                f"{_one_line(entry.get('license'))}{_secondary_license_suffix(entry)}{_render_codec_suffix(entry)}"
            )
            visual_line = _visual_summary_line(entry)
            if visual_line:
                lines.append(f"  {visual_line}")
        lines.append("")
        if payload.get("manifest"):
            lines.append(f"Provenance: `{payload['manifest']}` · Credits: `{payload.get('credits')}`")
            lines.append("")
    if errors:
        lines.append("### Errors")
        for error in errors:
            lines.append(f"- {error.get('url', '')} — {error.get('message', '')}".strip(" —"))
        lines.append("")
    lines.append("Source Anything records licence signals only; it grants no licence and is not legal advice. The user is responsible for how downloaded media is used.")
    return "\n".join(lines).rstrip()


def render_inspect_markdown(reports: list[dict]) -> str:
    lines: list[str] = []
    for report in reports:
        lines.append(f"## {report.get('title') or report.get('url')}")
        lines.append("")
        lines.append(f"- URL: {report.get('url')}")
        if report.get("final_url") and report.get("final_url") != report.get("url"):
            lines.append(f"- Final URL: {report['final_url']}")
        if report.get("rendered"):
            backend_name = report.get("render_backend") or "optional backend"
            lines.append(f"- Rendered: yes ({backend_name})")
        if report.get("origin_page") and report.get("origin_page") != report.get("url"):
            lines.append(f"- Origin page: {report['origin_page']}")
        if report.get("page_title"):
            lines.append(f"- Page title: {report['page_title']}")
        if report.get("source_page_error"):
            lines.append(f"- Source page metadata error: {report['source_page_error']}")
        if report.get("license_url"):
            lines.append(f"- Licence link detected: {report['license_url']}")
        primary = report.get("license")
        if isinstance(primary, dict):
            basis = primary.get("rights_basis")
            basis_suffix = (
                f"; applies to: {licensing.rights_basis_label(basis)}"
                if basis and basis != "unknown"
                else ""
            )
            lines.append(
                f"- Licence signal: {licensing.describe_signal(primary)} "
                f"(source: {primary.get('source') or 'unknown'}{basis_suffix})"
            )
            if primary.get("reason"):
                lines.append(f"  Evidence: {primary['reason']}")
            extras = licensing.merge_signals(report.get("license_signals"), primary)[1:]
            for extra in extras:
                extra_basis = extra.get("rights_basis")
                extra_text = (
                    f"  Also recorded: {licensing.describe_signal(extra)} "
                    f"(source: {extra.get('source') or 'unknown'}"
                )
                if extra_basis and extra_basis != "unknown":
                    extra_text += f"; applies to: {licensing.rights_basis_label(extra_basis)}"
                if extra.get("url"):
                    extra_text += f"; {extra['url']}"
                extra_text += ")"
                lines.append(extra_text)
                if extra.get("reason"):
                    lines.append(f"    Evidence: {extra['reason']}")
        if report.get("note"):
            lines.append(f"- Note: {report['note']}")
        if report.get("error"):
            lines.append(f"- Error: {report['error']}")
        skipped_candidates = report.get("skipped_candidates") or []
        if skipped_candidates:
            skipped_urls = [str(item.get("url") or "") for item in skipped_candidates if isinstance(item, dict)]
            lines.append(
                f"- Skipped login/challenge candidate(s): {len(skipped_urls)}"
                + (f" ({', '.join(skipped_urls[:3])})" if skipped_urls else "")
            )
        candidates = report.get("candidates") or []
        if candidates:
            lines.append(f"- Media candidates ({len(candidates)}):")
            for number, candidate in enumerate(candidates, 1):
                lines.append(
                    f"  {number}. [{candidate.get('kind')}] {candidate.get('url')} "
                    f"(source: {candidate.get('source')}, priority: {candidate.get('priority')})"
                )
        probe = report.get("yt_dlp")
        if probe:
            if probe.get("error"):
                lines.append(f"- yt-dlp: {probe['error']}")
            else:
                bits = [str(probe.get(key)) for key in ("title", "uploader", "duration", "extractor", "license") if probe.get(key)]
                yt_signal = probe.get("license_signal")
                if isinstance(yt_signal, dict) and (
                    yt_signal.get("spdx") or yt_signal.get("label") or yt_signal.get("source") not in (None, "none")
                ):
                    bits.append(f"signal: {licensing.describe_signal(yt_signal)}")
                lines.append(f"- yt-dlp metadata: {' · '.join(bits)}")
        lines.append("")
    lines.append("Source Anything records licence signals only; the user is responsible for verifying rights and complying with applicable terms and law.")
    return "\n".join(lines).rstrip()


def _format_signals(signals: list[dict], limit: int = 5) -> str:
    parts: list[str] = []
    for signal in signals[:limit]:
        if not isinstance(signal, dict):
            continue
        label = _one_line(signal.get("label") or signal.get("code") or "", 96)
        if not label:
            continue
        weight = signal.get("weight")
        if isinstance(weight, (int, float)):
            if weight > 0:
                parts.append(f"+ {label}")
            elif weight < 0:
                parts.append(f"- {label}")
            else:
                parts.append(label)
        else:
            parts.append(label)
    remaining = max(0, len(signals) - limit)
    text = " · ".join(parts)
    if remaining:
        text += f" · +{remaining} more"
    return text


def _format_deep_moments(deep: dict) -> str:
    if not isinstance(deep, dict) or not deep:
        return ""
    matches = deep.get("matches") or []
    if matches:
        parts: list[str] = []
        for match in matches[:3]:
            start_raw = match.get("start")
            end_raw = match.get("end")
            span = verify.format_timestamp(start_raw)
            if isinstance(end_raw, (int, float)) and isinstance(start_raw, (int, float)) and end_raw > start_raw:
                span += "–" + verify.format_timestamp(end_raw)
            text = _one_line(match.get("text") or "", 64)
            parts.append(f"{span} [{match.get('source')}] \"{text}\"")
        return " · ".join(parts)
    status = deep.get("status")
    if status == "no_data":
        return "none (no chapters or subtitles found)"
    if status == "error":
        return "unavailable (" + _one_line(deep.get("error") or "deep check failed", 64) + ")"
    return ""


def _verification_focus(verification: dict) -> list[str]:
    intent = (verification or {}).get("intent") or {}
    focus: list[str] = []
    kind = intent.get("kind")
    if kind == "event":
        focus.append("event/news request")
    elif kind == "generic":
        focus.append("generic footage request")
    if intent.get("domain") == "product_tech":
        focus.append("product/tech request")
    if intent.get("soft_tokens"):
        focus.append("soft terms: " + ", ".join(str(term) for term in intent["soft_tokens"]))
    if intent.get("date_tokens"):
        focus.append("date terms: " + ", ".join(str(term) for term in intent["date_tokens"]))
    if intent.get("years"):
        focus.append("year " + ", ".join(str(year) for year in intent["years"]))
    if intent.get("seasons"):
        focus.append("season " + ", ".join(intent["seasons"]))
    if intent.get("season_numbers"):
        focus.append("season #" + ", ".join(str(number) for number in intent["season_numbers"]))
    if intent.get("numbers"):
        focus.append("number " + ", ".join(intent["numbers"]))
    if intent.get("women_required"):
        focus.append("women's")
    if intent.get("exclude_women"):
        focus.append("not women's")
    for term in intent.get("exclusions") or []:
        focus.append(f"excluding '{term}'")
    if intent.get("sport_codes"):
        focus.append("sport: " + ", ".join(code.replace("_", " ") for code in intent["sport_codes"]))
    if intent.get("shots"):
        focus.append("shots (short clips)")
    return focus


def render_find_markdown(payload: dict) -> str:
    lines: list[str] = []
    heading = f"## Source Anything — {payload['subject']}"
    if payload.get("pack"):
        heading += f" · pack: {payload['pack']}"
    lines.append(heading)
    lines.append("")
    angles = payload.get("angles") or []
    youtube_searched = payload.get("youtube_searched")
    if youtube_searched is None:  # payloads built by hand or by older versions
        youtube_searched = bool(angles)
    total_youtube = sum(len(angle.get("candidates") or []) for angle in angles)
    open_payload = payload.get("open") or {}
    open_results = open_payload.get("results") or []
    summary_parts: list[str] = []
    if youtube_searched:
        summary_parts.append(f"**{total_youtube}** YouTube candidates")
    if open_payload:
        summary_parts.append(f"**{len(open_results)}** open-source candidates")
    research_payload = payload.get("research")
    if research_payload:
        summary_parts.append(f"**{len(research_payload.get('candidates') or [])}** research candidates")
    if summary_parts:
        lines.append("Found " + " and ".join(summary_parts) + ".")
    else:
        lines.append("No search source completed; see Notes and errors below.")
    lines.append("")
    verification = payload.get("verification") or {}
    focus = _verification_focus(verification)
    if focus:
        lines.append("Verification focus: " + " · ".join(focus) + ".")
        if verification.get("deep"):
            lines.append("Deep check: chapters and captions inspected for finalists (metadata only).")
        lines.append("")
    elif verification.get("deep"):
        lines.append("Deep check: chapters and captions inspected for finalists (metadata only).")
        lines.append("")
    if youtube_searched:
        for angle in angles:
            candidates = angle.get("candidates") or []
            label = angle.get("name") or "general"
            lines.append(f"### {'Top results' if label == 'general' else 'Shot type: ' + label} ({len(candidates)})")
            lines.append("")
            for number, candidate in enumerate(candidates, 1):
                quality = candidate.get("quality") if isinstance(candidate.get("quality"), dict) else {}
                resolution = quality.get("resolution") if isinstance(quality.get("resolution"), dict) else {}
                meta = [
                    candidate.get("channel") or "unknown channel",
                    human_duration(candidate.get("duration")),
                    f"{human_count(candidate.get('views'))} views",
                ]
                if resolution.get("label"):
                    source = resolution.get("source")
                    res_text = str(resolution["label"])
                    if source and source not in ("unavailable",):
                        res_text += f" ({source})"
                    meta.append(f"resolution {res_text}")
                elif quality:
                    reason = resolution.get("reason")
                    if reason and "failed" in str(reason):
                        meta.append(f"resolution unknown ({_one_line(reason, 72)})")
                    else:
                        meta.append("resolution unknown")
                confidence = candidate.get("confidence")
                if isinstance(confidence, (int, float)):
                    meta.append(f"confidence {confidence:.2f}")
                lines.append(f"{number}. {_one_line(candidate.get('title'))} — {' · '.join(meta)}")
                signal_line = _format_signals(candidate.get("signals") or [])
                if signal_line:
                    lines.append(f"   signals: {signal_line}")
                flags = quality.get("flags") or []
                if flags:
                    lines.append(
                        "   quality flags: " + ", ".join(str(flag) for flag in flags)
                        + " — check frames before use"
                    )
                auto = candidate.get("auto_download") if isinstance(candidate.get("auto_download"), dict) else None
                if auto and auto.get("eligible") is False:
                    reasons = "; ".join(str(reason) for reason in (auto.get("reasons") or []))
                    lines.append(f"   auto-download: skipped ({reasons})")
                elif auto and auto.get("notes"):
                    lines.append("   auto-download note: " + "; ".join(str(note) for note in auto["notes"]))
                lines.append(f"   {candidate.get('url')}")
                skipped_for_download = candidate.get("download_skipped")
                if isinstance(skipped_for_download, dict):
                    lines.append(
                        f"   download skipped: {skipped_for_download.get('message') or skipped_for_download.get('reason')}"
                    )
                moment_line = _format_deep_moments(candidate.get("deep") or {})
                if moment_line:
                    lines.append(f"   moments: {moment_line}")
            if not candidates:
                lines.append("_No candidates._")
            lines.append("")
    if research_payload:
        lines.append(research.render_markdown(research_payload, heading_level=3, include_errors=False, compact=True))
        lines.append("")
    if open_results:
        lines.append("### Open sources")
        lines.append("")
        source_names = {
            "wikimedia": "Wikimedia Commons",
            "openverse": "Openverse",
            "archive": "Internet Archive",
            "nasa": "NASA Image and Video Library",
            "pexels": "Pexels (stock, optional key)",
            "pixabay": "Pixabay (stock, optional key)",
            "unsplash": "Unsplash (stock, optional key)",
        }
        for source in ("wikimedia", "openverse", "archive", "nasa") + STOCK_SOURCES:
            group = [item for item in open_results if item.get("source") == source]
            if not group:
                continue
            lines.append(f"**{source_names[source]}** ({len(group)})")
            for number, item in enumerate(group, 1):
                meta = [item.get("kind") or "media", item.get("license") or "unknown"]
                tier = item.get("license_tier")
                if tier:
                    meta.append(f"{tier} tier")
                width, height = item.get("width"), item.get("height")
                if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width and height:
                    meta.append(f"{int(width)}x{int(height)}")
                elif isinstance(height, (int, float)) and height:
                    meta.append(f"{int(height)}p")
                if isinstance(item.get("duration"), (int, float)):
                    meta.append(human_duration(item.get("duration")))
                if item.get("author"):
                    meta.append(_one_line(item["author"], 60))
                lines.append(f"{number}. {_one_line(item.get('title'))} — {' · '.join(meta)}")
                lines.append(f"   {item.get('page_url')}")
                if item.get("rank_reason"):
                    lines.append(f"   rank: {_one_line(item.get('rank_reason'), 240)}")
                if item.get("downloadable") is False:
                    lines.append("   auto-download: skipped (no usable media; open the page or pass a direct file URL)")
                if item.get("download_note"):
                    lines.append(f"   auto-download note: {_one_line(item.get('download_note'), 200)}")
                if isinstance(item.get("download_skipped"), dict):
                    lines.append(
                        f"   download skipped: {_one_line(item['download_skipped'].get('message') or item['download_skipped'].get('reason'), 240)}"
                    )
            lines.append("")
    skip_records = payload.get("download_skips") or []
    if skip_records:
        lines.append(f"### Auto-download skips ({len(skip_records)})")
        lines.append("")
        for skip in skip_records:
            bits = [f"[{skip.get('angle') or 'general'}]", _one_line(skip.get("title") or "Untitled")]
            confidence = skip.get("confidence")
            if isinstance(confidence, (int, float)):
                bits.append(f"confidence {confidence:.2f}")
            if skip.get("height"):
                bits.append(f"height {skip.get('height')}p")
            if skip.get("flags"):
                bits.append("flags: " + ", ".join(str(flag) for flag in skip["flags"]))
            if skip.get("projected_bytes"):
                bits.append(f"projected {human_bytes(skip.get('projected_bytes'))}")
            reasons = "; ".join(str(reason) for reason in (skip.get("reasons") or []))
            lines.append(f"- {' · '.join(bits)} — {reasons}")
            if skip.get("url"):
                lines.append(f"  {skip['url']}")
    stock = payload.get("stock")
    if isinstance(stock, dict) and stock.get("prompt"):
        lines.append("### Stock lane (lane 3)")
        lines.append("")
        lines.append(stock.get("note") or "")
        lines.append("")
        lines.append(f"Prompt: {stock['prompt']}")
        lines.append("")
    plan = payload.get("plan") or []
    if payload.get("dry_run"):
        lines.append(f"### Dry run — projected downloads ({len(plan)})")
        lines.append("")
        if plan:
            for item in plan:
                projected = item.get("projected_bytes")
                size_text = (
                    f"projected {human_bytes(projected)}"
                    if isinstance(projected, (int, float))
                    else "size unknown"
                )
                bits = [
                    f"[{item.get('angle') or 'general'}]",
                    _one_line(item.get("title") or "Untitled"),
                    size_text,
                ]
                if item.get("estimated_size_source"):
                    bits.append(f"estimate: {item.get('estimated_size_source')}")
                if item.get("pick_reason"):
                    bits.append(f"picked: {_one_line(item.get('pick_reason'), 200)}")
                lines.append(f"- {' · '.join(bits)}")
                if item.get("url"):
                    lines.append(f"  {item['url']}")
        else:
            lines.append("_No auto-download selections planned._")
        budget = payload.get("budget") or {}
        total_mb = budget.get("total_mb")
        total_text = (
            "unlimited" if not total_mb else f"{total_mb} MB budget"
        )
        lines.append("")
        lines.append(
            f"Projected total: {human_bytes(payload.get('projected_total_bytes') or 0)} ({total_text}; "
            f"nothing was downloaded and no files were written)."
        )
        lines.append("")
    budget = payload.get("budget") or {}
    if isinstance(budget, dict) and budget.get("skips") and not payload.get("dry_run"):
        lines.append(
            f"Budget: used {human_bytes(budget.get('used_bytes') or 0)} of "
            f"{budget.get('total_mb')} MB; {len(budget.get('skips') or [])} candidate(s) skipped (see download_skips)."
        )
        lines.append("")
    downloads = payload.get("downloads") or []
    download_summary = payload.get("download_summary") or {}
    if download_summary:
        requested = download_summary.get("requested") or {}
        split_bits = [
            f"YouTube {int(download_summary.get('youtube') or 0)}",
            f"open {int(download_summary.get('open') or 0)}",
            f"research {int(download_summary.get('research') or 0)}",
        ]
        lines.append(
            f"Download split: {' · '.join(split_bits)} (total {int(download_summary.get('total') or 0)}; "
            f"requested: --download {int(requested.get('youtube_per_angle') or 0)} per angle, "
            f"--download-open {int(requested.get('open') or 0)}, "
            f"--download-research {int(requested.get('research') or 0)})"
        )
        lines.append("")
    if downloads:
        lines.append(f"### Downloaded ({len(downloads)}) → {payload.get('out_dir')}")
        lines.append("")
        for item in downloads:
            entry = item.get("entry") or {}
            pick_reason = item.get("pick_reason") or entry.get("open_pick_reason")
            picked = f" — picked: {_one_line(pick_reason, 200)}" if pick_reason else ""
            lines.append(
                f"- `{item.get('path')}` — [{item.get('angle')}] {_one_line(entry.get('title'))}"
                f"{_render_codec_suffix(entry)}{picked}"
            )
            visual_line = _visual_summary_line(entry)
            if visual_line:
                lines.append(f"  {visual_line}")
        if payload.get("manifest"):
            lines.append("")
            lines.append(f"Provenance: `{payload['manifest']}` · Credits: `{payload.get('credits')}`")
        lines.append("")
    all_errors = list(payload.get("errors") or []) + list(payload.get("download_errors") or [])
    if all_errors:
        lines.append("### Notes and errors")
        for error in all_errors:
            prefix = error.get("source") or "error"
            if error.get("angle"):
                prefix += f"/{error['angle']}"
            lines.append(f"- {prefix}: {error.get('message')}")
        lines.append("")
    lines.append("Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.")
    return "\n".join(lines).rstrip()


# --------------------------------------------------------------------------
# CLI commands
# --------------------------------------------------------------------------

def _render_interrupted_markdown(title: str, state: dict) -> str:
    signal_name = state.get("signal_name") or "interrupt"
    lines = [f"## {title} — {signal_name}", ""]
    downloads = state.get("downloads") or []
    lines.append(f"Completed downloads before interrupt: {len(downloads)}")
    for item in downloads:
        entry = item.get("entry") or {}
        lines.append(f"- `{item.get('path')}` — {_one_line(entry.get('title') or entry.get('file') or 'untitled', 120)}")
    active = state.get("interrupted_download") or state.get("active_download")
    if isinstance(active, dict) and active.get("url"):
        lines.append(f"Interrupted while downloading: {active.get('url')}")
    cleaned = state.get("partial_files_cleaned") or []
    if cleaned:
        lines.append("Removed partial files: " + ", ".join(str(name) for name in cleaned))
    if state.get("manifest"):
        lines.append(f"Provenance so far: `{state['manifest']}`")
    errors = state.get("download_errors") or []
    if errors:
        lines.append("")
        lines.append("Errors recorded before interrupt:")
        for error in errors[:10]:
            lines.append(f"- {error.get('source') or 'error'}: {_one_line(error.get('message'), 240)}")
    lines.append("")
    lines.append(
        "Completed files are already in sources.json/CREDITS.md; partial files were removed. "
        "Re-run the command to continue."
    )
    return "\n".join(lines)


def _read_state_file(path: Path) -> dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _write_state_file(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - state reporting must never mask the interrupt
        pass


def cmd_find(args: argparse.Namespace) -> int:
    try:
        payload = run_find(
            " ".join(args.subject),
            pack=args.pack,
            angles_arg=args.angles,
            shots=args.shots,
            kind=args.kind,
            sources=args.sources,
            per_angle=args.per_angle,
            open_limit=args.open_limit,
            download_n=args.download,
            download_open_n=args.download_open,
            max_duration=args.max_duration,
            out_dir=args.out,
            max_height=args.max_height,
            max_mb=args.max_mb,
            min_confidence=getattr(args, "min_confidence", None),
            min_height=getattr(args, "min_height", verify.AUTO_MIN_HEIGHT),
            allow_install=not args.no_install,
            transcode=getattr(args, "transcode", None),
            deep=bool(getattr(args, "deep", False)),
            user_words=getattr(args, "words", None),
            research_enabled=bool(getattr(args, "research", False)),
            research_limit=getattr(args, "research_limit", 12),
            download_research_n=getattr(args, "download_research", 0),
            project_name=getattr(args, "project_name", None),
            download_commentary=bool(getattr(args, "download_commentary", False)),
            allow_conditional=bool(getattr(args, "allow_conditional", False)),
            allow_probable_official_downloads=bool(getattr(args, "allow_probable_official_downloads", False)),
            entity_override=getattr(args, "entity_override", None),
            probe_probable_official=bool(getattr(args, "probe_probable_official", False)),
            archive=bool(getattr(args, "archive", False)),
            total_mb=getattr(args, "total_mb", FIND_DEFAULT_TOTAL_MB),
            dry_run=bool(getattr(args, "dry_run", False)),
            contact_sheet=bool(getattr(args, "contact_sheet", True)),
        )
    except KeyboardInterrupt as exc:
        signum = getattr(exc, "signum", None)
        if not isinstance(signum, int):
            signum = int(getattr(signal, "SIGINT", 2))
        raw_subject = " ".join(getattr(args, "subject", []) or [])
        subject_clean, _auto_shots = split_best_shots_subject(raw_subject)
        target_dir = _resolve_find_out_dir(subject_clean, getattr(args, "out", None))
        state_path = target_dir / "find-state.json"
        state = _read_state_file(state_path)
        dry_run_requested = bool(getattr(args, "dry_run", False))
        cleaned: list[str] = []
        if not dry_run_requested:
            drained_parts = _drain_cleaned_partials()
            stale_parts = _cleanup_stale_parts(target_dir) if target_dir.exists() else []
            cleaned = sorted(set(drained_parts) | set(stale_parts))
        previous_active = state.get("active_download")
        if isinstance(previous_active, dict) and previous_active.get("url"):
            state["interrupted_download"] = previous_active
        state.update(
            {
                "version": state.get("version") or VERSION,
                "state": "interrupted",
                "interrupted": True,
                "signal": signum,
                "signal_name": _signal_name(signum),
                "interrupted_at": utc_now(),
                "subject": state.get("subject") or subject_clean,
                "out_dir": state.get("out_dir") or str(target_dir),
                "active_download": None,
                "partial_files_cleaned": sorted(set(list(state.get("partial_files_cleaned") or []) + cleaned)),
            }
        )
        state.setdefault("downloads", [])
        state.setdefault("download_errors", [])
        state.setdefault("download_skips", [])
        state.setdefault("download_notes", [])
        if not dry_run_requested and (state_path.exists() or cleaned or state.get("downloads")):
            _write_state_file(state_path, state)
        if getattr(args, "json", False):
            print_json(state)
        else:
            print(_render_interrupted_markdown("Find interrupted", state))
        eprint(
            f"[sa] find interrupted by {state['signal_name']}; "
            f"{len(state.get('downloads') or [])} completed download(s) kept"
            + (f"; removed {len(cleaned)} partial file(s)" if cleaned else "")
            + f"; partial state: {state_path}"
        )
        return 128 + signum
    except ValueError as exc:
        eprint(f"[sa] {_summarize_exception(exc, 400)}")
        return 2
    except Exception as exc:  # noqa: BLE001
        _verbose_log("find traceback", traceback.format_exc())
        eprint(f"[sa] find failed: {_summarize_exception(exc, 400)}")
        return 1
    if args.json:
        print_json(payload)
    else:
        print(render_find_markdown(payload))
    return 0


def cmd_research(args: argparse.Namespace) -> int:
    subject = " ".join(args.subject).strip()
    if not subject:
        eprint("[sa] research subject must not be empty")
        return 2
    try:
        research_kwargs: dict = {"limit": args.limit}
        entity_override = getattr(args, "entity_override", None)
        if entity_override:
            research_kwargs["entity_override"] = entity_override
        if bool(getattr(args, "probe_probable_official", False)):
            research_kwargs["probe_probable_official"] = True
        if bool(getattr(args, "allow_probable_official_downloads", False)):
            research_kwargs["allow_probable_official_downloads"] = True
        payload = research.research(subject, **research_kwargs)
    except ValueError as exc:
        eprint(f"[sa] {_summarize_exception(exc, 400)}")
        return 2
    except Exception as exc:  # noqa: BLE001
        _verbose_log("research traceback", traceback.format_exc())
        eprint(f"[sa] research failed: {_summarize_exception(exc, 400)}")
        return 1
    if args.json:
        print_json(payload)
    else:
        print(research.render_markdown(payload))
    if payload.get("errors") and not payload.get("candidates") and not payload.get("sources"):
        return 1
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    target_dir = Path(args.out).expanduser().resolve()
    all_records: list[dict] = []
    errors: list[dict] = []
    payload: dict = {
        "downloads": all_records,
        "errors": errors,
        "out_dir": str(target_dir),
    }
    angle_label = getattr(args, "angle", None)
    shot_label = getattr(args, "shot", None)
    explicit_project = _one_line(getattr(args, "project_name", None), 120)
    project_value: Optional[str] = explicit_project or None
    replace_project = bool(explicit_project)
    max_duration = getattr(args, "max_duration", DOWNLOAD_DEFAULT_MAX_DURATION)
    manifest_failed = False
    manifest_error_recorded = False
    download_state_path = target_dir / "download-state.json"
    _drain_cleaned_partials()

    def write_download_state(state_name: str = "running", **extra: Any) -> None:
        if state_name == "completed" and not all_records and not download_state_path.exists():
            return
        snapshot = dict(payload)
        snapshot.update(
            {
                "state": state_name,
                "interrupted": state_name == "interrupted",
                "updated_at": utc_now(),
            }
        )
        snapshot.update(extra)
        _write_state_file(download_state_path, snapshot)

    try:
        for url in args.urls:
            eprint(f"[sa] downloading {url} ...")
            try:
                records = download_any(
                    url,
                    target_dir,
                    embedded=args.embedded,
                    section=args.section,
                    max_height=args.max_height,
                    max_mb=args.max_mb,
                    max_duration=max_duration,
                    limit=args.limit,
                    allow_install=not args.no_install,
                    transcode=getattr(args, "transcode", None),
                    render=bool(getattr(args, "render", False)),
                    render_backend=getattr(args, "render_backend", None),
                    source_page=getattr(args, "source_page", None),
                    angle=angle_label,
                    shot=shot_label,
                )
            except Exception as exc:  # noqa: BLE001
                message = _summarize_exception(exc, 500)
                errors.append({"url": url, "message": message})
                eprint(f"[sa] failed: {message}")
                _verbose_log("download error", str(exc))
                continue
            for record in records:
                entry = record.get("entry")
                if not isinstance(entry, dict):
                    entry = {}
                    record["entry"] = entry
                entry.setdefault("angle", angle_label)
                entry.setdefault("shot", shot_label)
                _attach_visual_evidence(
                    record, target_dir, enabled=bool(getattr(args, "contact_sheet", True))
                )
                all_records.append(record)
                eprint(f"[sa] saved {record['path']}")
                if project_value is None:
                    project_value = _default_project_name(entry)
                try:
                    manifest_path, credits_path = write_manifest(
                        target_dir, [entry], project=project_value, replace_project=replace_project
                    )
                except Exception as exc:  # noqa: BLE001
                    manifest_failed = True
                    if not manifest_error_recorded:
                        manifest_error_recorded = True
                        errors.append(
                            {
                                "url": url,
                                "message": (
                                    f"files were downloaded to {target_dir}, but writing sources.json/CREDITS.md failed: "
                                    f"{_summarize_exception(exc, 300)}"
                                ),
                            }
                        )
                else:
                    payload["manifest"] = str(manifest_path)
                    payload["credits"] = str(credits_path)
                    payload["out_dir"] = str(manifest_path.parent)
                    write_download_state("running")
    except KeyboardInterrupt as exc:
        signum = getattr(exc, "signum", None)
        if not isinstance(signum, int):
            signum = int(getattr(signal, "SIGINT", 2))
        drained_parts = _drain_cleaned_partials()
        cleaned = sorted(set(drained_parts) | set(_cleanup_stale_parts(target_dir)))
        state = _read_state_file(download_state_path)
        state.update(
            {
                "state": "interrupted",
                "interrupted": True,
                "signal": signum,
                "signal_name": _signal_name(signum),
                "interrupted_at": utc_now(),
                "out_dir": str(target_dir),
                "partial_files_cleaned": sorted(set(list(state.get("partial_files_cleaned") or []) + cleaned)),
            }
        )
        state.setdefault("downloads", [r for r in all_records])
        state.setdefault("errors", list(errors))
        state["downloads"] = [r for r in all_records]
        state["errors"] = list(errors)
        _write_state_file(download_state_path, state)
        if getattr(args, "json", False):
            print_json(state)
        else:
            print(_render_interrupted_markdown("Download interrupted", state))
        eprint(
            f"[sa] download interrupted by {state['signal_name']}; "
            f"{len(all_records)} completed download(s) kept"
            + (f"; removed {len(cleaned)} partial file(s)" if cleaned else "")
            + f"; partial state: {download_state_path}"
        )
        return 128 + signum
    write_download_state("completed")
    if args.json:
        print_json(payload)
    else:
        print(render_download_markdown(payload))
    return 0 if (all_records and not manifest_failed) else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    reports = inspect_urls(
        args.urls,
        render=bool(getattr(args, "render", False)),
        render_backend=getattr(args, "render_backend", None),
    )
    if args.json:
        print_json({"pages": reports})
    else:
        print(render_inspect_markdown(reports))
    if reports and all(report.get("error") for report in reports):
        return 1
    return 0


def _discover_handoff_candidates(payload: dict, max_n: int) -> list[dict]:
    """Pick top-ranked, availability-checked video candidates for one-command handoff."""
    if max_n <= 0:
        return []
    eligible: list[tuple[int, int, dict]] = []
    for index, candidate in enumerate(payload.get("candidates") or []):
        if not isinstance(candidate, dict) or not candidate.get("downloadable", True):
            continue
        if str(candidate.get("media_kind") or "").lower() != "video":
            continue
        kind = str(candidate.get("kind") or "").lower()
        validation = candidate.get("validation") if isinstance(candidate.get("validation"), dict) else {}
        availability = str(candidate.get("availability") or validation.get("status") or "").lower()
        if availability in ("blocked", "login_gated", "invalid", "not_found", "error"):
            continue
        if validation and validation.get("ok") is False:
            continue
        if kind in ("direct", "stream"):
            tier = 0 if validation.get("ok") else 1
        elif kind in ("iframe", "embed"):
            tier = 2
        else:
            continue
        eligible.append((tier, index, candidate))
    eligible.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in eligible[:max_n]]


def _run_discover_handoff(
    payload: dict,
    *,
    preview_n: int,
    download_n: int,
    out_dir: Optional[str],
    query: str,
) -> dict:
    """Preview/download top discovered video candidates in one command."""
    max_n = max(preview_n, download_n)
    selected = _discover_handoff_candidates(payload, max_n)
    base_dir = Path(out_dir).expanduser().resolve() if out_dir else (Path.cwd() / "discover-out").resolve()
    handoff: dict = {
        "out_dir": str(base_dir),
        "selected": [
            {
                "url": c.get("url"),
                "title": c.get("title"),
                "kind": c.get("kind"),
                "media_kind": c.get("media_kind"),
                "availability": c.get("availability"),
                "validation": c.get("validation"),
            }
            for c in selected
        ],
        "preview_dir": None,
        "previews": [],
        "download_dir": None,
        "downloads": [],
        "errors": [],
    }
    if preview_n > 0:
        preview_dir = base_dir / "previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        handoff["preview_dir"] = str(preview_dir)
        ffmpeg = find_ffmpeg()
        ffprobe = find_ffprobe()
        for candidate in selected[:preview_n]:
            url = str(candidate.get("url") or "")
            eprint(f"[sa] discover handoff: previewing {url} ...")
            result = _preview_target(
                url,
                preview_dir,
                samples=visual.DEFAULT_SAMPLES,
                columns=visual.DEFAULT_COLUMNS,
                frame_width=visual.DEFAULT_FRAME_WIDTH,
                start=None,
                end=None,
                thumbnail_only=False,
                allow_install=True,
                ytdlp=None,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                timeout=90,
            )
            result["candidate"] = {
                "url": url,
                "title": candidate.get("title"),
                "kind": candidate.get("kind"),
            }
            handoff["previews"].append(result)
            if result.get("error"):
                handoff["errors"].append(
                    {"stage": "preview", "url": url, "message": str(result.get("error"))}
                )
    if download_n > 0:
        download_dir = base_dir / "downloads"
        download_dir.mkdir(parents=True, exist_ok=True)
        handoff["download_dir"] = str(download_dir)
        project_name = _one_line(query, 120) or "discover"
        for candidate in selected[:download_n]:
            url = str(candidate.get("url") or "")
            eprint(f"[sa] discover handoff: downloading {url} ...")
            origin_page = candidate.get("page_url") if _is_http_url(str(candidate.get("page_url") or "")) else None
            try:
                records = download_any(
                    url,
                    download_dir,
                    embedded=False,
                    max_height=DEFAULT_MAX_HEIGHT,
                    max_mb=DEFAULT_MAX_MB,
                    max_duration=0,
                    limit=1,
                    allow_install=True,
                    timeout=900,
                    title=candidate.get("title"),
                    origin_page=origin_page,
                    page_title=candidate.get("page_title"),
                    angle="discover",
                )
            except Exception as exc:  # noqa: BLE001
                handoff["errors"].append(
                    {"stage": "download", "url": url, "message": _summarize_exception(exc, 380)}
                )
                continue
            for record in records:
                entry = record.get("entry") if isinstance(record.get("entry"), dict) else {}
                entry.setdefault("angle", "discover")
                entry.setdefault("shot", None)
                _attach_visual_evidence(record, download_dir, enabled=True)
                try:
                    manifest_path, credits_path = write_manifest(
                        download_dir, [entry], project=project_name
                    )
                    handoff["manifest"] = str(manifest_path)
                    handoff["credits"] = str(credits_path)
                except Exception as exc:  # noqa: BLE001
                    handoff["errors"].append(
                        {"stage": "manifest", "url": url, "message": _summarize_exception(exc, 300)}
                    )
                handoff["downloads"].append(
                    {
                        "url": url,
                        "candidate_title": candidate.get("title"),
                        "path": record.get("path"),
                        "entry": entry,
                    }
                )
    return handoff


def cmd_discover(args: argparse.Namespace) -> int:
    query = " ".join(getattr(args, "query", []) or []).strip()
    seed_entries: list[dict] = []
    input_errors: list[dict] = []
    for url in getattr(args, "url", None) or []:
        clean = str(url).strip()
        if not clean:
            continue
        if not _is_http_url(clean):
            input_errors.append({"source": "url", "url": clean, "message": "URL must start with http:// or https://"})
            continue
        seed_entries.append({"url": clean, "source": "url"})
    url_files = getattr(args, "url_file", None) or []
    if url_files:
        file_entries, file_errors = discover.load_urls_from_files(url_files, stdin=sys.stdin)
        seed_entries.extend(file_entries)
        input_errors.extend(file_errors)
    if not query and not seed_entries:
        eprint(
            "[sa] discover needs a query with a configured search provider (SearXNG/Brave/Tavily/Google CSE/Bing/Mojeek/Marginalia/Common Crawl/GDELT), "
            "or seed URLs via --url/--url-file from your agent's own web search."
        )
        for error in input_errors:
            eprint(f"[sa] {error.get('url') or error.get('source')}: {error.get('message')}")
        return 2
    limit = int(getattr(args, "limit", discover.DEFAULT_SEARCH_LIMIT))
    queries = int(getattr(args, "queries", discover.DEFAULT_QUERIES))
    max_pages = int(getattr(args, "max_pages", discover.DEFAULT_MAX_PAGES))
    depth = int(getattr(args, "depth", discover.DEFAULT_DEPTH))
    timeout = float(getattr(args, "timeout", discover.DEFAULT_TIMEOUT))
    delay = float(getattr(args, "delay", discover.DEFAULT_DELAY))
    if not 1 <= limit <= discover.MAX_SEARCH_LIMIT:
        eprint(f"[sa] --limit must be between 1 and {discover.MAX_SEARCH_LIMIT}")
        return 2
    if not 1 <= queries <= discover.MAX_QUERIES:
        eprint(f"[sa] --queries must be between 1 and {discover.MAX_QUERIES}")
        return 2
    if not 1 <= max_pages <= discover.MAX_PAGES_LIMIT:
        eprint(f"[sa] --max-pages must be between 1 and {discover.MAX_PAGES_LIMIT}")
        return 2
    if not 0 <= depth <= discover.MAX_DEPTH:
        eprint(f"[sa] --depth must be between 0 and {discover.MAX_DEPTH}")
        return 2
    if timeout <= 0:
        eprint("[sa] --timeout must be positive")
        return 2
    if delay < 0:
        eprint("[sa] --delay must be zero or positive")
        return 2
    preview_n = int(getattr(args, "preview", 0) or 0)
    handoff_download_n = int(getattr(args, "download", 0) or 0)
    if not 0 <= preview_n <= 10 or not 0 <= handoff_download_n <= 10:
        eprint("[sa] --preview and --download must be between 0 and 10")
        return 2
    use_provider = not bool(getattr(args, "no_provider", False))
    aggressive = bool(getattr(args, "aggressive", False))
    config = discover.provider_config() if use_provider else None
    if use_provider and query and not seed_entries and not config and not aggressive:
        provider_lines = "\n".join(
            f"  - {name}: {', '.join(env_names)}"
            for name, env_names in discover.SEARCH_PROVIDER_ENV.items()
            if name != "aggressive"
        )
        aggressive_hint = ", ".join(discover.SEARCH_PROVIDER_ENV["aggressive"])
        eprint(
            "[sa] No search provider configured and no seed URLs supplied. Use your agent's own web search "
            "and pass result URLs with --url or --url-file, or set one of these in the environment or project .env:\n"
            + provider_lines
            + f"\n  - aggressive HTML fallback: {aggressive_hint} (never auto-enabled; terms risk is the user's)"
            + "\nOr run `sa.py doctor --check-search` to see configured/unconfigured providers."
        )
        return 2
    if not use_provider and not seed_entries:
        eprint("[sa] --no-provider requires seed URLs via --url or --url-file")
        return 2
    eprint(f"[sa] discovering via open web{f' for {query!r}' if query else ''} ...")
    payload = discover.discover_web(
        query,
        seed_entries=seed_entries,
        provider=config,
        use_provider=use_provider,
        search_limit=limit,
        queries=queries,
        max_pages=max_pages,
        depth=depth,
        same_site_only=bool(getattr(args, "same_site", False)),
        timeout=timeout,
        delay=delay,
        render=bool(getattr(args, "render", False)),
        render_backend=getattr(args, "render_backend", None),
        kind=str(getattr(args, "kind", "all") or "all"),
        sites=list(getattr(args, "site", None) or []),
        filetypes=list(getattr(args, "filetype", None) or []),
        after=getattr(args, "after", None),
        before=getattr(args, "before", None),
        lang=getattr(args, "lang", None),
        aggressive=aggressive,
    )
    if input_errors:
        payload.setdefault("errors", []).extend(input_errors)
    if preview_n > 0 or handoff_download_n > 0:
        payload["handoff"] = _run_discover_handoff(
            payload,
            preview_n=preview_n,
            download_n=handoff_download_n,
            out_dir=getattr(args, "out", None),
            query=query,
        )
    if args.json:
        print_json(payload)
    else:
        print(discover.render_markdown(payload))
    if not payload.get("pages") and not payload.get("candidates") and (payload.get("errors") or not payload.get("seeds")):
        return 1
    return 0


PREVIEW_SEGMENT_CANDIDATE_FRAMES = 3


def _shifted_preview_window(start: float, clip_len: float, span_start: float, span_end: float) -> float:
    """Shift a failed segment's window within the requested range for one retry."""
    latest = max(span_start, span_end - clip_len)
    shift = max(0.2, min(0.75, clip_len * 0.5))
    candidate = start + shift
    if candidate > latest:
        candidate = start - shift
    candidate = max(span_start, min(latest, candidate))
    if abs(candidate - start) < 0.01:
        candidate = start - shift if start + shift > latest else start + shift
        candidate = max(span_start, min(latest, candidate))
    return candidate


def _download_preview_clip_segments(
    ytdlp: str,
    url: str,
    duration: Optional[float],
    work_dir: Path,
    *,
    range_start: Optional[float],
    range_end: Optional[float],
    samples: int,
    ffmpeg: Optional[str],
    timeout: int = 75,
) -> tuple[list[dict], list[str]]:
    """Download bounded low-resolution preview segments for real frame sampling.

    Each segment requests several candidate frames (``PREVIEW_SEGMENT_CANDIDATE_FRAMES``)
    so the visual evidence layer can keep the best detail/entropy frame per
    segment. A failed segment is retried once at a shifted offset.
    """
    errors: list[str] = []
    if not duration or float(duration) <= 0:
        return [], ["video duration is unknown; cannot sample preview segments"]
    span_start = max(0.0, float(range_start or 0.0))
    span_end = min(float(duration), float(range_end if range_end is not None else duration))
    if span_end <= span_start:
        return [], [
            f"empty preview range: start {span_start:g}s is not before end {span_end:g}s "
            f"(video duration {float(duration):g}s)"
        ]
    span = span_end - span_start
    # Up to 6 short windows spread 10%-90%; each window contributes one baked
    # frame after candidate selection, so failures do not duplicate a shot.
    windows = min(max(1, min(samples, 6)), max(1, int(span // 0.35) or 1))
    clip_len = min(1.6, max(0.45, span / max(windows * 1.6, 1.0)))
    if clip_len <= 0:
        return [], ["preview window length resolved to zero"]
    if windows <= 1:
        fractions = [0.50]
    else:
        fractions = [0.10 + (0.80 * index / float(windows - 1)) for index in range(windows)]
    work_dir.mkdir(parents=True, exist_ok=True)
    base_command = [
        ytdlp,
        "--no-warnings",
        "--no-playlist",
        "--no-progress",
        "--no-part",
        "--socket-timeout",
        "15",
        "--retries",
        "1",
    ]
    if ffmpeg and (Path(ffmpeg).exists() or os.path.sep in str(ffmpeg)):
        parent = Path(ffmpeg).parent
        if str(parent) not in ("", "."):
            base_command += ["--ffmpeg-location", str(parent)]
    base_command += [
        "-f",
        "bestvideo[height<=480][ext=mp4]/bestvideo[height<=480]/best[height<=480][ext=mp4]/best[height<=480]/worstvideo[height<=480]/worst",
    ]
    specs: list[dict] = []
    for index, fraction in enumerate(fractions[:windows]):
        center = span_start + fraction * span
        clip_start = max(span_start, min(span_end - clip_len, center - clip_len / 2.0))
        clip_end = min(span_end, clip_start + clip_len)
        if clip_end <= clip_start:
            continue
        segment_timeout = max(15, min(45, int(timeout)))
        proc = None
        failure: Optional[str] = None
        used_start = clip_start
        used_end = clip_end
        succeeded_attempt = 0

        def _clear_window_files() -> None:
            # A failed ffmpeg cut can leave a partial/empty window file; never use it.
            for stale in work_dir.glob(f"window-{index}.*"):
                try:
                    if stale.is_file():
                        stale.unlink()
                except OSError:
                    pass

        for attempt in range(2):
            _clear_window_files()
            if attempt == 0:
                window_start = clip_start
            else:
                window_start = _shifted_preview_window(clip_start, clip_len, span_start, span_end)
            used_start = window_start
            used_end = min(span_end, window_start + clip_len)
            command = base_command + [
                "--download-sections",
                f"*{window_start:.2f}-{used_end:.2f}",
                "--force-keyframes-at-cuts",
                "--merge-output-format",
                "mp4",
                "-o",
                str(work_dir / f"window-{index}.%(ext)s"),
                url,
            ]
            try:
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=segment_timeout,
                )
            except subprocess.TimeoutExpired:
                failure = f"segment {index + 1} timed out after {segment_timeout}s"
                proc = None
                break
            except OSError as exc:
                failure = f"segment {index + 1} could not run yt-dlp: {_summarize_exception(exc, 180)}"
                proc = None
                break
            if proc.returncode == 0:
                succeeded_attempt = attempt
                break
            failure = (
                f"segment {index + 1} failed: "
                + _summarize_ytdlp_error(proc.stderr or "", proc.stdout or "", proc.returncode)
            )
            if attempt == 0:
                eprint(
                    f"[sa] preview segment {index + 1} failed transiently; retrying once "
                    f"at shifted offset {window_start:.2f}s ..."
                )
        if proc is None or proc.returncode != 0:
            _clear_window_files()
            errors.append(failure or f"segment {index + 1} failed")
            continue
        candidates = [
            path
            for path in sorted(work_dir.glob(f"window-{index}.*"))
            if path.is_file() and path.suffix.lower() not in (".part", ".ytdl", ".json", ".tmp")
            and path.stat().st_size > 0
        ]
        if not candidates:
            errors.append(f"segment {index + 1} produced no media file")
            continue
        clip_path = candidates[0]
        try:
            clip_probe = visual.probe_media(clip_path, timeout=20)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"segment {index + 1} probe failed: {_summarize_exception(exc, 160)}")
            continue
        clip_duration = clip_probe.get("duration") or (used_end - used_start)
        if not clip_duration or float(clip_duration) <= 0:
            errors.append(f"segment {index + 1} had no readable duration")
            continue
        specs.append(
            {
                "path": str(clip_path),
                "start": 0.0,
                "end": float(clip_duration),
                "offset": round(used_start, 3),
                "sample_count": PREVIEW_SEGMENT_CANDIDATE_FRAMES,
                "best_per_source": True,
                "retry_shifted": succeeded_attempt > 0,
                "label": f"preview {used_start:.1f}-{used_end:.1f}s",
            }
        )
    return specs, errors

def _preview_remote_target(
    target: str,
    out_dir: Path,
    *,
    samples: int,
    columns: int,
    frame_width: int,
    start: Optional[float],
    end: Optional[float],
    thumbnail_only: bool,
    allow_install: bool,
    ytdlp: Optional[str],
    ffmpeg: Optional[str],
    ffprobe: Optional[str],
    timeout: int,
) -> dict:
    result: dict = {
        "target": target,
        "kind": None,
        "title": None,
        "visual": None,
        "contact_sheet": None,
        "attached_to_manifest": None,
        "segment_errors": [],
        "error": None,
    }
    parsed = urllib.parse.urlsplit(target)
    direct_error: Optional[str] = None
    if _looks_media(target) and not thumbnail_only:
        preview_dir = _visual_preview_dir(
            out_dir, target, label=Path(parsed.path).stem or parsed.netloc
        )
        try:
            evidence = visual.build_visual_evidence(
                [target],
                preview_dir,
                base_dir=out_dir,
                samples=samples,
                columns=columns,
                frame_width=frame_width,
                start=start,
                end=end,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                timeout=timeout,
                evidence_type="video_frames",
                frame_origin="remote_direct_url",
                source_metadata={"url": target},
            )
        except Exception as exc:  # noqa: BLE001
            direct_error = _summarize_exception(exc, 300)
        else:
            result["kind"] = "direct_url"
            result["title"] = Path(parsed.path).name or parsed.netloc or target
            result["visual"] = evidence
            sheet = _resolve_visual_path(out_dir, evidence.get("contact_sheet"))
            result["contact_sheet"] = str(sheet) if sheet else None
            return result

    ytdlp_bin = ytdlp if ytdlp is not None else find_ytdlp(allow_install=allow_install)
    if not ytdlp_bin:
        message = "yt-dlp is not available for player/page URLs"
        if direct_error:
            message += f"; direct URL frame extraction also failed: {direct_error}"
        result["error"] = message
        return result
    try:
        probe = ytdlp_probe(ytdlp_bin, target, timeout=min(max(10, timeout), 45))
    except Exception as exc:  # noqa: BLE001
        probe = {"error": _summarize_exception(exc, 300)}
    if probe.get("error"):
        message = f"could not resolve video metadata: {probe['error']}"
        if direct_error:
            message += f"; direct URL frame extraction also failed: {direct_error}"
        result["error"] = message
        return result

    title = _one_line(
        probe.get("title") or Path(parsed.path).stem or parsed.netloc or target, 160
    )
    result["kind"] = "yt_dlp_url"
    result["title"] = title
    duration = probe.get("duration")
    preview_dir = _visual_preview_dir(out_dir, target, label=title)
    source_metadata = {
        "title": title,
        "webpage_url": probe.get("webpage_url") or target,
        "duration": duration,
        "extractor": probe.get("extractor"),
    }
    thumb_dir = _visual_preview_dir(out_dir, target, label=title, variant="thumbnail")
    thumb_info: Optional[dict] = None
    thumb_warnings: list[str] = []
    thumb_url = probe.get("thumbnail")
    if isinstance(thumb_url, str) and thumb_url.strip():
        try:
            thumb_info = visual.fetch_thumbnail(
                thumb_url.strip(), thumb_dir, timeout=min(30, max(10, timeout))
            )
        except Exception as exc:  # noqa: BLE001
            thumb_warnings.append(f"thumbnail fetch failed: {_summarize_exception(exc, 180)}")

    clip_errors: list[str] = []
    if not thumbnail_only and ffmpeg and ffprobe and duration:
        try:
            with tempfile.TemporaryDirectory(prefix="sa-preview-clips-") as tmp:
                clip_specs, clip_errors = _download_preview_clip_segments(
                    ytdlp_bin,
                    target,
                    duration,
                    Path(tmp),
                    range_start=start,
                    range_end=end,
                    samples=samples,
                    ffmpeg=ffmpeg,
                    timeout=min(90, max(30, timeout)),
                )
                if clip_specs:
                    clip_warnings = [
                        "sampled from best available ≤480p preview segments, not the full-quality file"
                    ]
                    if clip_errors:
                        clip_warnings.append(
                            f"{len(clip_errors)} preview segment(s) failed: {clip_errors[0]}"
                        )
                    evidence = visual.build_visual_evidence(
                        clip_specs,
                        preview_dir,
                        base_dir=out_dir,
                        samples=samples,
                        columns=columns,
                        frame_width=frame_width,
                        ffmpeg=ffmpeg,
                        ffprobe=ffprobe,
                        timeout=timeout,
                        evidence_type="video_frames",
                        frame_origin="remote_lowres_preview_clips",
                        warnings=clip_warnings,
                        source_metadata=source_metadata,
                    )
                    if thumb_info:
                        evidence["thumbnail"] = visual._rel_path(Path(thumb_info["path"]), out_dir)
                    evidence["segment_errors"] = list(clip_errors[:5])
                    result["visual"] = evidence
                    sheet = _resolve_visual_path(out_dir, evidence.get("contact_sheet"))
                    result["contact_sheet"] = str(sheet) if sheet else None
                    result["segment_errors"] = list(clip_errors[:5])
                    if clip_errors:
                        result["preview_segment_errors"] = clip_errors[:3]
                    return result
        except Exception as exc:  # noqa: BLE001
            clip_errors.append(_summarize_exception(exc, 240))

    if thumb_info:
        try:
            warnings_list = list(thumb_warnings)
            if clip_errors:
                warnings_list.append(
                    f"preview segments failed ({clip_errors[0]}); using uploader thumbnail only"
                )
            elif thumbnail_only:
                warnings_list.append("requested --thumbnail-only")
            elif not (ffmpeg and ffprobe):
                warnings_list.append("ffmpeg/ffprobe unavailable; using uploader thumbnail only")
            else:
                warnings_list.append("no preview segments could be sampled; using uploader thumbnail only")
            evidence = visual.build_visual_evidence(
                [thumb_info["path"]],
                thumb_dir,
                base_dir=out_dir,
                samples=1,
                columns=1,
                frame_width=frame_width,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                timeout=timeout,
                evidence_type="thumbnail_only",
                frame_origin="uploader_thumbnail",
                warnings=warnings_list,
                source_metadata=source_metadata,
            )
            evidence["thumbnail"] = visual._rel_path(Path(thumb_info["path"]), out_dir)
            evidence["segment_errors"] = list(clip_errors[:5])
            result["visual"] = evidence
            sheet = _resolve_visual_path(out_dir, evidence.get("contact_sheet"))
            result["contact_sheet"] = str(sheet) if sheet else None
            result["segment_errors"] = list(clip_errors[:5])
            if clip_errors:
                result["preview_segment_errors"] = clip_errors[:3]
            return result
        except Exception as exc:  # noqa: BLE001
            clip_errors.append(f"thumbnail evidence failed: {_summarize_exception(exc, 200)}")
    detail = "; ".join(clip_errors[:2]) or "no preview segments or thumbnail could be fetched"
    result["error"] = f"could not extract preview frames or thumbnail: {detail}"
    return result


def _preview_target(
    target: str,
    out_dir: Path,
    *,
    samples: int,
    columns: int,
    frame_width: int,
    start: Optional[float],
    end: Optional[float],
    thumbnail_only: bool,
    allow_install: bool,
    ytdlp: Optional[str],
    ffmpeg: Optional[str],
    ffprobe: Optional[str],
    timeout: int = 90,
) -> dict:
    raw = str(target or "").strip()
    result: dict = {
        "target": raw,
        "kind": None,
        "title": None,
        "visual": None,
        "contact_sheet": None,
        "attached_to_manifest": None,
        "error": None,
    }
    local = Path(raw).expanduser()
    if local.exists() and local.is_dir():
        result["error"] = f"target is a directory, not a media file: {local}"
        return result
    if local.is_file():
        resolved = local.resolve()
        is_image = resolved.suffix.lower() in visual.IMAGE_EXTS
        result["kind"] = "local_file"
        result["title"] = resolved.name
        preview_dir = _visual_preview_dir(
            out_dir, str(resolved), label=resolved.stem
        )
        try:
            evidence = visual.build_visual_evidence(
                [resolved],
                preview_dir,
                base_dir=out_dir,
                samples=1 if is_image else samples,
                columns=1 if is_image else columns,
                frame_width=frame_width,
                start=None if is_image else start,
                end=None if is_image else end,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                timeout=timeout,
                evidence_type="image" if is_image else "video_frames",
                frame_origin="still_image" if is_image else "local_file",
            )
        except Exception as exc:  # noqa: BLE001
            result["error"] = _summarize_exception(exc, 400)
            return result
        result["visual"] = evidence
        sheet = _resolve_visual_path(out_dir, evidence.get("contact_sheet"))
        result["contact_sheet"] = str(sheet) if sheet else None
        result["attached_to_manifest"] = _attach_visual_to_manifest(out_dir, resolved, evidence)
        return result
    if not _is_http_url(raw):
        result["error"] = "target is not an existing local file or an http(s) URL"
        return result
    return _preview_remote_target(
        raw,
        out_dir,
        samples=samples,
        columns=columns,
        frame_width=frame_width,
        start=start,
        end=end,
        thumbnail_only=thumbnail_only,
        allow_install=allow_install,
        ytdlp=ytdlp,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        timeout=timeout,
    )


def render_preview_markdown(payload: dict) -> str:
    results = payload.get("targets") or []
    lines = [f"## Visual evidence ({len(results)} target(s))", ""]
    for result in results:
        title = result.get("title") or result.get("target") or "target"
        if result.get("error"):
            lines.append(
                f"- **{_one_line(title, 160)}** (`{_one_line(result.get('target'), 160)}`) — "
                f"error: {_one_line(result.get('error'), 360)}"
            )
            continue
        info = result.get("visual") if isinstance(result.get("visual"), dict) else {}
        bits = [
            f"`{result.get('kind') or 'target'}`",
            str(info.get("evidence_type") or "visual"),
            f"{info.get('frame_count', 0)} frame(s)",
        ]
        if info.get("sheet_sha256"):
            bits.append(f"sheet sha256 {str(info['sheet_sha256'])[:12]}…")
        lines.append(f"- **{_one_line(title, 160)}** — {' · '.join(bits)}")
        sheet = result.get("contact_sheet") or info.get("contact_sheet")
        if sheet:
            lines.append(f"  contact sheet: `{sheet}`")
        if result.get("attached_to_manifest"):
            lines.append(f"  attached to sources.json asset: `{result['attached_to_manifest']}`")
        frames = info.get("frames") or []
        stamps = [str(frame.get("timecode")) for frame in frames if frame.get("timecode")]
        if stamps:
            lines.append("  frames: " + ", ".join(stamps) + " (row-major grid)")
        mech = info.get("mechanical") if isinstance(info.get("mechanical"), dict) else {}
        if mech.get("available"):
            lines.append(
                "  pixel checks: "
                f"brightness {mech.get('mean_brightness')} · contrast {mech.get('brightness_std')} · "
                f"detail {mech.get('mean_detail')} · motion {mech.get('mean_motion')} · "
                f"dark-frame ratio {mech.get('dark_frame_ratio')} · "
                f"letterbox {mech.get('letterbox_pct')}% · pillarbox {mech.get('pillarbox_pct')}%"
            )
        warnings = info.get("warnings") or []
        if warnings:
            lines.append("  warnings: " + "; ".join(_one_line(item, 180) for item in warnings))
        if info.get("evidence_type") == "thumbnail_only":
            lines.append(
                "  note: uploader thumbnail only — not sampled video frames; do not treat it as frame verification."
            )
        if result.get("target"):
            lines.append(f"  target: {_one_line(result.get('target'), 220)}")
        lines.append(
            "  review: open the contact-sheet image and inspect it (entity/person, kit/year, watermark, "
            "crop/bars, odd frames); after download record `sa.py review ... --verdict pass|reject|uncertain`."
        )
        lines.append("")
    lines.append(
        "Mechanical pixel checks are objective warnings only (black/static/low-detail/bars), not identity "
        "or quality approval. The CLI has no semantic vision model: an agent or person must look at the "
        "contact sheet."
    )
    return "\n".join(lines).rstrip()


def cmd_preview(args: argparse.Namespace) -> int:
    samples = int(getattr(args, "samples", visual.DEFAULT_SAMPLES))
    columns = int(getattr(args, "columns", visual.DEFAULT_COLUMNS))
    frame_width = int(getattr(args, "frame_width", visual.DEFAULT_FRAME_WIDTH))
    if not 1 <= samples <= visual.MAX_SAMPLES:
        eprint(f"[sa] --samples must be between 1 and {visual.MAX_SAMPLES}")
        return 2
    if not 1 <= columns <= visual.MAX_COLUMNS:
        eprint(f"[sa] --columns must be between 1 and {visual.MAX_COLUMNS}")
        return 2
    if not visual.MIN_FRAME_WIDTH <= frame_width <= visual.MAX_FRAME_WIDTH:
        eprint(
            f"[sa] --frame-width must be between {visual.MIN_FRAME_WIDTH} and {visual.MAX_FRAME_WIDTH}"
        )
        return 2
    start = getattr(args, "start", None)
    end = getattr(args, "end", None)
    if start is not None or end is not None:
        if start is not None and start < 0:
            eprint("[sa] --start must be zero or positive")
            return 2
        if start is not None and end is not None and end <= start:
            eprint("[sa] --end must be greater than --start")
            return 2
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    allow_install = not bool(getattr(args, "no_install", False))
    ytdlp = None
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    results = []
    for target in args.targets:
        eprint(f"[sa] previewing {target} ...")
        results.append(
            _preview_target(
                target,
                out_dir,
                samples=samples,
                columns=columns,
                frame_width=frame_width,
                start=start,
                end=end,
                thumbnail_only=bool(getattr(args, "thumbnail_only", False)),
                allow_install=allow_install,
                ytdlp=ytdlp,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
            )
        )
    payload = {
        "out_dir": str(out_dir),
        "targets": results,
        "errors": [
            {"target": item.get("target"), "message": item.get("error")}
            for item in results
            if item.get("error")
        ],
    }
    if args.json:
        print_json(payload)
    else:
        print(render_preview_markdown(payload))
    if results and all(item.get("error") for item in results):
        return 1
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    raw_path = Path(args.target).expanduser()
    if raw_path.is_file():
        out_dir = raw_path.parent.resolve()
        file_filter: Optional[str] = raw_path.name
    else:
        out_dir = raw_path.resolve()
        file_filter = getattr(args, "file", None)
    manifest_path = out_dir / "sources.json"
    if not manifest_path.is_file():
        eprint(f"[sa] no sources.json found in {out_dir}; review needs a downloaded asset there")
        return 2
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as exc:
        eprint(f"[sa] could not read {manifest_path}: {_summarize_exception(exc, 240)}")
        return 1
    assets: list = []
    if isinstance(raw, dict) and isinstance(raw.get("assets"), list):
        assets = [item for item in raw["assets"] if isinstance(item, dict)]
    elif isinstance(raw, list):
        assets = [item for item in raw if isinstance(item, dict)]
    if not assets:
        eprint(f"[sa] {manifest_path} has no assets to review")
        return 2
    matches: list[dict] = []
    if file_filter:
        for asset in assets:
            asset_file = str(asset.get("file") or "")
            if asset_file == file_filter or Path(asset_file).name == Path(file_filter).name:
                matches.append(asset)
    elif len(assets) == 1:
        matches = [assets[0]]
    if not matches:
        names = ", ".join(str(asset.get("file") or "?") for asset in assets[:8])
        if not file_filter:
            eprint(f"[sa] multiple assets in {manifest_path}; pass --file (one of: {names})")
        else:
            eprint(f"[sa] no asset named {file_filter!r} in {manifest_path} (available: {names})")
        return 2
    entry = dict(matches[0])
    visual_info = entry.get("visual")
    if not isinstance(visual_info, dict) or not visual_info.get("contact_sheet"):
        eprint(
            f"[sa] {entry.get('file') or file_filter} has no visual evidence yet; run "
            f"`sa.py preview \"{out_dir / str(entry.get('file') or '')}\" --out \"{out_dir}\"` first"
        )
        return 2
    try:
        updated_visual = visual.record_review(
            visual_info,
            base_dir=out_dir,
            verdict=args.verdict,
            notes=getattr(args, "notes", None),
            matches=getattr(args, "matches", None),
            issues=getattr(args, "issues", None),
            reviewer=getattr(args, "reviewer", None),
        )
    except (visual.VisualError, ValueError) as exc:
        eprint(f"[sa] {_summarize_exception(exc, 300)}")
        return 2
    entry["visual"] = updated_visual
    entry["needs_visual_review"] = bool(updated_visual.get("needs_visual_review"))
    try:
        new_manifest, credits_path = write_manifest(out_dir, [entry])
    except Exception as exc:  # noqa: BLE001
        eprint(f"[sa] visual review could not be written to manifest: {_summarize_exception(exc, 300)}")
        return 1
    payload = {
        "out_dir": str(out_dir),
        "manifest": str(new_manifest),
        "credits": str(credits_path),
        "file": entry.get("file"),
        "needs_visual_review": bool(entry.get("needs_visual_review")),
        "visual": updated_visual,
    }
    if args.json:
        print_json(payload)
    else:
        review = updated_visual.get("review") or {}
        print(
            f"Recorded visual review for `{entry.get('file')}`: {review.get('verdict')} "
            f"({review.get('frames_reviewed', 0)} frame(s), sheet sha256 "
            f"{str(review.get('sheet_sha256') or '')[:12]}…). Manifest: {new_manifest}"
        )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    env_info = scout.load_project_env()
    ytdlp = find_ytdlp(allow_install=bool(args.install))
    ffmpeg = find_ffmpeg()
    ffprobe = shutil.which("ffprobe")
    payload = {
        "version": VERSION,
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "cache_dir": str(cache_root()),
        "yt_dlp": {"path": ytdlp, "version": ytdlp_version(ytdlp)},
        "ffmpeg": {"path": ffmpeg},
        "ffprobe": {"path": ffprobe},
        "auto_install_disabled": _env_disables_install(),
    }
    stock_payload: Optional[dict] = None
    if bool(getattr(args, "check_stock", False)):
        guidance = scout.stock_guidance()
        providers: dict = {}
        for name, meta in scout.STOCK_PROVIDERS.items():
            providers[name] = {
                "configured": scout.stock_configured(name),
                "env": list(meta["env"]),
                "kinds": list(meta["kinds"]),
                "license": meta["license"],
            }
        # Names/booleans only: API key values are never placed in the payload.
        stock_payload = {
            "configured": list(guidance.get("configured") or []),
            "missing": list(guidance.get("unconfigured") or []),
            "providers": providers,
            "env_file": env_info,
            "note": guidance.get("note"),
            "prompt": guidance.get("prompt"),
        }
        payload["stock"] = stock_payload
    search_payload: Optional[dict] = None
    if bool(getattr(args, "check_search", False)):
        search_payload = discover.search_provider_status()
        search_payload["env_file"] = env_info
        payload["search"] = search_payload
    if args.json:
        print_json(payload)
        return 0
    lines = [
        f"Source Anything {VERSION}",
        f"- Python: {payload['python']}",
        f"- Cache: {payload['cache_dir']}",
        f"- yt-dlp: {ytdlp + ' (' + str(payload['yt_dlp']['version']) + ')' if ytdlp else 'not found — run `sa.py doctor --install` or install it on PATH'}",
        f"- ffmpeg: {ffmpeg or 'not found — optional; needed for merged 1080p downloads and --section clipping'}",
        f"- ffprobe: {ffprobe or 'not found'}",
        f"- Auto-install disabled: {'yes' if payload['auto_install_disabled'] else 'no'}",
    ]
    if stock_payload is not None:
        lines.append("")
        lines.append("### Stock lane (lane 3)")
        lines.append("")
        for name, meta in scout.STOCK_PROVIDERS.items():
            configured = name in stock_payload["configured"]
            env_names = " or ".join(meta.get("env") or ())
            status = "configured" if configured else "missing"
            hint = "" if configured else f" — set {env_names} in the environment or project .env"
            lines.append(f"- {meta.get('label', name)}: {status}{hint}")
        if env_info.get("exists"):
            loaded = env_info.get("loaded") or []
            loaded_text = ", ".join(loaded) if loaded else "no new keys (environment values win)"
            lines.append(f"- Project .env: {env_info.get('path')} (loaded: {loaded_text})")
        else:
            lines.append("- Project .env: not found in the current directory (optional)")
        if stock_payload.get("note"):
            lines.append(f"- {stock_payload['note']}")
        lines.append("")
        lines.append(f"Prompt: {stock_payload.get('prompt')}")
    if search_payload is not None:
        lines.append("")
        lines.append("### Search providers (open web)")
        lines.append("")
        lines.append(
            f"- Selection: {search_payload.get('selection') or 'auto'} · active: "
            f"{search_payload.get('active') or 'none'}"
        )
        if search_payload.get("error"):
            lines.append(f"- Provider error: {search_payload['error']}")
        for name, meta in (search_payload.get("providers") or {}).items():
            status = "configured" if meta.get("configured") else "unconfigured"
            env_names = "; ".join(meta.get("env") or [])
            note = f" ({meta['note']})" if meta.get("note") else ""
            lines.append(f"- {name}: {status} — {env_names}{note}")
        lines.append(f"- {search_payload.get('note')}")
        if env_info.get("exists"):
            loaded = env_info.get("loaded") or []
            loaded_text = ", ".join(loaded) if loaded else "no new search-provider keys"
            lines.append(f"- Project .env: {env_info.get('path')} (loaded: {loaded_text})")
        else:
            lines.append("- Project .env: not found in the current directory (optional)")
    print("\n".join(lines))
    return 0


class _EntityOverrideAction(argparse.Action):
    """Store --entity/--as-entity under both entity_override and entity."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        setattr(namespace, "entity_override", values)
        setattr(namespace, "entity", values)


def build_parser() -> argparse.ArgumentParser:
    pack_list = ", ".join(sorted(PACKS))
    epilog = (
        "Shot packs for `find --pack`:\n"
        + "\n".join(f"  {name:<18} {', '.join(angles)}" for name, angles in PACKS.items())
        + "\n\nExamples:\n"
        "  sa.py find \"Lewis Hamilton\" --pack motorsport --download 2\n"
        "  sa.py find \"Lewis Hamilton\" --pack motorsport --deep --per-angle 2\n"
        "  sa.py find \"Lewis Hamilton's best shots\" --pack motorsport --per-angle 3\n"
        "  sa.py find \"cricket world cup final\" --pack cricket --download 1 --download-open 2\n"
        "  sa.py find \"rainy city street at night\" --pack broll --download 2\n"
        "  sa.py research \"Lewis Hamilton\" --limit 12\n"
        "  sa.py find \"Apollo 11\" --research\n"
        "  sa.py find \"Apollo 11\" --research --download 2\n"
        "  sa.py find \"Apollo 11\" --research --download-research 1 --out footage/apollo11\n"
        "  sa.py inspect https://example.com/article\n"
        "  sa.py inspect https://example.com/js-player --render\n"
        "  sa.py download https://www.youtube.com/watch?v=ID --section 00:04:25-00:04:43\n"
        "  sa.py download https://example.com/article --embedded\n"
        "  sa.py download https://example.com/js-player --render --limit 2\n"
        "  sa.py download https://cdn.example.org/clip.mp4 --source-page https://example.com/article\n"
        "  sa.py discover \"obscure silent film 1906\" --json\n"
        "  sa.py discover --url-file search-results.txt --query \"obscure subject\" --depth 1\n"
        "  sa.py preview \"https://www.youtube.com/watch?v=ID\" --out previews\n"
        "  sa.py review footage/out --file clip.mp4 --verdict pass --matches \"raw moonwalk footage\"\n"
        "  sa.py doctor --install\n"
        "  sa.py doctor --check-stock\n"
    )
    parser = argparse.ArgumentParser(
        prog="sa.py",
        description=(
            "Find, inspect and download footage from YouTube, open archives and embedded web players. "
            "Self-contained Python; yt-dlp is auto-provisioned if missing; ffmpeg is optional. "
            "Static page extraction needs no browser; --render opts into an optional Playwright or Obscura backend. "
            "Source Anything grants no licence — the user is responsible for how downloaded media is used."
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_find = sub.add_parser(
        "find",
        help="search YouTube + open sources by subject and shot angles; optionally download",
        description="Proactively find footage candidates for a subject, grouped by shot angle, with optional downloads.",
    )
    p_find.add_argument("subject", nargs="+", help='subject, e.g. "Lewis Hamilton" or "Lewis Hamilton\'s best shots"')
    p_find.add_argument("--pack", choices=sorted(PACKS), help="built-in shot-angle pack")
    p_find.add_argument("--angles", help="comma-separated custom shot angles; overrides --pack")
    p_find.add_argument("--shots", action="store_true", help="use the generic shot pack when no pack/angles are given")
    p_find.add_argument("--kind", choices=("video", "image", "all"), default="all", help="media kind for open sources (default: all)")
    p_find.add_argument("--sources", type=parse_find_sources, default=list(ALL_FIND_SOURCES), metavar="LIST", help="comma-separated: youtube,wikimedia,openverse,archive,nasa,stock,pexels,pixabay,unsplash or all (default: all keyless; configured stock keys are added automatically)")
    p_find.add_argument("--per-angle", type=int, default=3, metavar="N", help="YouTube candidates returned per shot angle (default: 3)")
    p_find.add_argument("--open-limit", type=int, default=5, metavar="N", help="candidates returned per open source (default: 5)")
    p_find.add_argument("--download", type=int, default=0, metavar="N", help="download up to N YouTube candidates per shot angle")
    p_find.add_argument("--download-open", type=int, default=0, metavar="N", help="download up to N open-source results")
    p_find.add_argument("--download-research", type=int, default=0, metavar="N", help="download up to N automatic research candidates (requires --research; default 0: leads are never auto-downloaded)")
    p_find.add_argument("--max-duration", type=int, default=FIND_DEFAULT_MAX_DURATION, metavar="SECONDS", help="skip candidates longer than this when downloading; 0 = no limit (find default: 1800 auto-download guardrail; download defaults to 0 for explicit URLs)")
    p_find.add_argument("--out", help="output directory (default for downloads: footage/<subject>)")
    p_find.add_argument("--project-name", metavar="TEXT", default=None, help="top-level project name in sources.json (default: derived from the subject; an existing manifest project is kept)")
    p_find.add_argument("--max-height", type=int, default=DEFAULT_MAX_HEIGHT, metavar="P", help="max video height for yt-dlp downloads (default: 1080; same for download)")
    p_find.add_argument("--max-mb", type=int, default=DEFAULT_MAX_MB, metavar="N", help="max file size in MB for downloads (direct and yt-dlp); 0 = unlimited (default: 0; same for download)")
    p_find.add_argument("--total-mb", type=int, default=FIND_DEFAULT_TOTAL_MB, metavar="N", help="total size budget in MB across find auto-downloads (projected before fetching, actual bytes counted); over-budget candidates are skipped with projected bytes; 0 = unlimited (default: 500; explicit `download` remains unlimited)")
    p_find.add_argument("--dry-run", action="store_true", help="plan find auto-download selections, projected sizes and skip reasons without downloading media or writing files")
    p_find.add_argument("--no-contact-sheet", dest="contact_sheet", action="store_false", default=True, help="skip automatic real-frame contact sheets for downloaded files (default: extract frames + contact sheet when ffmpeg/ffprobe are on PATH; see `sa.py preview`)")
    p_find.add_argument("--archive", action="store_true", help="treat the request as historical/archive footage: auto --min-height defaults to 480 and open ranking prefers originals over reuploads")
    p_find.add_argument("--min-confidence", type=float, default=None, metavar="X", help="minimum confidence (0-1) for --download auto-selection; lower candidates stay listed but are skipped; 0 disables (default: auto — 0.60 entity/news/sport, 0.42 generic/b-roll; explicit value overrides)")
    p_find.add_argument("--min-height", type=parse_min_height, default=verify.AUTO_MIN_HEIGHT, metavar="P|auto", help="source-height gate for --download and --download-open auto-selection (known heights below stay listed but are skipped by --download/--download-open; unknown heights pass with a note); 'auto' = 1080px for modern requests, 480px for historical/archive requests (years <= 1995, archive terms, --archive) or archive-institution sources; explicit P overrides, 0 disables (default: auto)")
    p_find.add_argument("--transcode", choices=("h264",), default=None, help="transcode downloads that are not H.264/AAC MP4 with ffmpeg (off by default; needs ffmpeg and ffprobe)")
    p_find.add_argument("--no-install", action="store_true", help="do not auto-install yt-dlp if missing")
    p_find.add_argument("--deep", action="store_true", help="deep-verify finalists: inspect chapters and captions with yt-dlp (metadata only) for matching moments; slower")
    p_find.add_argument("--download-commentary", action="store_true", help="with --download, allow commentary/OSINT/analysis sources for event/news queries when no verified agency/archive/official source is selected (explicit sa.py download URL is always allowed)")
    p_find.add_argument("--allow-conditional", action="store_true", help="with --download-open, also allow conditional/unknown-licence open results (e.g. CC-BY-NC/ND) as auto-download picks; default only open-licence-tier items are auto-selected")
    p_find.add_argument("--words", metavar="TEXT", help="extra intent words for verification, e.g. \"not soccer, women, 2024\"; used for scoring, not for the search query")
    p_find.add_argument("--research", action="store_true", help="also resolve the entity and probe official sites (newsroom, press kit, media, feeds, embedded media) in parallel")
    p_find.add_argument("--research-limit", type=int, default=12, metavar="N", help="max research candidates returned with --research, 1-50 (default: 12)")
    p_find.add_argument(
        "--entity", "--as-entity", dest="entity_override", action=_EntityOverrideAction, metavar="NAME", default=None,
        help="with --research: entity NAME (--as-entity alias)",
    )
    p_find.add_argument(
        "--probe-probable-official", action="store_true",
        help="with --research: strictly probe subject-relevant seed URLs on probable-official fallback domains (still official=false)",
    )
    p_find.add_argument(
        "--allow-probable-official-downloads", action="store_true",
        help="with --research --probe-probable-official: allow subject-relevant media on probed probable-official institutional (.gov/.edu/.mil/.int) hosts as download candidates (official stays false; provenance recorded)",
    )
    p_find.add_argument("--json", action="store_true", help="emit machine-readable JSON (downloads go to stderr)")
    p_find.set_defaults(func=cmd_find)

    render_backend_help = (
        "optional backend for --render: auto (default/env), playwright or obscura "
        f"(default: {browser_fetch.RENDER_BACKEND_ENV} or auto)"
    )

    p_research = sub.add_parser(
        "research",
        help="resolve a subject and discover official sites, press/media pages and media candidates",
        description="Resolve a subject via Wikipedia/Wikidata, probe its official site(s) for press/media pages, sitemaps, feeds and embedded media, and report candidates with confidence and discovery reasons (no API keys needed).",
    )
    p_research.add_argument("subject", nargs="+", help='subject, e.g. "Lewis Hamilton"')
    p_research.add_argument("--limit", type=int, default=research.DEFAULT_LIMIT, metavar="N", help="max candidates returned, 1-50 (default: 12)")
    p_research.add_argument(
        "--entity", "--as-entity", dest="entity_override", action=_EntityOverrideAction, metavar="NAME", default=None,
        help="force entity resolution for NAME (--as-entity)",
    )
    p_research.add_argument(
        "--probe-probable-official", action="store_true",
        help="strictly probe subject-relevant seed URLs on probable-official fallback domains (still official=false)",
    )
    p_research.add_argument(
        "--allow-probable-official-downloads", action="store_true",
        help="with --probe-probable-official: allow subject-relevant media on probed probable-official institutional (.gov/.edu/.mil/.int) hosts as download candidates (official stays false; provenance recorded)",
    )
    p_research.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_research.set_defaults(func=cmd_research)

    p_download = sub.add_parser(
        "download",
        help="download direct media, yt-dlp-supported URLs, or media embedded in a page",
        description=(
            "Download footage. Auto mode handles direct files, yt-dlp-supported sites and embedded-page fallback. "
            "--render uses an optional Playwright/Obscura browser for JavaScript-only players."
        ),
    )
    p_download.add_argument("urls", nargs="+", metavar="URL", help="page or direct media URL")
    p_download.add_argument("--out", default="downloads", help="output directory (default: downloads)")
    p_download.add_argument("--embedded", action="store_true", help="parse the page HTML for embedded media instead of letting yt-dlp handle the page URL first")
    p_download.add_argument("--render", action="store_true", help="render the page with an optional browser backend (Playwright or Obscura) before extracting media; never required for normal use")
    p_download.add_argument("--render-backend", choices=browser_fetch.BACKENDS, default=None, metavar="NAME", help=render_backend_help)
    p_download.add_argument("--source-page", metavar="URL", default=None, help="provenance page URL for a direct asset: records origin_page/page_title and merges page title/licence signals as secondary evidence without overwriting platform/media primary signals (explicit downloads remain allowed for any licence signal)")
    p_download.add_argument("--section", metavar="START-END", help="download only this time range (needs ffmpeg), e.g. 00:04:25-00:04:43")
    p_download.add_argument("--angle", metavar="TEXT", default=None, help="optional shot-type label recorded on each downloaded entry (e.g. research, onboard)")
    p_download.add_argument("--shot", metavar="TEXT", default=None, help="optional free-form shot label recorded on each downloaded entry")
    p_download.add_argument("--project-name", metavar="TEXT", default=None, help="top-level project name in sources.json (default: derived from the first downloaded item; an existing manifest project is kept unless set here)")
    p_download.add_argument("--max-height", type=int, default=DEFAULT_MAX_HEIGHT, metavar="P", help="max video height for yt-dlp downloads (default: 1080; same for find)")
    p_download.add_argument("--max-mb", type=int, default=DEFAULT_MAX_MB, metavar="N", help="max file size in MB for downloads (direct and yt-dlp); 0 = unlimited (default: 0; same for find)")
    p_download.add_argument("--max-duration", type=int, default=DOWNLOAD_DEFAULT_MAX_DURATION, metavar="SECONDS", help="reject downloads longer than this and remove the file; with --section the clip length is checked; 0 = no limit (download default: 0 for explicit URLs; find defaults to 1800 for auto-downloads)")
    p_download.add_argument("--transcode", choices=("h264",), default=None, help="transcode downloads that are not H.264/AAC MP4 with ffmpeg (off by default; needs ffmpeg and ffprobe)")
    p_download.add_argument("--no-contact-sheet", dest="contact_sheet", action="store_false", default=True, help="skip automatic real-frame contact sheets after downloads (default: extract frames + contact sheet when ffmpeg/ffprobe are on PATH; see `sa.py preview`)")
    p_download.add_argument("--limit", type=int, default=1, metavar="N", help="with --embedded or --render, download up to N embedded candidates (default: 1)")
    p_download.add_argument("--no-install", action="store_true", help="do not auto-install yt-dlp if missing")
    p_download.add_argument("--json", action="store_true", help="emit machine-readable JSON (progress goes to stderr)")
    p_download.set_defaults(func=cmd_download)

    p_inspect = sub.add_parser(
        "inspect",
        help="list embedded/direct media candidates on a page without downloading",
        description=(
            "Inspect a page's embedded/direct media candidates and licence links. Static HTML is parsed by default "
            "(no browser automation); --render opts into an optional Playwright or Obscura backend for JavaScript-only players."
        ),
    )
    p_inspect.add_argument("urls", nargs="+", metavar="URL")
    p_inspect.add_argument("--render", action="store_true", help="render the page with an optional browser backend (Playwright or Obscura) before extracting media; never required for normal use")
    p_inspect.add_argument("--render-backend", choices=browser_fetch.BACKENDS, default=None, metavar="NAME", help=render_backend_help)
    p_inspect.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_inspect.set_defaults(func=cmd_inspect)

    p_discover = sub.add_parser(
        "discover",
        help="search and crawl the open web from provider results or your agent's search URLs",
        description=(
            "Open-web discovery: expand a query into search-provider queries (optional SearXNG/Brave/Tavily/Google CSE/"
            "Bing/Mojeek/Marginalia/Common Crawl/GDELT, with optional site:/filetype:/date/lang: recipes), or accept "
            "result URLs from your agent's own web search (--url/--url-file). Fetches a bounded set of HTML pages, "
            "feeds and sitemaps (separate budgets; robots.txt respected), applies page/link/image topic gating, "
            "extracts embedded/direct media (JSON-LD VideoObject, video/source, HLS/DASH, players, oEmbed, feeds, "
            "video sitemaps, relevant images), validates direct/stream and iframe/player candidates and returns "
            "video-first ranked candidates. Feed/sitemap links declared by a page are fetched independent of --depth."
        ),
        epilog=(
            "Search provider env vars (environment or project .env):\n"
            + "\n".join(
                f"  {name:<12} " + "; ".join(env_names)
                for name, env_names in discover.SEARCH_PROVIDER_ENV.items()
            )
            + "\n\nRun `sa.py doctor --check-search` to see configured/unconfigured providers."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_discover.add_argument("query", nargs="*", metavar="QUERY", help="subject or query to search and rank against")
    p_discover.add_argument("--url", action="append", default=[], metavar="URL", help="seed page or media URL from your agent's own web search (repeatable)")
    p_discover.add_argument("--url-file", action="append", default=[], metavar="PATH", help="file containing URLs or pasted/JSON search results (repeatable; '-' reads stdin)")
    p_discover.add_argument("--limit", type=int, default=discover.DEFAULT_SEARCH_LIMIT, metavar="N", help=f"max web-search results to collect, 1-{discover.MAX_SEARCH_LIMIT} (default: {discover.DEFAULT_SEARCH_LIMIT})")
    p_discover.add_argument("--queries", type=int, default=discover.DEFAULT_QUERIES, metavar="N", help=f"number of expanded provider queries, 1-{discover.MAX_QUERIES} (default: {discover.DEFAULT_QUERIES})")
    p_discover.add_argument("--max-pages", type=int, default=discover.DEFAULT_MAX_PAGES, metavar="N", help=f"max HTML pages to fetch, 1-{discover.MAX_PAGES_LIMIT} (default: {discover.DEFAULT_MAX_PAGES}); feeds (max 8) and sitemaps (max 5) use separate endpoint budgets")
    p_discover.add_argument("--kind", "--media", dest="kind", choices=("all", "video", "image", "audio"), default="all", help="only return candidates of this media kind; video includes direct video, HLS/DASH streams and player iframes (default: all)")
    p_discover.add_argument("--depth", type=int, default=discover.DEFAULT_DEPTH, metavar="N", help=f"follow relevant links from seeds up to N hops, 0-{discover.MAX_DEPTH} (default: {discover.DEFAULT_DEPTH})")
    p_discover.add_argument("--same-site", action="store_true", help="follow only same-site pages; by default strongly relevant cross-site pages may also be fetched")
    p_discover.add_argument("--render", action="store_true", help="render JS-only/blob pages with an optional user-installed Playwright or Obscura backend (never auto-installed)")
    p_discover.add_argument("--render-backend", choices=browser_fetch.BACKENDS, default=None, metavar="NAME", help="optional backend for --render: auto, playwright or obscura")
    p_discover.add_argument("--no-provider", action="store_true", help="skip the configured search provider; crawl only --url/--url-file seeds")
    p_discover.add_argument("--site", action="append", default=[], metavar="DOMAIN", help="provider query recipe: append site:DOMAIN (repeatable; rotates across query variants)")
    p_discover.add_argument("--filetype", action="append", default=[], metavar="EXT", help="provider query recipe: append filetype:EXT (repeatable/comma-separated, e.g. mp4,webm,mov)")
    p_discover.add_argument("--after", metavar="DATE", default=None, help="provider query recipe: append after:DATE (e.g. 2020-01-01; provider-dependent)")
    p_discover.add_argument("--before", metavar="DATE", default=None, help="provider query recipe: append before:DATE (e.g. 2026-12-31; provider-dependent)")
    p_discover.add_argument("--lang", metavar="CODE", default=None, help="provider query recipe: append lang:CODE (e.g. fr; provider-dependent)")
    p_discover.add_argument("--aggressive", action="store_true", help="opt-in HTML search fallback when no provider is configured (best-effort public search-result HTML; may conflict with a search engine's terms; never bypasses challenges/logins; default off)")
    p_discover.add_argument("--preview", type=int, default=0, metavar="N", help="one-command handoff: after discovery, extract contact sheets for the top N eligible video/stream candidates (0-10; default: 0)")
    p_discover.add_argument("--download", type=int, default=0, metavar="N", help="one-command handoff: after discovery, download the top N eligible video/stream candidates (0-10; default: 0)")
    p_discover.add_argument("--out", metavar="DIR", default=None, help="handoff output directory for --preview/--download (default: ./discover-out; previews under previews/, downloads under downloads/)")
    p_discover.add_argument("--timeout", type=float, default=discover.DEFAULT_TIMEOUT, metavar="SECONDS", help=f"per-request timeout in seconds (default: {discover.DEFAULT_TIMEOUT:g})")
    p_discover.add_argument("--delay", type=float, default=discover.DEFAULT_DELAY, metavar="SECONDS", help=f"minimum delay between requests to the same host; 0 disables (default: {discover.DEFAULT_DELAY:g})")
    p_discover.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    p_preview = sub.add_parser(
        "preview",
        help="extract real frames and a contact sheet for visual verification",
        description=(
            "Extract real decoded frames into timestamped JPEGs and a contact sheet, plus mechanical pixel checks "
            "(black/static/low-detail/letterbox). Works on local files, direct media URLs, and yt-dlp-supported video "
            "URLs (downloads up to six short low-resolution preview segments spread across the range, one frame each, "
            "when ffmpeg+yt-dlp are available; falls back to the uploader thumbnail in a separate folder with a clear "
            "warning). The agent/person must still open and inspect the sheet."
        ),
    )
    p_preview.add_argument("targets", nargs="+", metavar="TARGET", help="local video/image file, direct media URL, or yt-dlp-supported video URL")
    p_preview.add_argument("--out", default="previews", help="output directory for contact sheets and frames (default: previews)")
    p_preview.add_argument("--samples", type=int, default=visual.DEFAULT_SAMPLES, metavar="N", help="frames to sample per sheet, 1-12 (default: 6)")
    p_preview.add_argument("--columns", type=int, default=visual.DEFAULT_COLUMNS, metavar="N", help="contact-sheet columns, 1-4 (default: 3)")
    p_preview.add_argument("--frame-width", type=int, default=visual.DEFAULT_FRAME_WIDTH, metavar="PX", help="width of each extracted frame in pixels, 160-960 (default: 320)")
    p_preview.add_argument("--start", type=float, default=None, metavar="SECONDS", help="start of the range to sample (default: beginning)")
    p_preview.add_argument("--end", type=float, default=None, metavar="SECONDS", help="end of the range to sample (default: end of file/video)")
    p_preview.add_argument("--thumbnail-only", action="store_true", help="for URLs, fetch only the uploader thumbnail/poster image and skip low-resolution preview segments")
    p_preview.add_argument("--no-install", action="store_true", help="do not auto-install yt-dlp if missing")
    p_preview.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_preview.set_defaults(func=cmd_preview)
    p_discover.set_defaults(func=cmd_discover)

    p_review = sub.add_parser(
        "review",
        help="record a visual verdict after inspecting a downloaded asset's contact sheet",
        description=(
            "Record the agent/person's visual verdict (pass, reject or uncertain) for a downloaded asset in "
            "sources.json/CREDITS.md. Requires existing visual evidence from a post-download contact sheet or "
            "`sa.py preview`; verifies the contact-sheet sha256 so a review cannot be attached to changed frames."
        ),
    )
    p_review.add_argument("target", metavar="OUT_OR_FILE", help="downloaded media file, or output directory containing sources.json")
    p_review.add_argument("--file", metavar="FILE", default=None, help="asset file name inside sources.json (required when the folder has multiple assets)")
    p_review.add_argument("--verdict", choices=visual.VALID_VERDICTS, required=True, help="visual verdict after inspecting the contact sheet")
    p_review.add_argument("--matches", metavar="TEXT", default=None, help="what the frames actually show (subject/kit/year/angle) when the verdict is pass")
    p_review.add_argument("--issues", metavar="TEXT", default=None, help="visible problems found (wrong entity, watermark, wrong year, blurred/static, bars); needed for reject/uncertain")
    p_review.add_argument("--notes", metavar="TEXT", default=None, help="additional review notes")
    p_review.add_argument("--reviewer", metavar="NAME", default=None, help="reviewer label recorded in the manifest (default: agent)")
    p_review.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_review.set_defaults(func=cmd_review)

    p_doctor = sub.add_parser("doctor", help="check Python, yt-dlp, ffmpeg, optional stock keys and search providers", description="Check the local toolchain plus optional stock-key and search-provider configuration.")
    p_doctor.add_argument("--install", action="store_true", help="install yt-dlp into the cache if it is missing")
    p_doctor.add_argument("--check-stock", action="store_true", help="check optional stock provider keys (environment or project .env) and print the keyless stock-search prompt")
    p_doctor.add_argument("--check-search", action="store_true", help="check optional open-web search provider env vars (environment or project .env) and list configured/unconfigured providers without printing secrets")
    p_doctor.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    with _install_signal_handlers():
        return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())

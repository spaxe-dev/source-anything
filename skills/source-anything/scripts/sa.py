#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""sa.py - proactive find, inspect and download toolkit for Source Anything.

Self-contained (Python 3.9+ standard library, no browser automation):

  find      Search YouTube + keyless open archives, grouped by shot angles.
            Optionally download the best candidates and write provenance.
  download  Download direct media, yt-dlp-supported sites, or media embedded
            in a web page (Open Graph, JSON-LD, <video>, player configs, iframes).
  inspect   Show embedded/direct media candidates on a page without downloading.
  doctor    Check Python, yt-dlp and ffmpeg availability.

yt-dlp is the only external program used for sites that need it. If it is not
installed, sa.py can fetch the official release binary into the user cache.
ffmpeg is optional; it enables merged 1080p downloads and --section clipping.

Source Anything is a sourcing tool only. It grants no licence to any footage.
The user is responsible for determining and obtaining any permissions and for
complying with copyright, platform terms and all applicable law.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import embed  # noqa: E402  (local module next to this script)
import licensing  # noqa: E402
import scout  # noqa: E402

VERSION = "0.2.1"
OPEN_SOURCES = ("wikimedia", "openverse", "archive", "nasa")
ALL_FIND_SOURCES = ("youtube",) + OPEN_SOURCES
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
}
RIGHTS_NOTE = (
    "Licence signal recorded only; Source Anything grants no licence. The user is "
    "responsible for verifying rights, obtaining any needed permissions, and "
    "complying with applicable terms and law."
)
NO_LICENSE = "Not detected — verify on source page; user responsible for clearance"
DETECTED_LICENSE = "Licence link detected on page — verify and follow its terms"
GENERIC_UA = os.environ.get("SOURCE_ANYTHING_UA", f"source-anything/{VERSION} (open-source sourcing tool)")
MEDIA_UA = os.environ.get(
    "SOURCE_ANYTHING_WEB_UA",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
)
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


class DownloadLimitError(RuntimeError):
    """A download exceeded --max-mb and its partial output was removed."""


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


def _probe_duration(path: Any) -> Optional[float]:
    """Read a downloaded file's real duration with ffprobe when available."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        value = float((proc.stdout or "").strip())
        return round(value, 3) if value > 0 else None
    except Exception:  # noqa: BLE001
        return None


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
        lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit code {proc.returncode}"
        raise RuntimeError(detail[:240])
    return entries


def _query_tokens(text: str) -> list[str]:
    stop = {"the", "a", "an", "of", "and", "in", "on", "for", "to", "with", "at", "by", "vs", "v"}
    return [token for token in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(token) > 1 and token not in stop]


def score_candidate(entry: dict, subject: str, angle: Optional[str]) -> float:
    subject_tokens = _query_tokens(subject)
    angle_tokens = _query_tokens(angle or "")
    title = (entry.get("title") or "").lower()
    score = 0.0
    if subject_tokens:
        hits = sum(1 for token in subject_tokens if token in title)
        score += 3.0 * hits
        if hits == 0:
            score -= 2.0
    if angle_tokens:
        score += 1.5 * sum(1 for token in angle_tokens if token in title)
    try:
        views = float(entry.get("views") or 0)
    except (TypeError, ValueError):
        views = 0.0
    if views > 0:
        score += min(2.0, (views ** 0.25) / 8.0)
    duration = entry.get("duration")
    if isinstance(duration, (int, float)):
        if duration < 45:
            score -= 0.7
        elif duration <= 1800:
            score += 0.5
        elif duration <= 3600:
            score -= 0.3
        else:
            score -= 1.5
    if "shorts" in title or "#short" in title:
        score -= 0.5
    if entry.get("verified"):
        score += 1.25
    return score


def rank_candidates(entries: list[dict], subject: str, angle: Optional[str], limit: int, seen: set[str]) -> list[dict]:
    scored = [(score_candidate(entry, subject, angle), entry) for entry in entries]
    scored.sort(key=lambda pair: (pair[0], pair[1].get("views") or 0), reverse=True)
    selected: list[dict] = []
    for score, entry in scored:
        if len(selected) >= limit:
            break
        key = str(entry.get("id") or entry.get("url"))
        if key in seen:
            continue
        seen.add(key)
        item = dict(entry)
        item["score"] = round(score, 3)
        selected.append(item)
    return selected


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


def _request_stream(url: str, referer: Optional[str], timeout: int) -> Any:
    headers = {"User-Agent": MEDIA_UA, "Accept": "*/*"}
    if referer:
        headers["Referer"] = _encode_url(referer)
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


def download_direct(
    media_url: str,
    out_dir: Any,
    *,
    referer: Optional[str] = None,
    source_page: Optional[str] = None,
    title: Optional[str] = None,
    publisher: Optional[str] = None,
    creator: Optional[str] = None,
    license_str: Optional[str] = None,
    license_url: Optional[str] = None,
    license_signal: Optional[dict] = None,
    license_signals: Optional[list[dict]] = None,
    max_mb: int = 0,
    method: str = "direct",
    timeout: int = 30,
    extra: Optional[dict] = None,
    require_extension: bool = True,
) -> dict:
    """Download a direct media URL with urllib only. Returns {entry, path}.

    With ``require_extension=False`` an extensionless URL is accepted when the
    server returns a real media content type (validated by :func:`_validate_media_response`).
    """
    media_url = _encode_url(media_url)
    if not _is_http_url(media_url):
        raise DirectDownloadError("URL must start with http:// or https://", fallback=False)
    if require_extension and not _looks_direct(media_url):
        raise DirectDownloadError("not a direct media URL", fallback=False)

    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        response = _request_stream(media_url, referer, timeout)
    except urllib.error.HTTPError as exc:
        fallback = exc.code in (400, 401, 403, 406, 451)
        status = exc.code
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        raise DirectDownloadError(f"direct download failed: HTTP {status}", fallback=fallback, status=status) from None
    except Exception as exc:  # noqa: BLE001
        raise DirectDownloadError(f"direct download failed: {exc}", fallback=False) from exc

    with response:
        final_url = response.geturl()
        content_type = (response.headers.get_content_type() or "").lower()
        try:
            first = response.read(64 * 1024)
        except Exception as exc:  # noqa: BLE001
            raise DirectDownloadError(f"direct download failed while reading: {exc}", fallback=False) from exc
        _validate_media_response(first, content_type)

        extension = CONTENT_TYPE_EXT.get(content_type)
        if not extension:
            path_ext = Path(urllib.parse.urlsplit(final_url).path).suffix.lower()
            extension = path_ext if path_ext in DIRECT_DOWNLOAD_EXTS else ".mp4"
        if extension in embed.STREAM_EXTS:
            raise DirectDownloadError(
                "URL returned a streaming manifest; use yt-dlp/ffmpeg for HLS/DASH", fallback=True
            )

        cap = int(max_mb) * 1024 * 1024 if max_mb and max_mb > 0 else 0
        length = response.headers.get("Content-Length")
        if cap and length and length.isdigit() and int(length) > cap:
            raise DirectDownloadError(f"file is larger than --max-mb {max_mb}", fallback=False)

        stem_source = title or Path(urllib.parse.urlsplit(final_url).path).stem or "media"
        digest = hashlib.sha1(final_url.encode("utf-8")).hexdigest()[:10]
        filename = f"{slugify(stem_source, 60)}-{digest}{extension}"
        target = target_dir / filename
        part = target.with_name(target.name + ".part")
        total = 0
        try:
            with open(part, "wb") as handle:
                chunk = first
                while chunk:
                    total += len(chunk)
                    if cap and total > cap:
                        raise DirectDownloadError(f"file exceeds --max-mb {max_mb}", fallback=False)
                    handle.write(chunk)
                    chunk = response.read(1024 * 1024)
            if total == 0:
                raise DirectDownloadError("downloaded file is empty", fallback=False)
            part.replace(target)
        except DirectDownloadError:
            try:
                part.unlink()
            except OSError:
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                part.unlink()
            except OSError:
                pass
            raise DirectDownloadError(f"direct download interrupted: {exc}", fallback=False) from exc

    page = source_page or final_url
    host = urllib.parse.urlsplit(page).hostname or ""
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
        "title": title or filename,
        "publisher": publisher or host,
        "creator": creator or publisher or host,
        "license": entry_license,
        "license_url": entry_license_url,
        "rights_note": RIGHTS_NOTE,
        "section": None,
        "method": method,
        "downloaded_at": utc_now(),
        "bytes": total,
        "duration": _probe_duration(target),
    }
    entry.update(structured)
    if extra:
        entry.update(extra)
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


def _remove_new_files(directory: Path, before_names: set[str], keep: Optional[set[str]] = None) -> None:
    """Delete files created in this call; used for partial/failed yt-dlp output."""
    keep = keep or set()
    try:
        current = list(directory.iterdir())
    except OSError:
        return
    for path in current:
        if not path.is_file() or path.name in before_names or path.name in keep:
            continue
        try:
            path.unlink()
        except OSError:
            pass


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


def download_via_ytdlp(
    url: str,
    out_dir: Any,
    *,
    section: Optional[str] = None,
    max_height: int = 1080,
    max_mb: int = 0,
    referer: Optional[str] = None,
    ytdlp: Optional[str] = None,
    allow_install: bool = True,
    source_url: Optional[str] = None,
    timeout: int = 900,
) -> dict:
    """Download with yt-dlp and return one {entry, path} record."""
    binary = ytdlp or find_ytdlp(allow_install=allow_install)
    if not binary:
        raise RuntimeError(
            "yt-dlp is not available. Install it on PATH, set YT_DLP=/path/to/yt-dlp, or allow auto-install."
        )
    if not _is_http_url(url):
        raise RuntimeError("URL must start with http:// or https://")
    target_dir = Path(out_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    section = normalize_section(section)
    ffmpeg = find_ffmpeg()
    if section and not ffmpeg:
        raise RuntimeError("--section needs ffmpeg on PATH (yt-dlp uses it to cut the clip)")
    height = max(144, min(4320, int(max_height or 1080)))
    if ffmpeg:
        fmt = (
            f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={height}]+ba/b[height<={height}]/b"
        )
    else:
        fmt = f"b[height<={height}][ext=mp4]/b[height<={height}]/b"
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
    if max_mb and int(max_mb) > 0:
        command += ["--max-filesize", f"{int(max_mb)}M"]
    if ffmpeg:
        command += ["--merge-output-format", "mp4"]
    if section:
        command += ["--download-sections", f"*{section}", "--force-keyframes-at-cuts"]
    if referer:
        command += ["--referer", _encode_url(referer)]
    command.append(url)

    before_files = {path.name for path in target_dir.iterdir() if path.is_file()}
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired:
        _remove_new_files(target_dir, before_files)
        raise RuntimeError(f"yt-dlp timed out after {timeout}s")
    if proc.returncode != 0:
        _remove_new_files(target_dir, before_files)
        lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
        detail = " | ".join(lines[-3:])[:400] if lines else f"exit code {proc.returncode}"
        raise RuntimeError(f"yt-dlp failed: {detail}")

    file_path = _path_from_ytdlp_stdout(proc.stdout, target_dir)
    if not file_path or not file_path.exists():
        _remove_new_files(target_dir, before_files)
        if max_mb and int(max_mb) > 0:
            raise DownloadLimitError(
                f"download did not complete within --max-mb {max_mb}; removed partial files"
            )
        raise RuntimeError("yt-dlp finished without a completed output file; removed any partial files")

    cap = int(max_mb) * 1024 * 1024 if max_mb and int(max_mb) > 0 else 0
    if cap and file_path.stat().st_size > cap:
        _remove_new_files(target_dir, before_files)
        if file_path.name not in before_files:
            try:
                file_path.unlink()
            except OSError:
                pass
        raise DownloadLimitError(f"downloaded file is larger than --max-mb {max_mb}; removed it")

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
    _remove_new_files(target_dir, before_files, keep={file_path.name})

    signal = licensing.from_ytdlp(info)
    license_signal = _legacy_ytdlp_license_text(signal)
    raw_license_url = info.get("license_url")
    license_url = (
        raw_license_url.strip()
        if isinstance(raw_license_url, str) and raw_license_url.strip()
        else None
    )
    if not license_url and signal.get("url"):
        license_url = signal["url"]

    page_url = info.get("webpage_url") or info.get("original_url") or source_url or url
    entry = {
        "file": file_path.name,
        "source_url": page_url,
        "direct_url": None,
        "title": _one_line(info.get("title")) or file_path.stem,
        "publisher": _one_line(info.get("channel") or info.get("uploader")) or (urllib.parse.urlsplit(url).hostname or ""),
        "creator": _one_line(info.get("uploader") or info.get("channel")),
        "license": license_signal,
        "license_url": license_url,
        "rights_note": RIGHTS_NOTE,
        "section": section,
        "method": "yt-dlp",
        "downloaded_at": utc_now(),
        "bytes": file_path.stat().st_size,
        "duration": _probe_duration(file_path) or info.get("duration"),
        "source_duration": info.get("duration"),
        "id": info.get("id"),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "webpage_url": page_url,
    }
    entry.update(licensing.entry_fields(signal))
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


def write_manifest(out_dir: Any, entries: list[dict]) -> tuple[Path, Path]:
    """Append entries to <out>/sources.json and regenerate CREDITS.md.

    Existing top-level fields are preserved. A valid manifest that does not
    match the expected shape (a dict with an ``assets`` list, or a list) is
    copied to ``sources.json.bak`` before a fresh manifest is written. Writes
    are atomic.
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

    assets.extend(entries)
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
        title = _one_line(asset.get("title")) or "Unknown"
        publisher = _one_line(asset.get("publisher")) or "Unknown"
        creator = _one_line(asset.get("creator"))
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
        if asset.get("direct_url") and asset.get("direct_url") != asset.get("source_url"):
            lines.append(f"- **File URL:** {asset['direct_url']}")
        if asset.get("embedded_url"):
            lines.append(f"- **Embedded player URL:** {asset['embedded_url']}")
        if asset.get("embedded_on") and asset.get("embedded_on") != asset.get("source_url"):
            lines.append(f"- **Embedded on page:** {asset['embedded_on']}")
        if asset.get("angle"):
            lines.append(f"- **Shot type:** {asset['angle']}")
        if asset.get("section"):
            lines.append(f"- **Section:** {asset['section']}")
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
    max_height: int = 1080,
    max_mb: int = 0,
    allow_install: bool = True,
    timeout: int = 900,
) -> list[dict]:
    """Fetch a page, extract embedded media candidates, and download up to `limit`."""
    final_page, html_text = embed.fetch_html(page_url)
    extracted = embed.extract_embedded(html_text, final_page)
    candidates = extracted.get("candidates") or []
    if not candidates:
        raise RuntimeError(
            "no direct media, stream or player iframe found in the page HTML "
            "(the player may need JavaScript; try a direct URL or another source)"
        )
    page_title = extracted.get("title") or urllib.parse.urlsplit(final_page).hostname or "embedded-media"
    page_signal = extracted.get("license") if isinstance(extracted.get("license"), dict) else None
    page_signals = licensing.merge_signals(extracted.get("license_signals"), page_signal)
    license_url = extracted.get("license_url")
    legacy_license_str = DETECTED_LICENSE if (license_url and not page_signal) else None
    target_dir = Path(out_dir).expanduser().resolve()
    host = urllib.parse.urlsplit(final_page).hostname or ""
    limit = max(1, int(limit or 1))
    records: list[dict] = []
    failures: list[str] = []
    ytdlp: Optional[str] = None
    ytdlp_resolved = False

    for candidate in candidates:
        if len(records) >= limit:
            break
        kind = candidate.get("kind")
        candidate_url = candidate.get("url")
        source_label = candidate.get("source") or "embedded"
        if not candidate_url:
            continue
        try:
            if kind == "direct" and not section:
                record = download_direct(
                    candidate_url,
                    target_dir,
                    referer=final_page,
                    source_page=final_page,
                    title=page_title,
                    publisher=host,
                    creator=host,
                    license_str=legacy_license_str,
                    license_url=license_url,
                    license_signal=page_signal,
                    license_signals=page_signals,
                    max_mb=max_mb,
                    method="embedded-direct",
                    extra={
                        "embedded_source": source_label,
                        "embedded_on": final_page,
                        "page_title": page_title,
                    },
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
                    ytdlp=ytdlp,
                    allow_install=False,
                    referer=final_page,
                    source_url=final_page,
                    timeout=timeout,
                )
                entry = record["entry"]
                entry["method"] = "embedded-ytdlp"
                entry["embedded_source"] = source_label
                entry["embedded_on"] = final_page
                entry["embedded_url"] = candidate_url
                entry["page_title"] = page_title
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
                    else:
                        # Keep the platform/yt-dlp primary signal; never overwrite it with a
                        # page-level link. Secondary page signals stay in license_signals.
                        merged = licensing.merge_signals(
                            entry.get("license_signals"), candidate_page_signals
                        )
                        entry["license_signals"] = merged
            records.append(record)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{source_label} ({kind}) {str(candidate_url)[:100]}: {str(exc)[:160]}")

    if not records:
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
    """Recover page-level licence signals when yt-dlp handled an HTML page directly."""
    if entry.get("license_url"):
        return
    extractor = str(entry.get("extractor") or "")
    if extractor in PLATFORM_EXTRACTORS:
        return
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
            )
            entry.update(licensing.entry_fields(derived))
        entry["license_checked_on"] = final_page
        entry.setdefault("embedded_on", final_page)
        return
    if not license_url and not page_signals:
        return
    entry["license_checked_on"] = final_page
    entry.setdefault("embedded_on", final_page)
    if not _entry_has_primary_signal(entry):
        entry.update(licensing.entry_fields(page_signal, page_signals))
        entry["license_url"] = license_url or page_signal.get("url")
        entry["license"] = _legacy_signal_text(page_signal)
        return
    if "license_scope" not in entry:
        # Legacy yt-dlp entry without structured fields: normalize its own text first so the
        # page signal can only ever be recorded as a secondary signal.
        legacy_signal = licensing.from_ytdlp({"license": entry.get("license")})
        if legacy_signal.get("source") == "none":
            legacy_signal = licensing.from_loose(entry.get("license"), entry.get("license_url")) or legacy_signal
        entry.update(licensing.entry_fields(legacy_signal, page_signals))
        return
    entry["license_signals"] = licensing.merge_signals(entry.get("license_signals"), page_signals)


def download_any(
    url: str,
    out_dir: Any,
    *,
    embedded: bool = False,
    section: Optional[str] = None,
    max_height: int = 1080,
    max_mb: int = 0,
    limit: int = 1,
    allow_install: bool = True,
    timeout: int = 900,
) -> list[dict]:
    """Download from a direct URL, a yt-dlp-supported site, or embedded page media."""
    url = _encode_url(url)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("URL must start with http:// or https://")
    section = normalize_section(section)

    if embedded and not _looks_media(url):
        # In pure embedded mode only HTML pages are expected here; direct media
        # URLs (including .jpg/.png) fall through to the direct-download path.
        try:
            return download_embedded_page(
                url,
                out_dir,
                limit=limit,
                section=section,
                max_height=max_height,
                max_mb=max_mb,
                allow_install=allow_install,
                timeout=timeout,
            )
        except embed.NotHtmlError as exc:
            if _is_probable_media_type(exc.content_type):
                try:
                    record = download_direct(
                        url,
                        out_dir,
                        source_page=url,
                        max_mb=max_mb,
                        method="direct",
                        require_extension=False,
                    )
                    return [record]
                except Exception as direct_exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"URL returned {exc.content_type}, but direct download failed: {direct_exc}"
                    ) from direct_exc
            raise RuntimeError(
                f"URL is not an HTML page ({exc.content_type or 'unknown content type'}); "
                "use auto mode for direct media"
            ) from exc

    if _looks_direct(url) and not section:
        try:
            return [download_direct(url, out_dir, source_page=url, max_mb=max_mb, method="direct")]
        except DirectDownloadError as direct_exc:
            if not direct_exc.fallback:
                raise RuntimeError(f"direct download failed: {direct_exc}") from direct_exc
            binary = find_ytdlp(allow_install=allow_install)
            if binary:
                try:
                    return [
                        download_via_ytdlp(
                            url,
                            out_dir,
                            max_height=max_height,
                            max_mb=max_mb,
                            ytdlp=binary,
                            allow_install=False,
                            source_url=url,
                            timeout=timeout,
                        )
                    ]
                except DownloadLimitError as ytdlp_exc:
                    raise RuntimeError(f"download stopped: {ytdlp_exc}") from ytdlp_exc
                except Exception as ytdlp_exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"direct download failed ({direct_exc}); yt-dlp fallback failed ({ytdlp_exc})"
                    ) from ytdlp_exc
            raise RuntimeError(f"direct download failed: {direct_exc}") from direct_exc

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
                ytdlp=ytdlp,
                allow_install=False,
                source_url=url,
                timeout=timeout,
            )
            _enrich_page_license(record["entry"], url)
            return [record]
        except DownloadLimitError:
            raise
        except Exception as exc:  # noqa: BLE001
            ytdlp_error = str(exc)
            if _looks_stream(url) or section:
                raise RuntimeError(f"yt-dlp failed: {ytdlp_error}") from exc
            eprint(f"[sa] yt-dlp could not handle this URL ({ytdlp_error[:160]}); trying embedded HTML extraction ...")

    if _looks_stream(url) or section:
        raise RuntimeError(ytdlp_error or "yt-dlp/ffmpeg is needed for stream URLs and section downloads")

    try:
        return download_embedded_page(
            url,
            out_dir,
            limit=limit,
            section=section,
            max_height=max_height,
            max_mb=max_mb,
            allow_install=allow_install,
            timeout=timeout,
        )
    except embed.NotHtmlError:
        # The URL was actually a direct media endpoint without a media extension.
        try:
            return [
                download_direct(
                    url, out_dir, source_page=url, max_mb=max_mb, method="direct", require_extension=False
                )
            ]
        except Exception as direct_exc:  # noqa: BLE001
            raise RuntimeError(f"URL returned non-HTML content and direct download failed: {direct_exc}") from direct_exc
    except Exception as embedded_exc:  # noqa: BLE001
        message = f"download failed: {embedded_exc}"
        if ytdlp_error:
            message += f" (yt-dlp: {ytdlp_error[:220]})"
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


def _pick_archive_video(identifier: str) -> str:
    meta = scout.get_json("https://archive.org/metadata/" + urllib.parse.quote(identifier, safe=""), timeout=30)
    files = meta.get("files") or []
    candidates: list[tuple[int, str]] = []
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
        candidates.append((score, name))
    if not candidates:
        raise RuntimeError("Internet Archive item has no downloadable video derivative")
    candidates.sort(key=lambda pair: (pair[0], len(pair[1])))
    name = candidates[0][1]
    return "https://archive.org/download/" + urllib.parse.quote(identifier, safe="") + "/" + urllib.parse.quote(name, safe="/")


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
        page_url = str(result.get("page_url") or "")
        match = re.search(r"/details/([^/?#]+)", page_url)
        if not match:
            raise RuntimeError("Internet Archive result has no item identifier")
        identifier = urllib.parse.unquote(match.group(1))
        return _checked_media_url(_pick_archive_video(identifier))
    raise RuntimeError("result has no direct media URL; open the source page")


def download_open_result(
    result: dict,
    out_dir: Any,
    *,
    max_mb: int = 0,
    max_height: int = 1080,
    timeout: int = 900,
    allow_install: bool = True,
) -> dict:
    """Download one scout result (Wikimedia, Openverse, NASA, Internet Archive)."""
    direct = resolve_open_media_url(result)
    source = str(result.get("source") or "open")
    signal = licensing.from_open_source(source, result.get("license"), result.get("license_url"))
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
        method="open-direct",
        require_extension=False,
        extra={
            "open_source": source,
            "open_kind": result.get("kind"),
        },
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
        name = SOURCE_ALIASES.get(raw, raw)
        if name not in ALL_FIND_SOURCES:
            raise argparse.ArgumentTypeError(
                f"unknown source '{raw}' (choose from: {', '.join(ALL_FIND_SOURCES)}, all)"
            )
        if name not in chosen:
            chosen.append(name)
    return [source for source in ALL_FIND_SOURCES if source in chosen]


def _angle_query(subject: str, angle: Optional[str]) -> str:
    return f"{subject} {angle}".strip() if angle else subject


def _filter_open_results(results: list[dict], subject: str) -> list[dict]:
    """Drop open-source hits whose titles ignore the subject, then rank the rest.

    Archive and NASA keyword search match descriptions, which produces noisy
    candidates (a turboprop model for "Lewis Hamilton"). Requiring most subject
    tokens in the title keeps the list focused; title precision decides order.
    scout.py itself stays unfiltered.
    """
    subject_tokens = _query_tokens(subject)
    if not subject_tokens:
        return results
    required = max(1, math.ceil(len(subject_tokens) * 0.6))
    subject_lower = subject.lower()
    scored: list[tuple[float, int, dict]] = []
    for position, item in enumerate(results):
        title = (item.get("title") or "").lower()
        title_tokens = _query_tokens(title)
        hits = sum(1 for token in subject_tokens if token in title_tokens)
        if hits < required:
            continue
        coverage = hits / len(subject_tokens)
        precision = hits / max(1, len(title_tokens))
        phrase = 1.0 if subject_lower in title else 0.0
        scored.append((3.0 * coverage + 2.0 * precision + phrase, position, item))
    scored.sort(key=lambda triple: (-triple[0], triple[1]))
    return [item for _, _, item in scored]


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
    max_duration: int = 1800,
    out_dir: Optional[str] = None,
    max_height: int = 1080,
    max_mb: int = 0,
    allow_install: bool = True,
    timeout: int = 900,
) -> dict:
    subject, auto_shots = split_best_shots_subject(subject_arg)
    if auto_shots and not pack and not angles_arg and not shots:
        shots = True
    pack_name, angles = resolve_angles(pack, angles_arg, shots)
    angles_effective: list[Optional[str]] = list(angles) if angles else [None]
    selected_sources = sources or list(ALL_FIND_SOURCES)
    open_sources = [source for source in selected_sources if source in OPEN_SOURCES]
    do_youtube = "youtube" in selected_sources
    per_angle = max(1, min(10, int(per_angle)))
    open_limit = max(1, min(25, int(open_limit)))
    download_n = max(0, min(20, int(download_n)))
    download_open_n = max(0, min(20, int(download_open_n)))
    max_duration = max(0, int(max_duration or 0))

    errors: list[dict] = []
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

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        open_future = None
        if open_sources:
            open_future = pool.submit(scout.scout, subject, kind, open_sources, open_limit, 10, 1)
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
                        "message": str(exc)[:300],
                    }
                )
                raw_by_angle[angle] = []
        if open_future is not None:
            try:
                open_payload = open_future.result()
                open_payload["results"] = _filter_open_results(open_payload.get("results") or [], subject)
                for item in open_payload.get("errors") or []:
                    label = "open:" + str(item.get("source") or "?")
                    if item.get("kind"):
                        label += "/" + str(item["kind"])
                    errors.append({"source": label, "message": str(item.get("message") or "")[:300]})
            except Exception as exc:  # noqa: BLE001
                open_error = str(exc)[:300]
                errors.append({"source": "open", "message": open_error})

    seen: set[str] = set()
    angle_payloads: list[dict] = []
    for angle in angles_effective:
        candidates = rank_candidates(raw_by_angle.get(angle) or [], subject, angle, per_angle, seen)
        angle_payloads.append(
            {
                "name": angle or "general",
                "query": _angle_query(subject, angle),
                "candidates": candidates,
            }
        )

    payload: dict = {
        "subject": subject,
        "pack": pack_name,
        "sources": selected_sources,
        "youtube_searched": bool(do_youtube and ytdlp),
        "open_searched": bool(open_sources),
        "angles": angle_payloads,
        "open": open_payload,
        "errors": errors,
        "downloads": [],
        "download_errors": [],
    }
    if open_error:
        payload["open_error"] = open_error

    if download_n <= 0 and download_open_n <= 0:
        return payload

    if out_dir:
        target_dir = Path(out_dir).expanduser().resolve()
    else:
        target_dir = (Path.cwd() / "footage" / (slugify(subject) or "subject")).resolve()
    payload["out_dir"] = str(target_dir)
    manifest_entries: list[dict] = []
    download_log: list[dict] = []
    download_errors: list[dict] = []

    if download_n > 0:
        if not do_youtube:
            download_errors.append({"source": "youtube", "message": "download skipped: YouTube is not in --sources"})
        elif not ytdlp:
            download_errors.append({"source": "youtube", "message": "download skipped: yt-dlp is not available"})
        else:
            for angle_obj in angle_payloads:
                obtained = 0
                if not angle_obj["candidates"]:
                    download_errors.append(
                        {"source": "youtube", "angle": angle_obj["name"], "message": "no candidates to download"}
                    )
                    continue
                skipped_long = 0
                for candidate in angle_obj["candidates"]:
                    if obtained >= download_n:
                        break
                    duration = candidate.get("duration")
                    if max_duration and isinstance(duration, (int, float)) and duration > max_duration:
                        skipped_long += 1
                        continue
                    try:
                        record = download_via_ytdlp(
                            candidate["url"],
                            target_dir,
                            max_height=max_height,
                            max_mb=max_mb,
                            ytdlp=ytdlp,
                            allow_install=False,
                            source_url=candidate["url"],
                            timeout=timeout,
                        )
                        record["entry"]["angle"] = angle_obj["name"]
                        manifest_entries.append(record["entry"])
                        download_log.append({"angle": angle_obj["name"], **record})
                        obtained += 1
                    except Exception as exc:  # noqa: BLE001
                        download_errors.append(
                            {
                                "source": "youtube",
                                "angle": angle_obj["name"],
                                "url": candidate.get("url"),
                                "message": str(exc)[:300],
                            }
                        )
                if skipped_long:
                    download_errors.append(
                        {
                            "source": "youtube",
                            "angle": angle_obj["name"],
                            "message": f"skipped {skipped_long} candidate(s) longer than --max-duration {max_duration}s",
                        }
                    )

    if download_open_n > 0 and not open_payload:
        download_errors.append({"source": "open", "message": "download skipped: no open sources selected"})

    if download_open_n > 0 and open_payload:
        obtained = 0
        results = open_payload.get("results") or []
        if not results:
            download_errors.append({"source": "open", "message": "no open-source candidates to download"})
        for result in results:
            if obtained >= download_open_n:
                break
            try:
                record = download_open_result(
                    result,
                    target_dir,
                    max_mb=max_mb,
                    max_height=max_height,
                    timeout=timeout,
                    allow_install=allow_install,
                )
                record["entry"]["angle"] = f"open:{result.get('source')}"
                manifest_entries.append(record["entry"])
                download_log.append({"angle": f"open:{result.get('source')}", **record})
                obtained += 1
            except Exception as exc:  # noqa: BLE001
                download_errors.append(
                    {
                        "source": result.get("source") or "open",
                        "url": result.get("page_url"),
                        "message": str(exc)[:300],
                    }
                )

    payload["downloads"] = download_log
    payload["download_errors"] = download_errors
    if manifest_entries:
        try:
            manifest_path, credits_path = write_manifest(target_dir, manifest_entries)
        except Exception as exc:  # noqa: BLE001
            download_errors.append(
                {
                    "source": "manifest",
                    "message": f"files were downloaded to {target_dir}, but writing sources.json/CREDITS.md failed: {exc}",
                }
            )
        else:
            payload["manifest"] = str(manifest_path)
            payload["credits"] = str(credits_path)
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
        lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
        return {"error": (lines[-1] if lines else f"exit code {proc.returncode}")[:240]}
    return {
        "title": info.get("title"),
        "uploader": info.get("uploader") or info.get("channel"),
        "duration": info.get("duration"),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "license": info.get("license"),
        "license_signal": licensing.from_ytdlp(info),
        "webpage_url": info.get("webpage_url") or url,
        "formats": len(info.get("formats") or []),
    }


def inspect_urls(urls: list[str], probe_ytdlp: bool = True) -> list[dict]:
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
        else:
            try:
                final_url, html_text = embed.fetch_html(url)
                report["final_url"] = final_url
                extracted = embed.extract_embedded(html_text, final_url)
                report["title"] = extracted.get("title")
                report["license_url"] = extracted.get("license_url")
                report["license"] = extracted.get("license")
                report["license_signals"] = extracted.get("license_signals") or []
                report["candidates"] = extracted.get("candidates") or []
                if not report["candidates"]:
                    report["note"] = (
                        "No media found in the page HTML (the player may be JavaScript-only); "
                        "yt-dlp may still support this URL."
                    )
            except embed.NotHtmlError as exc:
                report["final_url"] = exc.final_url or url
                report["note"] = f"URL returned {exc.content_type or 'non-HTML'} content; treat it as a direct media URL."
            except Exception as exc:  # noqa: BLE001
                report["error"] = str(exc)[:300]
        if ytdlp:
            report["yt_dlp"] = ytdlp_probe(ytdlp, url)
        reports.append(report)
    return reports


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_download_markdown(payload: dict) -> str:
    lines: list[str] = []
    downloads = payload.get("downloads") or []
    errors = payload.get("errors") or []
    if downloads:
        lines.append(f"Downloaded **{len(downloads)}** file(s) to `{payload.get('out_dir')}`.")
        lines.append("")
        for item in downloads:
            entry = item.get("entry") or {}
            lines.append(f"- `{item.get('path')}` — {_one_line(entry.get('title'))} — licence signal: {_one_line(entry.get('license'))}")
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
        if report.get("license_url"):
            lines.append(f"- Licence link detected: {report['license_url']}")
        primary = report.get("license")
        if isinstance(primary, dict):
            lines.append(
                f"- Licence signal: {licensing.describe_signal(primary)} "
                f"(source: {primary.get('source') or 'unknown'})"
            )
            if primary.get("reason"):
                lines.append(f"  Evidence: {primary['reason']}")
            extras = licensing.merge_signals(report.get("license_signals"), primary)[1:]
            for extra in extras:
                lines.append(
                    f"  Also recorded: {licensing.describe_signal(extra)} "
                    f"(source: {extra.get('source') or 'unknown'})"
                )
        if report.get("note"):
            lines.append(f"- Note: {report['note']}")
        if report.get("error"):
            lines.append(f"- Error: {report['error']}")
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
    if summary_parts:
        lines.append("Found " + " and ".join(summary_parts) + ".")
    else:
        lines.append("No search source completed; see Notes and errors below.")
    lines.append("")
    if youtube_searched:
        for angle in angles:
            candidates = angle.get("candidates") or []
            label = angle.get("name") or "general"
            lines.append(f"### {'Top results' if label == 'general' else 'Shot type: ' + label} ({len(candidates)})")
            lines.append("")
            for number, candidate in enumerate(candidates, 1):
                meta = [
                    candidate.get("channel") or "unknown channel",
                    human_duration(candidate.get("duration")),
                    f"{human_count(candidate.get('views'))} views",
                ]
                lines.append(f"{number}. {_one_line(candidate.get('title'))} — {' · '.join(meta)}")
                lines.append(f"   {candidate.get('url')}")
            if not candidates:
                lines.append("_No candidates._")
            lines.append("")
    if open_results:
        lines.append("### Open sources")
        lines.append("")
        source_names = {
            "wikimedia": "Wikimedia Commons",
            "openverse": "Openverse",
            "archive": "Internet Archive",
            "nasa": "NASA Image and Video Library",
        }
        for source in ("wikimedia", "openverse", "archive", "nasa"):
            group = [item for item in open_results if item.get("source") == source]
            if not group:
                continue
            lines.append(f"**{source_names[source]}** ({len(group)})")
            for number, item in enumerate(group, 1):
                meta = [item.get("kind") or "media", item.get("license") or "unknown"]
                if item.get("author"):
                    meta.append(_one_line(item["author"], 60))
                lines.append(f"{number}. {_one_line(item.get('title'))} — {' · '.join(meta)}")
                lines.append(f"   {item.get('page_url')}")
            lines.append("")
    downloads = payload.get("downloads") or []
    if downloads:
        lines.append(f"### Downloaded ({len(downloads)}) → {payload.get('out_dir')}")
        lines.append("")
        for item in downloads:
            entry = item.get("entry") or {}
            lines.append(f"- `{item.get('path')}` — [{item.get('angle')}] {_one_line(entry.get('title'))}")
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
            allow_install=not args.no_install,
        )
    except ValueError as exc:
        eprint(f"[sa] {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001
        eprint(f"[sa] find failed: {exc}")
        return 1
    if args.json:
        print_json(payload)
    else:
        print(render_find_markdown(payload))
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    target_dir = Path(args.out).expanduser().resolve()
    all_records: list[dict] = []
    errors: list[dict] = []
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
                limit=args.limit,
                allow_install=not args.no_install,
            )
            all_records.extend(records)
            for record in records:
                eprint(f"[sa] saved {record['path']}")
        except Exception as exc:  # noqa: BLE001
            errors.append({"url": url, "message": str(exc)[:400]})
            eprint(f"[sa] failed: {exc}")
    payload: dict = {
        "downloads": all_records,
        "errors": errors,
        "out_dir": str(target_dir),
    }
    manifest_failed = False
    if all_records:
        try:
            manifest_path, credits_path = write_manifest(target_dir, [record["entry"] for record in all_records])
        except Exception as exc:  # noqa: BLE001
            manifest_failed = True
            errors.append(
                {
                    "url": "",
                    "message": f"files were downloaded to {target_dir}, but writing sources.json/CREDITS.md failed: {exc}",
                }
            )
        else:
            payload["manifest"] = str(manifest_path)
            payload["credits"] = str(credits_path)
            payload["out_dir"] = str(manifest_path.parent)
    if args.json:
        print_json(payload)
    else:
        print(render_download_markdown(payload))
    return 0 if (all_records and not manifest_failed) else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    reports = inspect_urls(args.urls)
    if args.json:
        print_json({"pages": reports})
    else:
        print(render_inspect_markdown(reports))
    if reports and all(report.get("error") for report in reports):
        return 1
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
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
    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    pack_list = ", ".join(sorted(PACKS))
    epilog = (
        "Shot packs for `find --pack`:\n"
        + "\n".join(f"  {name:<18} {', '.join(angles)}" for name, angles in PACKS.items())
        + "\n\nExamples:\n"
        "  sa.py find \"Lewis Hamilton\" --pack motorsport --download 2\n"
        "  sa.py find \"Lewis Hamilton's best shots\" --pack motorsport --per-angle 3\n"
        "  sa.py find \"cricket world cup final\" --pack cricket --download 1 --download-open 2\n"
        "  sa.py inspect https://example.com/article\n"
        "  sa.py download https://www.youtube.com/watch?v=ID --section 00:04:25-00:04:43\n"
        "  sa.py download https://example.com/article --embedded\n"
        "  sa.py doctor --install\n"
    )
    parser = argparse.ArgumentParser(
        prog="sa.py",
        description=(
            "Find, inspect and download footage from YouTube, open archives and embedded web players. "
            "Self-contained Python; yt-dlp is auto-provisioned if missing; ffmpeg is optional. "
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
    p_find.add_argument("--sources", type=parse_find_sources, default=list(ALL_FIND_SOURCES), metavar="LIST", help="comma-separated: youtube,wikimedia,openverse,archive,nasa or all (default: all)")
    p_find.add_argument("--per-angle", type=int, default=3, metavar="N", help="YouTube candidates returned per shot angle (default: 3)")
    p_find.add_argument("--open-limit", type=int, default=5, metavar="N", help="candidates returned per open source (default: 5)")
    p_find.add_argument("--download", type=int, default=0, metavar="N", help="download up to N YouTube candidates per shot angle")
    p_find.add_argument("--download-open", type=int, default=0, metavar="N", help="download up to N open-source results")
    p_find.add_argument("--max-duration", type=int, default=1800, metavar="SECONDS", help="skip YouTube candidates longer than this when downloading; 0 = no limit (default: 1800)")
    p_find.add_argument("--out", help="output directory (default for downloads: footage/<subject>)")
    p_find.add_argument("--max-height", type=int, default=1080, metavar="P", help="max video height for yt-dlp downloads (default: 1080)")
    p_find.add_argument("--max-mb", type=int, default=0, metavar="N", help="max file size in MB for direct downloads; 0 = unlimited (default: 0)")
    p_find.add_argument("--no-install", action="store_true", help="do not auto-install yt-dlp if missing")
    p_find.add_argument("--json", action="store_true", help="emit machine-readable JSON (downloads go to stderr)")
    p_find.set_defaults(func=cmd_find)

    p_download = sub.add_parser(
        "download",
        help="download direct media, yt-dlp-supported URLs, or media embedded in a page",
        description="Download footage. Auto mode handles direct files, yt-dlp-supported sites and embedded-page fallback.",
    )
    p_download.add_argument("urls", nargs="+", metavar="URL", help="page or direct media URL")
    p_download.add_argument("--out", default="downloads", help="output directory (default: downloads)")
    p_download.add_argument("--embedded", action="store_true", help="parse the page HTML for embedded media instead of letting yt-dlp handle the page URL first")
    p_download.add_argument("--section", metavar="START-END", help="download only this time range (needs ffmpeg), e.g. 00:04:25-00:04:43")
    p_download.add_argument("--max-height", type=int, default=1080, metavar="P", help="max video height for yt-dlp downloads (default: 1080)")
    p_download.add_argument("--max-mb", type=int, default=0, metavar="N", help="max file size in MB for direct downloads; 0 = unlimited (default: 0)")
    p_download.add_argument("--limit", type=int, default=1, metavar="N", help="with --embedded, download up to N embedded candidates (default: 1)")
    p_download.add_argument("--no-install", action="store_true", help="do not auto-install yt-dlp if missing")
    p_download.add_argument("--json", action="store_true", help="emit machine-readable JSON (progress goes to stderr)")
    p_download.set_defaults(func=cmd_download)

    p_inspect = sub.add_parser(
        "inspect",
        help="list embedded/direct media candidates on a page without downloading",
        description="Inspect a page's HTML for embedded/direct media candidates and licence links (no browser automation).",
    )
    p_inspect.add_argument("urls", nargs="+", metavar="URL")
    p_inspect.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_inspect.set_defaults(func=cmd_inspect)

    p_doctor = sub.add_parser("doctor", help="check Python, yt-dlp and ffmpeg availability", description="Check the local toolchain.")
    p_doctor.add_argument("--install", action="store_true", help="install yt-dlp into the cache if it is missing")
    p_doctor.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p_doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())

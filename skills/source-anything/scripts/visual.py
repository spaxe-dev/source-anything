#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Frame-based visual evidence and pixel-level checks for Source Anything.

The CLI cannot semantically identify people, teams, years, products, logos or
watermarks in frames. It can, however, extract real decoded frames with ffmpeg,
build a contact sheet, measure objective pixel properties (blank/black, static,
low detail, letterbox/pillarbox) and record a review verdict once an agent or
person has actually viewed that sheet.

This module provides the frame extraction, contact-sheet, mechanical analysis,
thumbnail fetching and review-record helpers used by ``sa.py preview``,
``sa.py review`` and automatic post-download contact sheets. It is standard
library only; ffmpeg/ffprobe are optional external tools.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

VISUAL_VERSION = 1
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif"}
DEFAULT_SAMPLES = 6
DEFAULT_COLUMNS = 3
DEFAULT_FRAME_WIDTH = 320
MAX_SAMPLES = 12
MAX_COLUMNS = 4
MIN_FRAME_WIDTH = 160
MAX_FRAME_WIDTH = 960

ANALYSIS_WIDTH = 96
ANALYSIS_HEIGHT = 54
MAX_ANALYSIS_FRAMES = 24
ANALYSIS_DARK_THRESHOLD = 12.0
ANALYSIS_DETAIL_THRESHOLD = 1.5
ANALYSIS_STATIC_MOTION_THRESHOLD = 0.35
ANALYSIS_STATIC_RATIO_THRESHOLD = 0.8
ANALYSIS_BAR_THRESHOLD_PCT = 8.0
FRAME_SIGNATURE_GRID = 8
FRAME_NEAR_DUPLICATE_DIFF = 10.0
FRAME_SAME_SHOT_WARN_DIFF = 18.0
FRAME_SAME_SHOT_LOW_INFO_MAX_GAP = 10.0
FRAME_LOW_DETAIL_THRESHOLD = 3.0
FRAME_LOW_ENTROPY_THRESHOLD = 2.6
FRAME_BLANK_BRIGHTNESS = 12.0
FRAME_BLANK_CONTRAST = 12.0
FRAME_SEVERE_ENTROPY = 1.0

THUMBNAIL_UA = "source-anything (open-source agent skill; visual frame preview)"
THUMBNAIL_MAX_BYTES = 8_000_000
VALID_VERDICTS = ("pass", "reject", "uncertain")


class VisualError(RuntimeError):
    """A visual-evidence or review step could not be completed."""


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _one_line(text: Any, max_len: int = 240) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_len and len(value) > max_len:
        value = value[: max_len - 1].rstrip() + "…"
    return value


def slugify(text: Any, max_len: int = 60) -> str:
    raw = str(text or "")
    ascii_text = "".join(ch if ord(ch) < 128 else "-" for ch in raw).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:max_len].strip("-") or "media"


def visual_slug(value: Any, *, max_len: int = 60) -> str:
    """Deterministic folder name for one preview target / downloaded file."""
    text = str(value or "media")
    base = slugify(text, max_len=max(12, max_len - 7))
    digest = hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:6]
    return f"{base}-{digest}"


def timecode(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    try:
        total = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return None
    hours = int(total // 3600)
    minutes = int((total % 3600) // 60)
    secs = total % 60
    return f"{hours:02d}:{minutes:02d}:{secs:05.2f}"


def sha256_file(path: Any, chunk_size: int = 1_048_576) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _rel_path(path: Path, base_dir: Optional[Path]) -> str:
    resolved = path.expanduser().resolve()
    if base_dir is not None:
        try:
            return resolved.relative_to(Path(base_dir).expanduser().resolve()).as_posix()
        except ValueError:
            pass
    return str(resolved)


def find_ffmpeg(ffmpeg: Optional[str] = None) -> Optional[str]:
    if ffmpeg:
        return str(ffmpeg)
    return shutil.which("ffmpeg")


def find_ffprobe(ffprobe: Optional[str] = None) -> Optional[str]:
    if ffprobe:
        return str(ffprobe)
    return shutil.which("ffprobe")


def _stderr_summary(stderr: Any, max_len: int = 240) -> str:
    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", errors="replace")
    else:
        text = str(stderr or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return _one_line(lines[-1] if lines else "", max_len)


def _run(command: Sequence[str], *, timeout: int, binary: bool = False) -> Tuple[int, Any, Any]:
    """Run a bounded subprocess and return (returncode, stdout, stderr)."""
    kwargs: Dict[str, Any] = {
        "capture_output": True,
        "timeout": timeout,
    }
    if not binary:
        kwargs.update({"text": True, "encoding": "utf-8", "errors": "replace"})
    try:
        proc = subprocess.run(list(command), **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise VisualError(f"{Path(str(command[0])).name} timed out after {timeout}s") from exc
    except OSError as exc:
        raise VisualError(f"could not run {Path(str(command[0])).name}: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _reject_remote_unsupported(source: str) -> None:
    parts = urllib.parse.urlsplit(source)
    if parts.scheme in ("http", "https"):
        return
    if parts.scheme and len(parts.scheme) > 1:
        raise VisualError(f"unsupported source scheme '{parts.scheme}' (only local files and http/https URLs)")


def _source_text(source: Any) -> str:
    if isinstance(source, Path):
        return str(source.expanduser())
    text = str(source)
    if urllib.parse.urlsplit(text).scheme:
        return text
    return os.path.expanduser(text)


# --------------------------------------------------------------------------
# probing and decoding
# --------------------------------------------------------------------------

def probe_media(source: Any, *, ffprobe: Optional[str] = None, timeout: int = 30) -> Dict[str, Any]:
    """Probe decoded stream dimensions, duration and codecs with ffprobe."""
    binary = find_ffprobe(ffprobe)
    if not binary:
        raise VisualError("ffprobe is not on PATH; install ffmpeg/ffprobe to extract frame evidence")
    src = _source_text(source)
    _reject_remote_unsupported(src)
    if not urllib.parse.urlsplit(src).scheme and not Path(src).expanduser().is_file():
        raise VisualError(f"media file not found: {src}")
    command = [
        binary,
        "-v",
        "error",
        "-show_entries",
        "format=duration,format_name,size:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,duration:stream_disposition=attached_pic",
        "-of",
        "json",
        src,
    ]
    code, stdout, stderr = _run(command, timeout=timeout)
    if code != 0:
        detail = _stderr_summary(stderr) or f"ffprobe exited {code}"
        raise VisualError(f"ffprobe could not read {Path(src).name or src}: {detail}")
    try:
        data = json.loads(stdout or "{}")
    except (TypeError, ValueError) as exc:
        raise VisualError(f"ffprobe returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise VisualError("ffprobe returned an unexpected payload")
    video_stream: Optional[Dict[str, Any]] = None
    audio_codec: Optional[str] = None
    for stream in data.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        kind = str(stream.get("codec_type") or "").lower()
        disposition = stream.get("disposition") or {}
        attached = bool(isinstance(disposition, dict) and disposition.get("attached_pic"))
        if kind == "video" and not attached and video_stream is None:
            video_stream = stream
        elif kind == "audio" and audio_codec is None:
            audio_codec = str(stream.get("codec_name") or "").lower() or None
    if video_stream is None:
        for stream in data.get("streams") or []:
            if isinstance(stream, dict) and str(stream.get("codec_type") or "").lower() == "video":
                video_stream = stream
                break
    if video_stream is None:
        raise VisualError(f"no decodable video stream found in {Path(src).name or src}")
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}

    def _as_float(value: Any) -> Optional[float]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) and number > 0 else None

    def _as_int(value: Any) -> Optional[int]:
        try:
            number = int(float(value))
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    duration = _as_float(fmt.get("duration"))
    if duration is None:
        duration = _as_float(video_stream.get("duration"))
    result: Dict[str, Any] = {
        "width": _as_int(video_stream.get("width")),
        "height": _as_int(video_stream.get("height")),
        "duration": round(duration, 3) if duration is not None else None,
        "video_codec": str(video_stream.get("codec_name") or "").lower() or None,
        "audio_codec": audio_codec,
        "r_frame_rate": video_stream.get("r_frame_rate") or video_stream.get("avg_frame_rate"),
        "format": fmt.get("format_name"),
        "size_bytes": _as_int(fmt.get("size")),
    }
    return result


def is_image_source(source: Any) -> bool:
    src = _source_text(source)
    if urllib.parse.urlsplit(src).scheme in ("http", "https"):
        suffix = Path(urllib.parse.urlsplit(src).path).suffix.lower()
    else:
        suffix = Path(src).suffix.lower()
    return suffix in IMAGE_EXTS


def extract_frame(
    source: Any,
    dest: Path,
    timestamp: Optional[float],
    *,
    ffmpeg: Optional[str] = None,
    frame_width: int = DEFAULT_FRAME_WIDTH,
    timeout: int = 60,
) -> None:
    """Extract one scaled JPEG frame from source at timestamp (None = first frame)."""
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        raise VisualError("ffmpeg is not on PATH; install ffmpeg/ffprobe to extract frame evidence")
    src = _source_text(source)
    _reject_remote_unsupported(src)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        dest.unlink()
    except OSError:
        pass
    command = [binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if timestamp is not None:
        command += ["-ss", f"{max(0.0, float(timestamp)):.3f}"]
    command += [
        "-i",
        src,
        "-frames:v",
        "1",
        "-vf",
        f"scale={int(frame_width)}:-2:flags=lanczos",
        "-q:v",
        "3",
        str(dest),
    ]
    code, _stdout, stderr = _run(command, timeout=timeout)
    if code != 0 or not dest.is_file() or dest.stat().st_size == 0:
        detail = _stderr_summary(stderr) or f"ffmpeg exited {code} without writing a frame"
        try:
            dest.unlink()
        except OSError:
            pass
        raise VisualError(f"frame extraction failed at {timecode(timestamp) or 'first frame'}: {detail}")


def tile_frames(
    frame_dir: Path,
    count: int,
    sheet_path: Path,
    *,
    columns: int = DEFAULT_COLUMNS,
    ffmpeg: Optional[str] = None,
    timeout: int = 60,
) -> int:
    """Tile sequential frame-01.jpg... files into one contact sheet; return rows."""
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        raise VisualError("ffmpeg is not on PATH; install ffmpeg/ffprobe to build a contact sheet")
    if count <= 0:
        raise VisualError("no frames were extracted for the contact sheet")
    columns = max(1, min(MAX_COLUMNS, int(columns)))
    rows = max(1, int(math.ceil(count / float(columns))))
    try:
        sheet_path.unlink()
    except OSError:
        pass
    command = [
        binary,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-framerate",
        "1",
        "-start_number",
        "1",
        "-i",
        str(frame_dir / "frame-%02d.jpg"),
        "-vf",
        f"tile={columns}x{rows}:padding=8:margin=8:color=0x1c1c1c",
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(sheet_path),
    ]
    code, _stdout, stderr = _run(command, timeout=timeout)
    if code != 0 or not sheet_path.is_file() or sheet_path.stat().st_size == 0:
        detail = _stderr_summary(stderr) or f"ffmpeg exited {code} without writing a contact sheet"
        raise VisualError(f"contact-sheet build failed: {detail}")
    return rows


# --------------------------------------------------------------------------
# mechanical pixel checks
# --------------------------------------------------------------------------

def analyze_pixels(
    source: Any,
    *,
    start: Optional[float] = None,
    end: Optional[float] = None,
    duration: Optional[float] = None,
    is_image: bool = False,
    ffmpeg: Optional[str] = None,
    ffprobe: Optional[str] = None,
    max_frames: int = MAX_ANALYSIS_FRAMES,
    timeout: int = 90,
) -> Dict[str, Any]:
    """Decode sampled luma pixels and measure objective visual properties.

    These are mechanical checks on real decoded frames (not metadata): mean
    brightness/contrast, dark-frame ratio, edge/detail energy, inter-frame
    motion, and black letterbox/pillarbox bars. They cannot identify the subject
    or judge relevance; use a contact-sheet review for that.
    """
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        return {"available": False, "reason": "ffmpeg is not on PATH"}
    src = _source_text(source)
    _reject_remote_unsupported(src)
    width, height = ANALYSIS_WIDTH, ANALYSIS_HEIGHT
    limit = max(1, min(MAX_ANALYSIS_FRAMES, int(max_frames or MAX_ANALYSIS_FRAMES)))
    span = None
    if not is_image:
        probed_duration = duration
        if probed_duration is None:
            try:
                probed_duration = probe_media(src, ffprobe=ffprobe, timeout=30).get("duration")
            except VisualError as exc:
                return {"available": False, "reason": _one_line(exc, 200)}
        span_start = max(0.0, float(start or 0.0))
        span_end = float(end) if end is not None else float(probed_duration or 0.0)
        if probed_duration is not None:
            span_end = min(span_end, float(probed_duration)) if span_end > 0 else float(probed_duration)
        if span_end <= span_start:
            if probed_duration is None:
                return {"available": False, "reason": "duration unknown; cannot sample pixels"}
            span_end = float(probed_duration)
        span = max(0.05, span_end - span_start)
    command = [binary, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if is_image:
        vf = f"scale={width}:{height}:flags=area,format=gray"
        command += ["-i", src, "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "-"]
    else:
        rate = max(0.25, min(8.0, limit / max(span or 1.0, 0.25)))
        vf = f"fps={rate:.4f},scale={width}:{height}:flags=area,format=gray"
        command += [
            "-ss",
            f"{max(0.0, float(start or 0.0)):.3f}",
            "-i",
            src,
            "-t",
            f"{span:.3f}",
            "-vf",
            vf,
            "-frames:v",
            str(limit),
            "-f",
            "rawvideo",
            "-",
        ]
    try:
        code, raw, stderr = _run(command, timeout=timeout, binary=True)
    except VisualError as exc:
        return {"available": False, "reason": _one_line(exc, 200)}
    if isinstance(raw, str):
        raw = raw.encode("latin-1", errors="replace")
    if code != 0:
        detail = _stderr_summary(stderr) or f"ffmpeg exited {code}"
        return {"available": False, "reason": f"pixel analysis decode failed: {detail}"}
    frame_size = width * height
    frame_count = min(limit, len(raw) // frame_size)
    if frame_count <= 0:
        return {"available": False, "reason": "ffmpeg decoded no raw frames for analysis"}
    frames = [raw[index * frame_size : (index + 1) * frame_size] for index in range(frame_count)]

    brightness: List[float] = []
    contrast: List[float] = []
    details: List[float] = []
    row_sums = [[] for _ in range(height)]
    col_sums = [[] for _ in range(width)]
    row_totals = [[0] * height for _ in range(frame_count)]
    col_totals = [[0] * width for _ in range(frame_count)]
    for frame_index, frame in enumerate(frames):
        total = sum(frame)
        mean = total / float(frame_size)
        variance = sum((value - mean) ** 2 for value in frame) / float(frame_size)
        brightness.append(mean)
        contrast.append(math.sqrt(variance))
        horizontal = 0
        for y in range(height):
            row = frame[y * width : (y + 1) * width]
            row_totals[frame_index][y] = sum(row)
            horizontal += sum(abs(row[x + 1] - row[x]) for x in range(width - 1))
        vertical = 0
        for y in range(height - 1):
            upper = frame[y * width : (y + 1) * width]
            lower = frame[(y + 1) * width : (y + 2) * width]
            vertical += sum(abs(lower[x] - upper[x]) for x in range(width))
        for x in range(width):
            col_totals[frame_index][x] = sum(frame[y * width + x] for y in range(height))
        detail = (horizontal + vertical) / float((width - 1) * height + (height - 1) * width)
        details.append(detail)
    for y in range(height):
        row_sums[y] = [row_totals[frame_index][y] for frame_index in range(frame_count)]
    for x in range(width):
        col_sums[x] = [col_totals[frame_index][x] for frame_index in range(frame_count)]

    motion_diffs: List[float] = []
    for index in range(1, frame_count):
        previous, current = frames[index - 1], frames[index]
        if previous == current:
            motion_diffs.append(0.0)
        else:
            motion_diffs.append(
                sum(abs(a - b) for a, b in zip(previous, current)) / float(frame_size)
            )
    mean_motion = sum(motion_diffs) / len(motion_diffs) if motion_diffs else 0.0
    static_transitions = sum(1 for diff in motion_diffs if diff < ANALYSIS_STATIC_MOTION_THRESHOLD)
    static_ratio = (static_transitions / len(motion_diffs)) if motion_diffs else 0.0

    row_means = [
        sum(values) / float(frame_count * width) for values in row_sums
    ]
    col_means = [
        sum(values) / float(frame_count * height) for values in col_sums
    ]
    top_bars = 0
    for mean in row_means:
        if mean < ANALYSIS_DARK_THRESHOLD:
            top_bars += 1
        else:
            break
    bottom_bars = 0
    for mean in reversed(row_means):
        if mean < ANALYSIS_DARK_THRESHOLD:
            bottom_bars += 1
        else:
            break
    left_bars = 0
    for mean in col_means:
        if mean < ANALYSIS_DARK_THRESHOLD:
            left_bars += 1
        else:
            break
    right_bars = 0
    for mean in reversed(col_means):
        if mean < ANALYSIS_DARK_THRESHOLD:
            right_bars += 1
        else:
            break
    mean_brightness = sum(brightness) / len(brightness)
    brightness_std = sum(contrast) / len(contrast)
    dark_ratio = sum(1 for value in brightness if value < ANALYSIS_DARK_THRESHOLD) / float(frame_count)
    if dark_ratio >= 0.8:
        # An entirely dark clip is already reported as blank/black; do not also
        # describe every edge as letterbox/pillarbox bars.
        top_bars = bottom_bars = left_bars = right_bars = 0
    letterbox_pct = 100.0 * (top_bars + bottom_bars) / float(height)
    pillarbox_pct = 100.0 * (left_bars + right_bars) / float(width)
    mean_detail = sum(details) / len(details)
    warnings: List[str] = []
    if dark_ratio >= 0.8:
        warnings.append(f"mostly dark/black frames ({dark_ratio * 100:.0f}% below luma {int(ANALYSIS_DARK_THRESHOLD)})")
    if mean_detail < ANALYSIS_DETAIL_THRESHOLD:
        warnings.append("very low pixel detail (possible blank, blurred or static card)")
    if frame_count >= 3 and mean_motion < ANALYSIS_STATIC_MOTION_THRESHOLD and static_ratio >= ANALYSIS_STATIC_RATIO_THRESHOLD:
        warnings.append("near-static frame sequence (possible freeze/static image)")
    if letterbox_pct >= ANALYSIS_BAR_THRESHOLD_PCT:
        warnings.append(f"letterbox bars detected (~{letterbox_pct:.0f}% of frame height)")
    if pillarbox_pct >= ANALYSIS_BAR_THRESHOLD_PCT:
        warnings.append(f"pillarbox bars detected (~{pillarbox_pct:.0f}% of frame width)")
    return {
        "available": True,
        "method": "ffmpeg raw greyscale pixel analysis",
        "analysis_size": f"{width}x{height}",
        "frames_analyzed": frame_count,
        "mean_brightness": round(mean_brightness, 2),
        "brightness_std": round(brightness_std, 2),
        "min_frame_brightness": round(min(brightness), 2),
        "max_frame_brightness": round(max(brightness), 2),
        "dark_frame_ratio": round(dark_ratio, 3),
        "mean_detail": round(mean_detail, 2),
        "mean_motion": round(mean_motion, 3),
        "static_frame_ratio": round(static_ratio, 3),
        "letterbox_top_rows": top_bars,
        "letterbox_bottom_rows": bottom_bars,
        "letterbox_pct": round(letterbox_pct, 1),
        "pillarbox_left_cols": left_bars,
        "pillarbox_right_cols": right_bars,
        "pillarbox_pct": round(pillarbox_pct, 1),
        "warnings": warnings,
    }


def analyze_frame_image(
    source: Any,
    *,
    ffmpeg: Optional[str] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    """Measure one extracted frame: detail, entropy, Laplacian variance and 8x8 signature.

    These per-frame metrics drive near-duplicate/blank frame removal and
    low-information warnings; they are objective pixel checks, not semantic
    review.
    """
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        return {"available": False, "reason": "ffmpeg is not on PATH"}
    src = _source_text(source)
    width, height = ANALYSIS_WIDTH, ANALYSIS_HEIGHT
    command = [
        binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", src,
        "-frames:v", "1", "-vf", f"scale={width}:{height}:flags=area,format=gray",
        "-f", "rawvideo", "-",
    ]
    try:
        code, raw, stderr = _run(command, timeout=timeout, binary=True)
    except VisualError as exc:
        return {"available": False, "reason": _one_line(exc, 180)}
    if isinstance(raw, str):
        raw = raw.encode("latin-1", errors="replace")
    if code != 0:
        detail = _stderr_summary(stderr) or f"ffmpeg exited {code}"
        return {"available": False, "reason": f"frame pixel decode failed: {detail}"}
    size = width * height
    data = bytes(raw[:size])
    if len(data) < size:
        return {"available": False, "reason": "frame pixel decode returned too few bytes"}
    values = list(data)
    total = sum(values)
    mean = total / float(size)
    variance = sum((value - mean) ** 2 for value in values) / float(size)
    bins = [0] * 32
    for value in values:
        bins[value // 8] += 1
    entropy = 0.0
    for count in bins:
        if count:
            probability = count / float(size)
            entropy -= probability * math.log2(probability)
    horizontal = 0
    for y in range(height):
        row = values[y * width : (y + 1) * width]
        horizontal += sum(abs(row[x + 1] - row[x]) for x in range(width - 1))
    vertical = 0
    for y in range(height - 1):
        upper = values[y * width : (y + 1) * width]
        lower = values[(y + 1) * width : (y + 2) * width]
        vertical += sum(abs(lower[x] - upper[x]) for x in range(width))
    detail = (horizontal + vertical) / float((width - 1) * height + (height - 1) * width)
    laplacian: List[float] = []
    for y in range(1, height - 1):
        for x in range(1, width - 1):
            index = y * width + x
            laplacian.append(
                4.0 * values[index] - values[index - 1] - values[index + 1]
                - values[index - width] - values[index + width]
            )
    lap_mean = sum(laplacian) / len(laplacian) if laplacian else 0.0
    lap_variance = (
        sum((value - lap_mean) ** 2 for value in laplacian) / len(laplacian) if laplacian else 0.0
    )
    grid = FRAME_SIGNATURE_GRID
    xs = [int(index * width / grid) for index in range(grid + 1)]
    ys = [int(index * height / grid) for index in range(grid + 1)]
    signature: List[float] = []
    for by in range(grid):
        y0 = ys[by]
        y1 = max(y0 + 1, ys[by + 1])
        for bx in range(grid):
            x0 = xs[bx]
            x1 = max(x0 + 1, xs[bx + 1])
            block_total = 0
            block_count = 0
            for y in range(y0, min(y1, height)):
                for x in range(x0, min(x1, width)):
                    block_total += values[y * width + x]
                    block_count += 1
            signature.append(round(block_total / float(max(1, block_count)), 1))
    brightness_std = math.sqrt(variance)
    low_detail = bool(
        detail < FRAME_LOW_DETAIL_THRESHOLD or entropy < FRAME_LOW_ENTROPY_THRESHOLD
    )
    severe_blank = bool(
        (mean < FRAME_BLANK_BRIGHTNESS and brightness_std < FRAME_BLANK_CONTRAST)
        or entropy < FRAME_SEVERE_ENTROPY
        or (detail < 0.8 and brightness_std < 8.0)
    )
    return {
        "available": True,
        "method": "ffmpeg per-frame greyscale metrics",
        "mean_brightness": round(mean, 2),
        "brightness_std": round(brightness_std, 2),
        "entropy": round(entropy, 2),
        "detail": round(detail, 2),
        "laplacian_variance": round(lap_variance, 1),
        "signature_grid": f"{grid}x{grid}",
        "signature": signature,
        "low_detail": low_detail,
        "severe_blank": severe_blank,
    }


def _signature_distance(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return float("inf")
    return sum(abs(float(a) - float(b)) for a, b in zip(left, right)) / float(len(left))


def _frame_metrics_summary(metrics: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(metrics, dict) or not metrics.get("available"):
        return None
    return {
        key: metrics.get(key)
        for key in (
            "mean_brightness", "brightness_std", "entropy", "detail",
            "laplacian_variance", "signature_grid", "signature", "low_detail", "severe_blank",
        )
    }


def _merge_mechanical(results: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    usable = [item for item in results if isinstance(item, dict) and item.get("available")]
    if not usable:
        reasons = [
            item.get("reason") for item in results if isinstance(item, dict) and item.get("reason")
        ]
        return {
            "available": False,
            "reason": _one_line(reasons[0] if reasons else "pixel analysis unavailable", 240),
            "warnings": [],
        }

    def weighted(key: str) -> float:
        total_weight = sum(int(item.get("frames_analyzed") or 1) for item in usable)
        return sum(float(item.get(key) or 0.0) * int(item.get("frames_analyzed") or 1) for item in usable) / max(1, total_weight)

    warnings: List[str] = []
    for item in usable:
        for warning in item.get("warnings") or []:
            if warning not in warnings:
                warnings.append(warning)
    return {
        "available": True,
        "method": usable[0].get("method"),
        "analysis_size": usable[0].get("analysis_size"),
        "sources_analyzed": len(usable),
        "frames_analyzed": sum(int(item.get("frames_analyzed") or 0) for item in usable),
        "mean_brightness": round(weighted("mean_brightness"), 2),
        "brightness_std": round(weighted("brightness_std"), 2),
        "dark_frame_ratio": round(weighted("dark_frame_ratio"), 3),
        "mean_detail": round(weighted("mean_detail"), 2),
        "mean_motion": round(weighted("mean_motion"), 3),
        "static_frame_ratio": round(weighted("static_frame_ratio"), 3),
        "letterbox_pct": round(weighted("letterbox_pct"), 1),
        "pillarbox_pct": round(weighted("pillarbox_pct"), 1),
        "warnings": warnings,
    }


# --------------------------------------------------------------------------
# contact-sheet builder
# --------------------------------------------------------------------------

def _normalize_source_spec(source: Any) -> Dict[str, Any]:
    if isinstance(source, dict):
        spec = dict(source)
        path = spec.get("path") or spec.get("source")
        if path is None:
            raise VisualError("visual source spec is missing 'path'")
        spec["path"] = _source_text(path)
        if "is_image" not in spec:
            spec["is_image"] = bool(spec.get("image")) or is_image_source(spec["path"])
        return spec
    text = _source_text(source)
    return {"path": text, "is_image": is_image_source(text)}


def _sample_timestamps(
    duration: Optional[float],
    count: int,
    start: Optional[float],
    end: Optional[float],
    label: str,
) -> List[float]:
    if duration is None or float(duration) <= 0:
        raise VisualError(
            f"could not determine duration for {label}; pass a local file or a timed media URL"
        )
    clip_start = max(0.0, float(start or 0.0))
    clip_end = float(end) if end is not None else float(duration)
    if clip_end <= 0:
        clip_end = float(duration)
    clip_end = min(clip_end, float(duration))
    if clip_end <= clip_start:
        raise VisualError(
            f"empty sampling range for {label}: start {clip_start:g}s is not before end {clip_end:g}s "
            f"(duration {float(duration):g}s)"
        )
    timestamps: List[float] = []
    for index in range(max(1, count)):
        fraction = (index + 0.5) / float(max(1, count))
        timestamp = clip_start + fraction * (clip_end - clip_start)
        timestamp = min(timestamp, max(clip_start, clip_end - 0.01))
        timestamps.append(round(max(0.0, timestamp), 3))
    return timestamps


def build_visual_evidence(
    sources: Sequence[Any],
    output_dir: Any,
    *,
    base_dir: Any = None,
    samples: int = DEFAULT_SAMPLES,
    columns: int = DEFAULT_COLUMNS,
    frame_width: int = DEFAULT_FRAME_WIDTH,
    start: Optional[float] = None,
    end: Optional[float] = None,
    ffmpeg: Optional[str] = None,
    ffprobe: Optional[str] = None,
    timeout: int = 90,
    evidence_type: str = "video_frames",
    frame_origin: Optional[str] = None,
    warnings: Optional[Sequence[str]] = None,
    source_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extract real frames, build a contact sheet and analyze decoded pixels.

    ``sources`` may be a local file, a direct/remote media URL, or a list of
    source strings / dicts (``path``, optional ``sample_count``, ``start``,
    ``end``, ``offset``, ``is_image``, ``label``). Dicts let ``preview`` sample
    frames from several short low-resolution preview clips and report their
    original video timestamps via ``offset``.
    """
    specs = [_normalize_source_spec(item) for item in sources]
    if not specs:
        raise VisualError("no visual source supplied")
    samples = max(1, min(MAX_SAMPLES, int(samples or DEFAULT_SAMPLES)))
    columns = max(1, min(MAX_COLUMNS, int(columns or DEFAULT_COLUMNS)))
    frame_width = max(MIN_FRAME_WIDTH, min(MAX_FRAME_WIDTH, int(frame_width or DEFAULT_FRAME_WIDTH)))
    binary_ffmpeg = find_ffmpeg(ffmpeg)
    if not binary_ffmpeg:
        raise VisualError("ffmpeg is not on PATH; install ffmpeg/ffprobe to extract frame evidence")
    binary_ffprobe = find_ffprobe(ffprobe)
    if not binary_ffprobe:
        raise VisualError("ffprobe is not on PATH; install ffmpeg/ffprobe to extract frame evidence")

    if len(specs) == 1:
        specs[0].setdefault("sample_count", samples)
    else:
        explicit_total = sum(int(spec["sample_count"]) for spec in specs if spec.get("sample_count"))
        remaining = max(0, samples - explicit_total)
        unspecified = [spec for spec in specs if not spec.get("sample_count")]
        if unspecified:
            base, extra = divmod(remaining, len(unspecified))
            for index, spec in enumerate(unspecified):
                spec["sample_count"] = base + (1 if index < extra else 0)
        for spec in specs:
            spec["sample_count"] = max(1, int(spec.get("sample_count") or 1))

    output_path = Path(output_dir).expanduser().resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    for old in output_path.glob("frame-*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass
    sheet_path = output_path / "contact-sheet.jpg"
    try:
        sheet_path.unlink()
    except OSError:
        pass

    planned: List[Dict[str, Any]] = []
    all_warnings: List[str] = list(warnings or [])
    extraction_errors: List[str] = []
    for source_index, spec in enumerate(specs):
        src = spec["path"]
        label = spec.get("label") or Path(urllib.parse.urlsplit(src).path or src).name or f"source {source_index + 1}"
        spec["_label"] = label
        try:
            probe = probe_media(src, ffprobe=binary_ffprobe, timeout=min(30, max(10, timeout // 3)))
        except VisualError as exc:
            if len(specs) == 1:
                raise
            extraction_errors.append(f"{label}: {_one_line(exc, 180)}")
            continue
        spec["_probe"] = probe
        is_image = bool(spec.get("is_image"))
        count = 1 if is_image else int(spec["sample_count"])
        if is_image:
            timestamps: List[Optional[float]] = [None]
        else:
            spec_start = spec.get("start") if spec.get("start") is not None else (start if len(specs) == 1 else None)
            spec_end = spec.get("end") if spec.get("end") is not None else (end if len(specs) == 1 else None)
            try:
                timestamps = _sample_timestamps(probe.get("duration"), count, spec_start, spec_end, label)
            except VisualError as exc:
                if len(specs) == 1:
                    raise
                extraction_errors.append(f"{label}: {_one_line(exc, 180)}")
                continue
        offset = float(spec.get("offset") or 0.0)
        for timestamp in timestamps:
            planned.append(
                {
                    "source": src,
                    "label": label,
                    "source_index": source_index,
                    "timestamp": timestamp,
                    "offset": offset,
                }
            )
    if not planned:
        detail = "; ".join(extraction_errors[:3]) or "no frame timestamps could be planned"
        raise VisualError(f"no frames could be planned: {detail}")

    extracted: List[Dict[str, Any]] = []
    for item in planned:
        destination = output_path / f"frame-{len(extracted) + 1:02d}.jpg"
        timestamp = item["timestamp"]
        try:
            extract_frame(
                item["source"],
                destination,
                timestamp,
                ffmpeg=binary_ffmpeg,
                frame_width=frame_width,
                timeout=timeout,
            )
        except VisualError as exc:
            retried = False
            if timestamp is not None and timestamp > 0.05:
                retry_timestamp = round(max(0.0, timestamp - 0.25), 3)
                try:
                    extract_frame(
                        item["source"],
                        destination,
                        retry_timestamp,
                        ffmpeg=binary_ffmpeg,
                        frame_width=frame_width,
                        timeout=timeout,
                    )
                    timestamp = retry_timestamp
                    retried = True
                except VisualError:
                    pass
            if not retried and not destination.is_file():
                extraction_errors.append(f"{item['label']} @ {timecode(timestamp)}: {_one_line(exc, 180)}")
                continue
        effective_timestamp = None if timestamp is None else round(float(timestamp) + float(item["offset"]), 3)
        extracted.append(
            {
                "index": len(extracted) + 1,
                "path": destination,
                "timestamp": effective_timestamp,
                "timecode": timecode(effective_timestamp),
                "source_index": item["source_index"],
                "source_label": item["label"],
            }
        )
    if not extracted:
        detail = "; ".join(extraction_errors[:3]) or "ffmpeg could not extract any frame"
        raise VisualError(f"frame extraction failed: {detail}")

    # Per-frame pixel metrics: signature-dedupe near-identical frames, drop
    # severe blank/dark frames when other frames exist, and warn on low-info frames.
    for frame in extracted:
        try:
            metrics = analyze_frame_image(frame["path"], ffmpeg=binary_ffmpeg, timeout=min(20, max(5, timeout)))
        except Exception as exc:  # noqa: BLE001 - metrics are supplemental
            metrics = {"available": False, "reason": _one_line(exc, 180)}
        frame["metrics"] = _frame_metrics_summary(metrics)

    # Multi-candidate preview segments: keep the best detail/entropy candidate
    # from each segment (one frame per segment on the final sheet).
    segment_frame_selection: List[Dict[str, Any]] = []
    if any(bool(spec.get("best_per_source")) for spec in specs) and extracted:
        by_source: Dict[int, List[Dict[str, Any]]] = {}
        for frame in extracted:
            by_source.setdefault(int(frame.get("source_index") or 0), []).append(frame)
        chosen_by_source: Dict[int, Dict[str, Any]] = {}
        for source_index, frames in by_source.items():
            spec = specs[source_index] if 0 <= source_index < len(specs) else {}
            if not spec.get("best_per_source") or len(frames) <= 1:
                continue

            def _quality(frame: Dict[str, Any]) -> tuple:
                metrics = frame.get("metrics") or {}
                detail = float(metrics.get("detail") or 0.0)
                entropy = float(metrics.get("entropy") or 0.0)
                informative = 0 if (metrics.get("severe_blank") or metrics.get("low_detail")) else 1
                return (informative, detail + entropy, detail, entropy)

            best = max(frames, key=_quality)
            chosen_by_source[source_index] = best
            best_metrics = best.get("metrics") or {}
            segment_frame_selection.append(
                {
                    "source_index": source_index,
                    "source_label": best.get("source_label"),
                    "candidate_frames": len(frames),
                    "selected_timecode": best.get("timecode"),
                    "selected_detail": best_metrics.get("detail"),
                    "selected_entropy": best_metrics.get("entropy"),
                }
            )
            for frame in frames:
                if frame is best:
                    continue
                try:
                    Path(frame["path"]).unlink()
                except OSError:
                    pass
        if chosen_by_source:
            extracted = [
                frame for frame in extracted
                if frame.get("source_index") not in chosen_by_source
                or chosen_by_source[int(frame.get("source_index") or 0)] is frame
            ]
            for new_index, frame in enumerate(extracted, 1):
                old_path = Path(frame["path"])
                new_path = output_path / f"frame-{new_index:02d}.jpg"
                if old_path != new_path:
                    try:
                        old_path.replace(new_path)
                    except OSError:
                        pass
                    frame["path"] = new_path
                frame["index"] = new_index

    dropped_frames: List[Dict[str, Any]] = []
    if len(extracted) > 1:
        kept: List[Dict[str, Any]] = []
        remaining = len(extracted)
        for frame in extracted:
            metrics = frame.get("metrics") or {}
            if metrics.get("severe_blank") and remaining > 1:
                dropped_frames.append(
                    {
                        "index": frame["index"],
                        "timecode": frame["timecode"],
                        "reason": "severe_blank",
                        "metrics": {
                            key: metrics.get(key)
                            for key in ("mean_brightness", "entropy", "detail", "laplacian_variance")
                        },
                    }
                )
                remaining -= 1
                continue
            kept.append(frame)
        deduped: List[Dict[str, Any]] = []
        for frame in kept:
            metrics = frame.get("metrics") or {}
            signature = metrics.get("signature")
            duplicate_of: Optional[Dict[str, Any]] = None
            duplicate_distance = 0.0
            if isinstance(signature, list) and signature:
                for earlier in deduped:
                    earlier_signature = (earlier.get("metrics") or {}).get("signature")
                    if not isinstance(earlier_signature, list) or len(earlier_signature) != len(signature):
                        continue
                    distance = _signature_distance(signature, earlier_signature)
                    if distance <= FRAME_NEAR_DUPLICATE_DIFF:
                        duplicate_of = earlier
                        duplicate_distance = distance
                        break
            if duplicate_of is not None:
                dropped_frames.append(
                    {
                        "index": frame["index"],
                        "timecode": frame["timecode"],
                        "reason": "near_duplicate",
                        "duplicate_of_frame": duplicate_of["index"],
                        "duplicate_of_timecode": duplicate_of.get("timecode"),
                        "signature_distance": round(duplicate_distance, 2),
                    }
                )
                continue
            deduped.append(frame)
        if deduped:
            kept_ids = {id(frame) for frame in deduped}
            for frame in extracted:
                if id(frame) not in kept_ids:
                    try:
                        Path(frame["path"]).unlink()
                    except OSError:
                        pass
            for new_index, frame in enumerate(deduped, 1):
                old_path = Path(frame["path"])
                new_path = output_path / f"frame-{new_index:02d}.jpg"
                if old_path != new_path:
                    try:
                        old_path.replace(new_path)
                    except OSError:
                        pass
                    frame["path"] = new_path
                frame["index"] = new_index
            extracted = deduped
    dropped_blank = [item for item in dropped_frames if item.get("reason") == "severe_blank"]
    dropped_duplicates = [item for item in dropped_frames if item.get("reason") == "near_duplicate"]
    if dropped_blank:
        all_warnings.append(
            f"dropped {len(dropped_blank)} severe blank/dark frame(s) from the contact sheet "
            f"(e.g. {dropped_blank[0].get('timecode') or 'unknown time'})"
        )
    if dropped_duplicates:
        first = dropped_duplicates[0]
        all_warnings.append(
            f"dropped {len(dropped_duplicates)} near-duplicate frame(s) from the contact sheet "
            f"({first.get('timecode') or 'frame'} ≈ {first.get('duplicate_of_timecode') or 'earlier frame'}, "
            f"signature diff {first.get('signature_distance')})"
        )
    low_info_frames = []
    for frame in extracted:
        metrics = frame.get("metrics") or {}
        if metrics.get("low_detail") or metrics.get("severe_blank"):
            low_info_frames.append(
                f"{Path(frame['path']).name} (detail {metrics.get('detail')}, "
                f"entropy {metrics.get('entropy')}, brightness {metrics.get('mean_brightness')})"
            )
    if low_info_frames:
        all_warnings.append(
            "low-information frame(s) kept on the sheet — may be blurred/dark/blank: "
            + ", ".join(low_info_frames)
        )
    same_shot_pairs: List[Dict[str, Any]] = []
    for left_index, left in enumerate(extracted):
        left_signature = (left.get("metrics") or {}).get("signature")
        if not isinstance(left_signature, list) or not left_signature:
            continue
        for right in extracted[left_index + 1 :]:
            right_signature = (right.get("metrics") or {}).get("signature")
            if not isinstance(right_signature, list) or len(right_signature) != len(left_signature):
                continue
            distance = _signature_distance(left_signature, right_signature)
            left_m = left.get("metrics") or {}
            right_m = right.get("metrics") or {}
            low_info = bool(
                (left_m.get("low_detail") or left_m.get("severe_blank"))
                and (right_m.get("low_detail") or right_m.get("severe_blank"))
            )
            if low_info:
                try:
                    gap = abs(float(left.get("timestamp")) - float(right.get("timestamp")))
                except (TypeError, ValueError):
                    gap = 0.0
                if gap > FRAME_SAME_SHOT_LOW_INFO_MAX_GAP:
                    continue
            if distance <= FRAME_SAME_SHOT_WARN_DIFF:
                same_shot_pairs.append(
                    {
                        "left_index": left["index"],
                        "right_index": right["index"],
                        "left_timecode": left.get("timecode"),
                        "right_timecode": right.get("timecode"),
                        "signature_distance": round(distance, 2),
                    }
                )
    if same_shot_pairs:
        pair_text = ", ".join(
            f"frame-{pair['left_index']:02d} ≈ frame-{pair['right_index']:02d} (diff {pair['signature_distance']})"
            for pair in same_shot_pairs[:3]
        )
        all_warnings.append(
            "same-shot/similar frames kept on the sheet — may repeat the same shot: " + pair_text
        )

    rows = tile_frames(
        output_path,
        len(extracted),
        sheet_path,
        columns=columns,
        ffmpeg=binary_ffmpeg,
        timeout=timeout,
    )
    if extra_warning := (
        [f"{len(extraction_errors)} frame(s) skipped during extraction: {extraction_errors[0]}"]
        if extraction_errors
        else []
    ):
        all_warnings.extend(extra_warning)

    mechanical_results: List[Dict[str, Any]] = []
    for spec in specs:
        probe = spec.get("_probe")
        if not probe:
            continue
        if not any(entry["source_label"] == spec.get("_label") for entry in extracted):
            continue
        try:
            metrics = analyze_pixels(
                spec["path"],
                start=spec.get("start") if len(specs) > 1 else start,
                end=spec.get("end") if len(specs) > 1 else end,
                duration=probe.get("duration"),
                is_image=bool(spec.get("is_image")),
                ffmpeg=binary_ffmpeg,
                ffprobe=binary_ffprobe,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 - mechanical checks are supplemental
            metrics = {"available": False, "reason": _one_line(exc, 180)}
        mechanical_results.append(metrics)
    mechanical = _merge_mechanical(mechanical_results)
    for warning in mechanical.get("warnings") or []:
        if warning not in all_warnings:
            all_warnings.append(warning)
    if evidence_type == "thumbnail_only":
        all_warnings.append(
            "thumbnail/poster only — uploader artwork, not sampled video frames; inspect actual frames before trusting the shot"
        )

    base_path = Path(base_dir).expanduser() if base_dir is not None else None
    first_probe = next((spec.get("_probe") for spec in specs if spec.get("_probe")), {}) or {}
    media: Dict[str, Any] = {
        "width": first_probe.get("width"),
        "height": first_probe.get("height"),
        "duration": first_probe.get("duration"),
        "video_codec": first_probe.get("video_codec"),
        "audio_codec": first_probe.get("audio_codec"),
        "r_frame_rate": first_probe.get("r_frame_rate"),
        "format": first_probe.get("format"),
    }
    if source_metadata:
        media["source_metadata"] = {
            key: value
            for key, value in source_metadata.items()
            if value not in (None, "", [], {})
        }
    unique_warnings: List[str] = []
    for warning in all_warnings:
        clean = _one_line(warning, 240)
        if clean and clean not in unique_warnings:
            unique_warnings.append(clean)
    return {
        "version": VISUAL_VERSION,
        "evidence_type": evidence_type,
        "frame_origin": frame_origin or ("still_image" if evidence_type in ("thumbnail_only", "image") else "ffmpeg"),
        "generated_at": utc_now(),
        "output_dir": _rel_path(output_path, base_path),
        "contact_sheet": _rel_path(sheet_path, base_path),
        "frame_dir": _rel_path(output_path, base_path),
        "sheet_sha256": sha256_file(sheet_path),
        "sheet_bytes": sheet_path.stat().st_size,
        "frame_count": len(extracted),
        "columns": columns,
        "rows": rows,
        "frame_width": frame_width,
        "frames": [
            {
                "index": frame["index"],
                "path": _rel_path(frame["path"], base_path),
                "timestamp": frame["timestamp"],
                "timecode": frame["timecode"],
                "source_label": frame["source_label"],
                "metrics": frame.get("metrics"),
            }
            for frame in extracted
        ],
        "dropped_frames": dropped_frames,
        "same_shot_pairs": same_shot_pairs,
        "segment_frame_selection": segment_frame_selection,
        "media": media,
        "mechanical": mechanical,
        "warnings": unique_warnings,
        "needs_visual_review": True,
        "review": None,
    }


# --------------------------------------------------------------------------
# thumbnails and review records
# --------------------------------------------------------------------------

def sniff_image_extension(data: bytes, content_type: str = "", url: str = "") -> Optional[str]:
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:2] == b"BM":
        return ".bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tiff"
    if head[4:12] in (b"ftypavif", b"ftypavis"):
        return ".avif"
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype.startswith("text/") or ctype in ("application/json", "application/xml", "application/javascript"):
        return None
    if ctype.startswith("image/") or ctype in ("application/octet-stream", "binary/octet-stream", ""):
        suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
        if suffix in IMAGE_EXTS:
            return ".jpg" if suffix == ".jpeg" else suffix
    return None


def fetch_thumbnail(
    url: str,
    output_dir: Any,
    *,
    timeout: int = 30,
    max_bytes: int = THUMBNAIL_MAX_BYTES,
    user_agent: str = THUMBNAIL_UA,
) -> Dict[str, Any]:
    """Download an http(s) thumbnail/poster image with a size bound and magic check."""
    if urllib.parse.urlsplit(str(url or "")).scheme not in ("http", "https"):
        raise VisualError("thumbnail URL must start with http:// or https://")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "") or ""
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        code = getattr(exc, "code", None)
        try:
            exc.close()
        except OSError:
            pass
        raise VisualError(f"thumbnail download failed: HTTP {code}: {exc}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise VisualError(f"thumbnail download failed: {type(exc).__name__}: {exc}") from exc
    if not data:
        raise VisualError("thumbnail download was empty")
    if len(data) > max_bytes:
        raise VisualError(f"thumbnail is larger than {max_bytes} bytes")
    extension = sniff_image_extension(data, content_type, url)
    if not extension:
        raise VisualError(
            f"thumbnail response is not a recognised image (content-type {content_type or 'unknown'})"
        )
    out_path = Path(output_dir).expanduser().resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    for old in out_path.glob("thumbnail.*"):
        try:
            old.unlink()
        except OSError:
            pass
    destination = out_path / f"thumbnail{extension}"
    destination.write_bytes(data)
    return {
        "path": str(destination),
        "bytes": len(data),
        "content_type": content_type or None,
        "source_url": url,
        "extension": extension,
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def record_review(
    visual: Dict[str, Any],
    *,
    base_dir: Any = None,
    verdict: str,
    notes: Optional[str] = None,
    matches: Optional[str] = None,
    issues: Optional[str] = None,
    reviewer: Optional[str] = None,
) -> Dict[str, Any]:
    """Attach a human/agent visual verdict to a visual-evidence dict.

    Requires the existing contact sheet so a review cannot be recorded against
    frames that were never generated or changed afterwards.
    """
    if not isinstance(visual, dict):
        raise VisualError("asset has no visual evidence; run `sa.py preview` first")
    normalized = str(verdict or "").strip().lower()
    if normalized not in VALID_VERDICTS:
        raise VisualError("verdict must be one of: " + ", ".join(VALID_VERDICTS))
    clean_notes = _one_line(notes, 1000) if notes else ""
    clean_matches = _one_line(matches, 1000) if matches else ""
    clean_issues = _one_line(issues, 1000) if issues else ""
    if normalized != "pass" and not (clean_notes or clean_issues):
        raise VisualError("a reject/uncertain verdict needs --issues or --notes explaining what is wrong")
    if normalized == "pass":
        if not clean_matches:
            raise VisualError(
                "a pass verdict needs --matches describing what the frames actually show "
                "(subject/person, kit/year, angle or visible content)"
            )
        if visual.get("evidence_type") == "thumbnail_only":
            raise VisualError(
                "thumbnail_only evidence is uploader artwork, not sampled video frames; "
                "cannot record a pass — generate real frames with `sa.py preview` or inspect the download"
            )
    sheet_rel = visual.get("contact_sheet")
    if not sheet_rel:
        raise VisualError("visual evidence has no contact_sheet; run `sa.py preview` first")
    base_path = Path(base_dir).expanduser() if base_dir is not None else None
    sheet_path = Path(str(sheet_rel))
    if not sheet_path.is_absolute():
        sheet_path = (base_path / sheet_path) if base_path is not None else sheet_path
    if not sheet_path.is_file() or sheet_path.stat().st_size == 0:
        raise VisualError(f"contact sheet not found: {sheet_path}; regenerate it with `sa.py preview`")
    actual_hash = sha256_file(sheet_path)
    expected_hash = visual.get("sheet_sha256")
    if expected_hash and actual_hash != expected_hash:
        raise VisualError(
            "contact sheet changed since visual evidence was generated "
            f"(expected sha256 {str(expected_hash)[:12]}…, found {actual_hash[:12]}…); regenerate preview"
        )
    review: Dict[str, Any] = {
        "verdict": normalized,
        "reviewed_at": utc_now(),
        "reviewer": _one_line(reviewer, 80) if reviewer else "agent",
        "sheet_sha256": actual_hash,
        "evidence_type": visual.get("evidence_type"),
        "frames_reviewed": len(visual.get("frames") or []),
        "warnings_acknowledged": list(visual.get("warnings") or []),
    }
    if clean_matches:
        review["matches"] = clean_matches
    if clean_notes:
        review["notes"] = clean_notes
    if clean_issues:
        review["issues"] = clean_issues
    updated = dict(visual)
    updated["review"] = review
    updated["needs_visual_review"] = normalized != "pass"
    return updated

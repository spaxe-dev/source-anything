#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Time-range partial downloads for remote media.

Standard-library only. The optional ffmpeg binary is used to remux/trim an
already-fetched partial clip; it is never required to parse manifests or to
fetch only the requested byte ranges. No cookies, logins, DRM handling or
access-control bypasses live here: encrypted/DRM media raises a clear error.

Engines:
- native MP4/MOV progressive files: HTTP Range preflight + box/sample-table
  parsing, fetch only moov/ftyp and the sample ranges covering the requested
  interval, then rebuild a small valid MP4;
- HLS VOD playlists: select only the segments overlapping the interval;
- DASH static MPDs: select only the SegmentTemplate segments overlapping the
  interval (video + audio) and mux with ffmpeg.

Anything unsupported raises ``PartialFallback`` so the caller can use the
legacy yt-dlp/ffmpeg path. Unsupported/encrypted media is never silently
downloaded in full here.
"""
from __future__ import annotations

import copy
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET

__version__ = "0.3.0"

DEFAULT_UA = "source-anything/0.3.0 (partial media downloader)"
MAX_MOOV_BYTES = 64 * 1024 * 1024
MAX_PLAYLIST_BYTES = 4 * 1024 * 1024
MAX_DASH_BYTES = 8 * 1024 * 1024
MAX_SAMPLES = 5_000_000
RETRYABLE_CODES = {408, 425, 429, 500, 502, 503, 504}


class PartialError(RuntimeError):
    """A partial-download request failed or produced unusable output."""


class PartialFallback(PartialError):
    """The native engine cannot handle this URL/container; use the legacy path."""


class PartialDRMError(PartialError):
    """The media is encrypted/DRM-protected; partial downloads do not bypass it."""


class PartialRangeError(PartialError):
    """The requested section is invalid for the remote media."""


class PartialLimitError(PartialError):
    """A transfer or output size cap was exceeded."""


# ---------------------------------------------------------------------------
# section parsing
# ---------------------------------------------------------------------------

def parse_timestamp(value: str) -> float:
    text = str(value).strip().replace(",", ".")
    if not text:
        raise ValueError("empty timestamp")
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    parts = text.split(":")
    if len(parts) not in (2, 3) or any(not part for part in parts):
        raise ValueError(f"invalid timestamp: {value!r}")
    try:
        nums = [float(part) for part in parts]
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {value!r}") from exc
    if len(parts) == 2:
        if nums[1] >= 60:
            raise ValueError(f"invalid timestamp: {value!r}")
        return nums[0] * 60.0 + nums[1]
    if nums[1] >= 60 or nums[2] >= 60:
        raise ValueError(f"invalid timestamp: {value!r}")
    return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]


def parse_section_seconds(section: str) -> Tuple[float, float]:
    text = str(section or "").strip().replace("–", "-").replace("—", "-")
    if text.count("-") != 1:
        raise PartialRangeError("section must look like START-END")
    start_s, end_s = (part.strip() for part in text.split("-", 1))
    try:
        start = parse_timestamp(start_s)
        end = parse_timestamp(end_s)
    except ValueError as exc:
        raise PartialRangeError(str(exc)) from exc
    if end <= start:
        raise PartialRangeError("section end must be after start")
    return start, end


# ---------------------------------------------------------------------------
# HTTP helper (stdlib urllib, identity encoding, bounded reads)
# ---------------------------------------------------------------------------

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
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone

        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:  # noqa: BLE001
        return None


class RangeProbe:
    def __init__(self, range_supported: bool, total_size: Optional[int], final_url: str, content_type: str):
        self.range_supported = range_supported
        self.total_size = total_size
        self.final_url = final_url
        self.content_type = content_type


class HttpClient:
    """Minimal unauthenticated HTTP client with byte accounting and bounded reads."""

    def __init__(
        self,
        *,
        user_agent: str = "",
        referer: Optional[str] = None,
        timeout: float = 30.0,
        retries: int = 2,
        backoff: float = 0.5,
        max_bytes: int = 0,
    ):
        self.user_agent = user_agent or DEFAULT_UA
        self.referer = referer
        self.timeout = float(timeout)
        self.retries = max(0, int(retries))
        self.backoff = max(0.0, float(backoff))
        self.max_bytes = max(0, int(max_bytes or 0))
        self.bytes_received = 0
        self.requests = 0

    def remaining(self) -> Optional[int]:
        if not self.max_bytes:
            return None
        return max(0, self.max_bytes - self.bytes_received)

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        }
        if self.referer:
            headers["Referer"] = self.referer
        if extra:
            headers.update(extra)
        return headers

    def open(self, url: str, *, headers: Optional[Dict[str, str]] = None, timeout: Optional[float] = None) -> Any:
        req_headers = self._headers(headers)
        attempt = 0
        while True:
            self.requests += 1
            req = urllib.request.Request(url, headers=req_headers)
            try:
                return urllib.request.urlopen(req, timeout=timeout or self.timeout)
            except urllib.error.HTTPError as exc:
                status = int(getattr(exc, "code", 0) or 0)
                if status in RETRYABLE_CODES and attempt < self.retries:
                    retry_after = _retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
                    if retry_after is not None and retry_after > 10.0:
                        try:
                            exc.close()
                        except Exception:  # noqa: BLE001
                            pass
                        raise PartialError(
                            f"HTTP {status} with Retry-After {retry_after:g}s exceeds the bounded retry wait; "
                            "not hammering the server"
                        ) from exc
                    delay = retry_after if retry_after is not None else min(5.0, self.backoff * (2 ** attempt))
                    try:
                        exc.close()
                    except Exception:  # noqa: BLE001
                        pass
                    if delay > 0:
                        time.sleep(delay)
                    attempt += 1
                    continue
                message = f"HTTP {status} from {urllib.parse.urlsplit(url).netloc}"
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
                if status in (401, 403, 451):
                    raise PartialError(f"{message} (access blocked or requires login; not bypassed)") from None
                raise PartialError(message) from None
            except (urllib.error.URLError, OSError) as exc:
                if attempt < self.retries:
                    delay = min(5.0, self.backoff * (2 ** attempt))
                    if delay > 0:
                        time.sleep(delay)
                    attempt += 1
                    continue
                raise PartialError(f"request failed: {exc}") from exc

    def _count(self, data: bytes) -> bytes:
        self.bytes_received += len(data)
        if self.max_bytes and self.bytes_received > self.max_bytes:
            raise PartialLimitError(
                f"partial download exceeded the size cap ({self.max_bytes} bytes) while transferring; stopped"
            )
        return data

    def read_bounded(self, response: Any, max_bytes: int, *, allow_empty: bool = True) -> bytes:
        chunks: List[bytes] = []
        total = 0
        while True:
            if self.max_bytes:
                remaining = self.max_bytes - self.bytes_received
                if remaining <= 0:
                    raise PartialLimitError(
                        f"partial download exceeded the size cap ({self.max_bytes} bytes) while transferring; stopped"
                    )
                want = min(65536, remaining)
            else:
                want = 65536
            piece = response.read(want)
            if not piece:
                break
            total += len(piece)
            if total > max_bytes:
                raise PartialLimitError(f"response exceeds the {max_bytes}-byte metadata/segment cap")
            self._count(piece)
            chunks.append(piece)
        data = b"".join(chunks)
        if not data and not allow_empty:
            raise PartialError("empty response body")
        return data

    def fetch_bytes(self, url: str, *, max_bytes: int, headers: Optional[Dict[str, str]] = None) -> Tuple[bytes, str, str]:
        with self.open(url, headers=headers) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status not in (200, 206):
                raise PartialError(f"unexpected HTTP status {status} for {url}")
            final_url = resp.geturl()
            ctype = (resp.headers.get_content_type() or "").lower()
            data = self.read_bounded(resp, max_bytes)
            return data, final_url, ctype

    def probe_range(self, url: str) -> RangeProbe:
        headers = {"Range": "bytes=0-0"}
        try:
            resp = self.open(url, headers=headers)
        except PartialError:
            raise
        with resp:
            status = getattr(resp, "status", None) or resp.getcode()
            final_url = resp.geturl()
            ctype = (resp.headers.get_content_type() or "").lower()
            if status == 206:
                cr = resp.headers.get("Content-Range") or ""
                m = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", cr, re.I)
                if not m or m.group(3) == "*":
                    raise PartialFallback("server returned HTTP 206 without a usable Content-Range total")
                total = int(m.group(3))
                try:
                    piece = resp.read(1)
                    self._count(piece)
                except (OSError, Exception):  # noqa: BLE001
                    pass
                return RangeProbe(True, total, final_url, ctype)
            if status == 200:
                total = None
                length = resp.headers.get("Content-Length")
                if length and str(length).isdigit():
                    total = int(length)
                return RangeProbe(False, total, final_url, ctype)
            raise PartialFallback(f"unexpected HTTP status {status} during Range preflight")

    def fetch_range(self, url: str, start: int, end: int) -> bytes:
        if start < 0 or end < start:
            raise PartialRangeError(f"invalid byte range {start}-{end}")
        expected = end - start + 1
        remaining = self.remaining()
        if remaining is not None and expected > remaining:
            raise PartialLimitError(
                f"partial download needs {expected} more bytes but only {remaining} remain under the size cap"
            )
        with self.open(url, headers={"Range": f"bytes={start}-{end}"}) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status == 200:
                raise PartialFallback("server ignored HTTP Range on a media-data request")
            if status != 206:
                raise PartialError(f"unexpected HTTP status {status} for range {start}-{end}")
            cr = resp.headers.get("Content-Range") or ""
            m = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", cr, re.I)
            if not m or int(m.group(1)) != start or int(m.group(2)) < end:
                raise PartialError(f"server returned an unexpected Content-Range for {start}-{end}: {cr!r}")
            data = self.read_bounded(resp, expected)
            if len(data) != expected:
                raise PartialError(f"short range response: got {len(data)} of {expected} bytes")
            return data


class RemoteRangeReader:
    def __init__(self, client: HttpClient, probe: RangeProbe):
        self.client = client
        self.url = probe.final_url
        self.total_size = int(probe.total_size or 0)
        self.content_type = probe.content_type

    def read(self, start: int, end: int) -> bytes:
        if start < 0 or end < start or end >= self.total_size:
            raise PartialError(f"invalid byte range {start}-{end} for file size {self.total_size}")
        return self.client.fetch_range(self.url, start, end)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _u16(data: bytes, off: int) -> int:
    return struct.unpack_from(">H", data, off)[0]


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from(">I", data, off)[0]


def _u64(data: bytes, off: int) -> int:
    return struct.unpack_from(">Q", data, off)[0]


def _set_u32(data: bytearray, off: int, value: int) -> None:
    struct.pack_into(">I", data, off, max(0, int(value)))


def _set_u64(data: bytearray, off: int, value: int) -> None:
    struct.pack_into(">Q", data, off, max(0, int(value)))


def _pack_box(box_type: bytes, payload: bytes) -> bytes:
    if len(payload) + 8 <= 0xFFFFFFFF:
        return struct.pack(">I", len(payload) + 8) + box_type + payload
    return struct.pack(">I", 1) + box_type + struct.pack(">Q", len(payload) + 16) + payload


def _payload_of_box(packed: bytes) -> bytes:
    size, _typ, header = _header_from_bytes(packed, 0)
    return packed[header:size]


def _header_from_bytes(data: bytes, offset: int = 0) -> Tuple[int, bytes, int]:
    if len(data) - offset < 8:
        raise ValueError("truncated box header")
    size = _u32(data, offset)
    typ = data[offset + 4:offset + 8]
    header = 8
    if size == 1:
        if len(data) - offset < 16:
            raise ValueError("truncated large box header")
        size = _u64(data, offset + 8)
        header = 16
    elif size == 0:
        size = len(data) - offset
    if size < header:
        raise ValueError("invalid box size")
    return size, typ, header


def _target_path(out_dir: Path, filename_base: Optional[str], extension: str) -> Path:
    base = (filename_base or "partial").strip()
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", base).strip(" .") or "partial"
    ext = extension if extension.startswith(".") else "." + extension
    candidate = out_dir / f"{base}{ext}"
    if candidate.exists():
        stem = candidate.stem
        for n in range(2, 1000):
            alt = out_dir / f"{stem} ({n}){ext}"
            if not alt.exists():
                candidate = alt
                break
    return candidate


def _unique_temp(target: Path, suffix: str) -> Path:
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=suffix, dir=str(target.parent))
    os.close(fd)
    return Path(name)


def _remove_quiet(path: Optional[Path]) -> None:
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


def _ffmpeg_ok(binary: Optional[str]) -> Optional[str]:
    if not binary:
        return None
    if os.path.sep in str(binary):
        return str(binary) if os.path.isfile(str(binary)) and os.access(str(binary), os.X_OK) else None
    return shutil.which(str(binary))


def _run_ffmpeg(command: Sequence[str], timeout: int = 1800) -> Tuple[int, str]:
    try:
        proc = subprocess.run(
            list(command), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return 124, "ffmpeg timed out"
    except OSError as exc:
        return 127, str(exc)
    detail = (proc.stderr or proc.stdout or "").strip()
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    return proc.returncode, (lines[-1] if lines else "")


def _ffmpeg_copy_remux(source: Path, target: Path, ffmpeg: str, timeout: int = 1800) -> Tuple[bool, str]:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(target),
    ]
    code, detail = _run_ffmpeg(command, timeout=timeout)
    return code == 0 and target.is_file() and target.stat().st_size > 0, detail


def _ffmpeg_exact_trim(
    source: Path, target: Path, *, seek: float, duration: float, ffmpeg: str, timeout: int = 1800
) -> Tuple[bool, str]:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{max(0.0, seek):.6f}", "-i", str(source),
        "-t", f"{max(0.001, duration):.6f}",
        "-map", "0:v:0?", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(target),
    ]
    code, detail = _run_ffmpeg(command, timeout=timeout)
    return code == 0 and target.is_file() and target.stat().st_size > 0, detail


# ---------------------------------------------------------------------------
# MP4 box parsing / rebuilding
# ---------------------------------------------------------------------------

_NESTED_MOOV = {
    b"moov": {b"trak"},
    b"trak": {b"mdia", b"edts"},
    b"mdia": {b"minf"},
    b"minf": {b"stbl"},
}


def _parse_box_list(data: bytes, start: int, end: int, parent: bytes) -> List[Dict[str, Any]]:
    boxes: List[Dict[str, Any]] = []
    pos = start
    nested = _NESTED_MOOV.get(parent, set())
    while pos + 8 <= end:
        try:
            size, typ, header = _header_from_bytes(data, pos)
        except ValueError as exc:
            raise PartialFallback(f"malformed MP4 box tree: {exc}") from exc
        box_end = pos + size
        if size < 8 or box_end > end:
            raise PartialFallback("malformed MP4 box tree (box extends past parent)")
        payload_start = pos + header
        if typ in nested:
            children = _parse_box_list(data, payload_start, box_end, typ)
            boxes.append({"type": typ, "children": children})
        else:
            boxes.append({"type": typ, "payload": data[payload_start:box_end]})
        pos = box_end
    if pos != end:
        raise PartialFallback("malformed MP4 box tree (trailing bytes)")
    return boxes


def _serialize_box(box: Dict[str, Any]) -> bytes:
    typ = box["type"]
    if "children" in box:
        payload = b"".join(_serialize_box(child) for child in box["children"])
    else:
        payload = box["payload"]
    return _pack_box(typ, payload)


def _find_box(boxes: List[Dict[str, Any]], box_type: bytes) -> Optional[Dict[str, Any]]:
    for box in boxes:
        if box.get("type") == box_type:
            return box
    return None


def _swap_duration_mvhd(box: Dict[str, Any], duration: int) -> Dict[str, Any]:
    new_box = copy.deepcopy(box)
    payload = bytearray(new_box["payload"])
    version = payload[0] if payload else 0
    try:
        if version == 1:
            _set_u64(payload, 24, duration)
        else:
            _set_u32(payload, 16, duration)
    except (IndexError, ValueError) as exc:
        raise PartialFallback("malformed mvhd box") from exc
    new_box["payload"] = bytes(payload)
    return new_box


def _swap_duration_tkhd(box: Dict[str, Any], duration: int) -> Dict[str, Any]:
    new_box = copy.deepcopy(box)
    payload = bytearray(new_box["payload"])
    version = payload[0] if payload else 0
    try:
        if version == 1:
            _set_u64(payload, 28, duration)
        else:
            _set_u32(payload, 20, duration)
    except (IndexError, ValueError) as exc:
        raise PartialFallback("malformed tkhd box") from exc
    new_box["payload"] = bytes(payload)
    return new_box


def _swap_duration_mdhd(box: Dict[str, Any], duration: int) -> Dict[str, Any]:
    new_box = copy.deepcopy(box)
    payload = bytearray(new_box["payload"])
    version = payload[0] if payload else 0
    try:
        if version == 1:
            _set_u64(payload, 24, duration)
        else:
            _set_u32(payload, 16, duration)
    except (IndexError, ValueError) as exc:
        raise PartialFallback("malformed mdhd box") from exc
    new_box["payload"] = bytes(payload)
    return new_box


def _parse_mvhd(payload: bytes) -> Tuple[int, int]:
    version = payload[0] if payload else 0
    if version == 1:
        return _u32(payload, 20), _u64(payload, 24)
    return _u32(payload, 12), _u32(payload, 16)


def _parse_mdhd(payload: bytes) -> Tuple[int, int]:
    version = payload[0] if payload else 0
    if version == 1:
        return _u32(payload, 20), _u64(payload, 24)
    return _u32(payload, 12), _u32(payload, 16)


def _parse_elst(trak: Dict[str, Any]) -> Tuple[int, Optional[int]]:
    """Return (edit_media_time, edit_segment_duration_movie_units)."""
    edts = _find_box(trak.get("children") or [], b"edts")
    if edts is None:
        return 0, None
    elst = _find_box(edts.get("children") or [], b"elst")
    if elst is None:
        return 0, None
    payload = elst.get("payload") or b""
    if len(payload) < 8:
        raise PartialFallback("malformed elst box")
    version = payload[0]
    count = _u32(payload, 4)
    if count == 0:
        return 0, None
    if count != 1:
        raise PartialFallback("multi-entry edit-list MP4 is not supported by the native partial engine")
    off = 8
    try:
        if version == 1:
            seg_dur = _u64(payload, off)
            media_time = struct.unpack_from(">q", payload, off + 8)[0]
            off += 16
        else:
            seg_dur = _u32(payload, off)
            media_time = struct.unpack_from(">i", payload, off + 4)[0]
            off += 8
        rate = _u32(payload, off)
    except (IndexError, ValueError, struct.error) as exc:
        raise PartialFallback("malformed elst box") from exc
    if media_time < 0 or rate != 0x10000 or seg_dur <= 0:
        raise PartialFallback("unsupported edit-list mapping in MP4 (empty/rate-adjusted edits)")
    return int(media_time), int(seg_dur)


def _stbl_child(stbl: Dict[str, Any], box_type: bytes) -> Optional[Dict[str, Any]]:
    return _find_box(stbl.get("children") or [], box_type)


def _parse_stts(payload: bytes) -> List[int]:
    if len(payload) < 8:
        raise PartialFallback("malformed stts box")
    count = _u32(payload, 4)
    deltas: List[int] = []
    off = 8
    for _ in range(count):
        if off + 8 > len(payload):
            raise PartialFallback("malformed stts box")
        n = _u32(payload, off)
        delta = _u32(payload, off + 4)
        off += 8
        if n > MAX_SAMPLES or len(deltas) + n > MAX_SAMPLES:
            raise PartialFallback("MP4 sample table is too large for the native partial engine")
        deltas.extend([delta] * n)
    return deltas


def _parse_ctts(payload: bytes) -> Tuple[int, List[int]]:
    if len(payload) < 8:
        raise PartialFallback("malformed ctts box")
    version = payload[0]
    count = _u32(payload, 4)
    offsets: List[int] = []
    off = 8
    for _ in range(count):
        if off + 8 > len(payload):
            raise PartialFallback("malformed ctts box")
        n = _u32(payload, off)
        val = struct.unpack_from(">i" if version == 1 else ">I", payload, off + 4)[0]
        off += 8
        if n > MAX_SAMPLES or len(offsets) + n > MAX_SAMPLES:
            raise PartialFallback("MP4 composition table is too large for the native partial engine")
        offsets.extend([val] * n)
    return version, offsets


def _parse_stss(payload: bytes) -> Optional[set]:
    if len(payload) < 8:
        raise PartialFallback("malformed stss box")
    count = _u32(payload, 4)
    if count > MAX_SAMPLES or 8 + count * 4 > len(payload):
        raise PartialFallback("malformed stss box")
    return {_u32(payload, 8 + i * 4) for i in range(count)}


def _parse_stsz(payload: bytes) -> List[int]:
    if len(payload) < 12:
        raise PartialFallback("malformed stsz box")
    fixed = _u32(payload, 4)
    count = _u32(payload, 8)
    if count > MAX_SAMPLES:
        raise PartialFallback("MP4 sample table is too large for the native partial engine")
    if fixed:
        return [fixed] * count
    if 12 + count * 4 > len(payload):
        raise PartialFallback("malformed stsz box")
    return [_u32(payload, 12 + i * 4) for i in range(count)]


def _parse_stsc(payload: bytes) -> List[Tuple[int, int, int]]:
    if len(payload) < 8:
        raise PartialFallback("malformed stsc box")
    count = _u32(payload, 4)
    if 8 + count * 12 > len(payload):
        raise PartialFallback("malformed stsc box")
    entries: List[Tuple[int, int, int]] = []
    for i in range(count):
        off = 8 + i * 12
        entries.append((_u32(payload, off), _u32(payload, off + 4), _u32(payload, off + 8)))
    if not entries or entries[0][0] != 1:
        raise PartialFallback("unsupported stsc table")
    return entries


def _parse_chunk_offsets(payload: bytes, is64: bool) -> List[int]:
    if len(payload) < 8:
        raise PartialFallback("malformed chunk offset box")
    count = _u32(payload, 4)
    width = 8 if is64 else 4
    if count > MAX_SAMPLES or 8 + count * width > len(payload):
        raise PartialFallback("malformed chunk offset box")
    if is64:
        return [_u64(payload, 8 + i * 8) for i in range(count)]
    return [_u32(payload, 8 + i * 4) for i in range(count)]


def _stsd_entry_types(payload: bytes) -> List[bytes]:
    if len(payload) < 8:
        raise PartialFallback("malformed stsd box")
    count = _u32(payload, 4)
    pos = 8
    types: List[bytes] = []
    for _ in range(count):
        if pos + 8 > len(payload):
            raise PartialFallback("malformed stsd entry")
        entry_size = _u32(payload, pos)
        entry_type = payload[pos + 4:pos + 8]
        if entry_size < 8 or pos + entry_size > len(payload):
            raise PartialFallback("malformed stsd entry")
        types.append(entry_type)
        pos += entry_size
    return types


def _extract_track(trak_box: Dict[str, Any], trak_index: int, movie_timescale: int) -> Optional[Dict[str, Any]]:
    children = trak_box.get("children") or []
    tkhd = _find_box(children, b"tkhd")
    mdia = _find_box(children, b"mdia")
    if tkhd is None or mdia is None:
        raise PartialFallback("track is missing tkhd/mdia")
    mdia_children = mdia.get("children") or []
    mdhd = _find_box(mdia_children, b"mdhd")
    hdlr = _find_box(mdia_children, b"hdlr")
    minf = _find_box(mdia_children, b"minf")
    if mdhd is None or hdlr is None or minf is None:
        raise PartialFallback("track is missing mdhd/hdlr/minf")
    handler = (hdlr.get("payload") or b"")[8:12]
    if handler not in (b"vide", b"soun"):
        return None
    stbl = _find_box(minf.get("children") or [], b"stbl")
    if stbl is None:
        raise PartialFallback("track is missing stbl")
    stsd = _stbl_child(stbl, b"stsd")
    if stsd is None:
        raise PartialFallback("track is missing stsd")
    entry_types = _stsd_entry_types(stsd.get("payload") or b"")
    if any(typ in (b"encv", b"enca", b"drms", b"drmi") for typ in entry_types):
        raise PartialDRMError(
            "MP4 track uses an encrypted sample entry (encv/enca/drms); DRM/encrypted media is not supported"
        )
    if b"sinf" in (stsd.get("payload") or b""):
        raise PartialDRMError("MP4 track carries protection scheme info (sinf); DRM/encrypted media is not supported")
    stts = _stbl_child(stbl, b"stts")
    stsc = _stbl_child(stbl, b"stsc")
    stsz = _stbl_child(stbl, b"stsz")
    stco = _stbl_child(stbl, b"stco")
    co64 = _stbl_child(stbl, b"co64")
    if stts is None or stsc is None or stsz is None or (stco is None and co64 is None):
        raise PartialFallback("MP4 sample tables are incomplete")
    try:
        timescale, _media_duration = _parse_mdhd(mdhd.get("payload") or b"")
    except (IndexError, ValueError, struct.error) as exc:
        raise PartialFallback("malformed mdhd box") from exc
    if timescale <= 0:
        raise PartialFallback("MP4 track has an invalid timescale")
    deltas = _parse_stts(stts.get("payload") or b"")
    sizes = _parse_stsz(stsz.get("payload") or b"")
    if len(deltas) != len(sizes):
        raise PartialFallback("MP4 stts/stsz sample counts disagree")
    count = len(sizes)
    if count == 0:
        return None
    ctts = _stbl_child(stbl, b"ctts")
    has_ctts = ctts is not None
    ctts_version = 0
    ctts_offsets: List[int] = [0] * count
    if ctts is not None:
        ctts_version, parsed_offsets = _parse_ctts(ctts.get("payload") or b"")
        if len(parsed_offsets) < count:
            parsed_offsets = parsed_offsets + [0] * (count - len(parsed_offsets))
        ctts_offsets = parsed_offsets[:count]
    stss = _stbl_child(stbl, b"stss")
    has_stss = stss is not None
    sync_set = _parse_stss(stss.get("payload") or b"") if stss is not None else None
    entries = _parse_stsc(stsc.get("payload") or b"")
    offsets = _parse_chunk_offsets(
        (co64 if co64 is not None else stco).get("payload") or b"", co64 is not None
    )
    edit_media_time, edit_segment_duration = _parse_elst(trak_box)
    samples: List[Dict[str, Any]] = []
    ptr = 0
    entry_idx = 0
    dts = 0
    for chunk_no, chunk_offset in enumerate(offsets, 1):
        while entry_idx + 1 < len(entries) and entries[entry_idx + 1][0] <= chunk_no:
            entry_idx += 1
        _first_chunk, per_chunk, desc_index = entries[entry_idx]
        sample_offset = chunk_offset
        for _ in range(per_chunk):
            if ptr >= count:
                raise PartialFallback("MP4 stsc references more samples than stsz/stts")
            size = sizes[ptr]
            if sample_offset < 0 or size < 0:
                raise PartialFallback("invalid sample offset/size in MP4")
            duration = deltas[ptr]
            pts = dts + ctts_offsets[ptr]
            samples.append(
                {
                    "index": ptr,
                    "offset": sample_offset,
                    "size": size,
                    "dts": dts,
                    "pts": pts,
                    "dur": duration,
                    "ctts": ctts_offsets[ptr],
                    "desc": desc_index,
                    "sync": (sync_set is None) or ((ptr + 1) in sync_set),
                }
            )
            ptr += 1
            sample_offset += size
            dts += duration
    if ptr != count:
        raise PartialFallback("MP4 chunk tables do not cover all samples")
    return {
        "trak_index": trak_index,
        "trak": trak_box,
        "handler": handler,
        "timescale": timescale,
        "movie_timescale": movie_timescale,
        "samples": samples,
        "has_ctts": has_ctts,
        "ctts_version": ctts_version,
        "has_stss": has_stss,
        "edit_media_time": edit_media_time,
        "edit_segment_duration": edit_segment_duration,
        "media_sum": sum(s["dur"] for s in samples),
        "stbl": stbl,
    }


def _parse_moov(moov_bytes: bytes) -> Dict[str, Any]:
    try:
        size, typ, header = _header_from_bytes(moov_bytes, 0)
    except ValueError as exc:
        raise PartialFallback(f"malformed moov: {exc}") from exc
    if typ != b"moov" or size > len(moov_bytes):
        raise PartialFallback("malformed moov header")
    children = _parse_box_list(moov_bytes, header, size, b"moov")
    if _find_box(children, b"mvex") is not None:
        raise PartialFallback("fragmented MP4 (mvex/moof) is not supported by the progressive partial engine")
    if _find_box(children, b"pssh") is not None:
        raise PartialDRMError("MP4 carries PSSH DRM data; encrypted media is not supported")
    mvhd = _find_box(children, b"mvhd")
    if mvhd is None:
        raise PartialFallback("moov has no mvhd box")
    try:
        movie_timescale, movie_duration = _parse_mvhd(mvhd.get("payload") or b"")
    except (IndexError, ValueError, struct.error) as exc:
        raise PartialFallback("malformed mvhd box") from exc
    if movie_timescale <= 0:
        raise PartialFallback("MP4 movie has an invalid timescale")
    tracks: List[Dict[str, Any]] = []
    for idx, child in enumerate(children):
        if child.get("type") == b"trak":
            track = _extract_track(child, idx, movie_timescale)
            if track is not None:
                tracks.append(track)
    for track in tracks:
        end_media = track["edit_media_time"] + track["media_sum"]
        if track["edit_segment_duration"]:
            end_movie_units = track["edit_segment_duration"]
        else:
            end_movie_units = round(end_media * movie_timescale / track["timescale"])
        track["end_movie_seconds"] = end_movie_units / movie_timescale
    source_duration = movie_duration / movie_timescale if movie_duration > 0 else None
    if not source_duration:
        source_duration = max((t["end_movie_seconds"] for t in tracks), default=0.0) or None
    return {
        "children": children,
        "mvhd": mvhd,
        "movie_timescale": movie_timescale,
        "movie_duration": movie_duration,
        "source_duration": source_duration,
        "tracks": tracks,
    }


def _select_mp4_samples(
    moov: Dict[str, Any], start: float, end: float
) -> Tuple[List[Dict[str, Any]], float, float, float]:
    tracks = moov["tracks"]
    video_tracks = [t for t in tracks if t["handler"] == b"vide"]
    audio_tracks = [t for t in tracks if t["handler"] == b"soun"]
    if not video_tracks and not audio_tracks:
        raise PartialFallback("no audio/video tracks found in MP4")
    source_duration = moov.get("source_duration")
    effective_end = float(end)
    if source_duration and effective_end > source_duration:
        effective_end = float(source_duration)
    if start >= effective_end:
        raise PartialRangeError(
            f"section starts at {start:g}s, beyond the media duration"
            + (f" of {source_duration:.1f}s" if source_duration else "")
        )
    chosen: List[Dict[str, Any]] = []
    aligned_start = 0.0
    aligned_end = effective_end

    def _target_media(track: Dict[str, Any], movie_t: float) -> float:
        return track["edit_media_time"] + movie_t * track["timescale"]

    selected: Dict[str, List[Dict[str, Any]]] = {}
    if video_tracks:
        vtrack = video_tracks[0]
        samples = vtrack["samples"]
        target_start = _target_media(vtrack, start)
        target_end = _target_media(vtrack, effective_end)
        sync_indices = [i for i, s in enumerate(samples) if s["sync"]]
        if not sync_indices:
            raise PartialFallback("video track has no sync samples")
        # Pick the latest sync sample whose presentation time is <= start (or first sync).
        eligible = [i for i in sync_indices if samples[i]["pts"] <= target_start + 1e-6]
        start_idx = eligible[-1] if eligible else sync_indices[0]
        last_idx = start_idx
        for i in range(start_idx, len(samples)):
            if samples[i]["pts"] < target_end - 1e-6:
                last_idx = i
        if last_idx < start_idx:
            last_idx = start_idx
        picked = [dict(s) for s in samples[start_idx:last_idx + 1]]
        selected["vide"] = picked
        first = picked[0]
        last = picked[-1]
        aligned_start = max(0.0, (first["pts"] - vtrack["edit_media_time"]) / vtrack["timescale"])
        aligned_end = max((s["pts"] + s["dur"] - vtrack["edit_media_time"]) / vtrack["timescale"] for s in picked)
    if audio_tracks:
        atrack = audio_tracks[0]
        samples = atrack["samples"]
        if "vide" in selected:
            a_start_movie = aligned_start
        else:
            a_start_movie = start
        target_start = _target_media(atrack, a_start_movie)
        target_end = _target_media(atrack, effective_end)
        start_idx = None
        last_idx = None
        for i, s in enumerate(samples):
            if s["pts"] + s["dur"] > target_start and start_idx is None:
                start_idx = i
            if s["pts"] < target_end - 1e-6:
                last_idx = i
        if start_idx is None:
            # Section starts at/after the last audio sample; no audio to include.
            start_idx = len(samples)
        if last_idx is None:
            last_idx = start_idx
        picked = [dict(s) for s in samples[start_idx:min(len(samples), last_idx + 1)]]
        if picked:
            selected["soun"] = picked
            if "vide" not in selected:
                first = picked[0]
                aligned_start = max(0.0, (first["pts"] - atrack["edit_media_time"]) / atrack["timescale"])
                aligned_end = max((s["pts"] + s["dur"] - atrack["edit_media_time"]) / atrack["timescale"] for s in picked)
            else:
                aligned_end = max(aligned_end, max((s["pts"] + s["dur"] - atrack["edit_media_time"]) / atrack["timescale"] for s in picked))
    for handler, picked in selected.items():
        source = video_tracks[0] if handler == "vide" else audio_tracks[0]
        track = copy.copy(source)
        track["selected"] = picked
        track["media_sum"] = sum(s["dur"] for s in picked)
        chosen.append(track)
    return chosen, aligned_start, aligned_end, effective_end


def _build_stts(samples: List[Dict[str, Any]]) -> bytes:
    runs: List[Tuple[int, int]] = []
    for s in samples:
        dur = int(s["dur"])
        if runs and runs[-1][1] == dur:
            runs[-1] = (runs[-1][0] + 1, dur)
        else:
            runs.append((1, dur))
    payload = bytearray(b"\x00\x00\x00\x00" + struct.pack(">I", len(runs)))
    for count, delta in runs:
        payload += struct.pack(">II", count, delta)
    return _pack_box(b"stts", bytes(payload))


def _build_ctts(samples: List[Dict[str, Any]], version: int) -> bytes:
    runs: List[Tuple[int, int]] = []
    for sample in samples:
        val = int(sample.get("ctts", 0))
        if runs and runs[-1][1] == val:
            runs[-1] = (runs[-1][0] + 1, val)
        else:
            runs.append((1, val))
    payload = bytearray(bytes([version & 0xFF, 0, 0, 0]) + struct.pack(">I", len(runs)))
    fmt = ">Ii" if version == 1 else ">II"
    for count, val in runs:
        payload += struct.pack(fmt, count, val)
    return _pack_box(b"ctts", bytes(payload))


def _build_stss(samples: List[Dict[str, Any]]) -> bytes:
    syncs = [i + 1 for i, s in enumerate(samples) if s.get("sync")]
    if not syncs:
        syncs = [1]
    payload = bytearray(b"\x00\x00\x00\x00" + struct.pack(">I", len(syncs)))
    for idx in syncs:
        payload += struct.pack(">I", idx)
    return _pack_box(b"stss", bytes(payload))


def _build_stsz(samples: List[Dict[str, Any]]) -> bytes:
    payload = bytearray(b"\x00\x00\x00\x00" + struct.pack(">II", 0, len(samples)))
    for s in samples:
        payload += struct.pack(">I", int(s["size"]))
    return _pack_box(b"stsz", bytes(payload))


def _desc_groups(samples: List[Dict[str, Any]]) -> List[Tuple[int, int, int]]:
    """Return (start_index, count, sample_description_index) groups."""
    groups: List[Tuple[int, int, int]] = []
    start = 0
    for i in range(1, len(samples) + 1):
        if i == len(samples) or samples[i]["desc"] != samples[start]["desc"]:
            groups.append((start, i - start, int(samples[start]["desc"])))
            start = i
    return groups


def _build_stsc(samples: List[Dict[str, Any]]) -> bytes:
    groups = _desc_groups(samples)
    payload = bytearray(b"\x00\x00\x00\x00" + struct.pack(">I", len(groups)))
    for i, (_start, count, desc) in enumerate(groups, 1):
        payload += struct.pack(">III", i, count, desc)
    return _pack_box(b"stsc", bytes(payload))


def _build_chunk_offsets(offsets: List[int], use_co64: bool) -> bytes:
    typ = b"co64" if use_co64 else b"stco"
    payload = bytearray(b"\x00\x00\x00\x00" + struct.pack(">I", len(offsets)))
    for off in offsets:
        payload += struct.pack(">Q" if use_co64 else ">I", int(off))
    return _pack_box(typ, bytes(payload))


def _rebuild_track_for_output(
    track: Dict[str, Any],
    *,
    use_co64: bool,
    chunk_offsets: List[int],
    movie_timescale: int,
) -> Dict[str, Any]:
    samples = track["selected"]
    trak = copy.deepcopy(track["trak"])
    children = trak.get("children") or []
    media_duration = sum(int(s["dur"]) for s in samples)
    movie_duration = int(round(media_duration * movie_timescale / track["timescale"]))

    def rebuild_stbl(stbl: Dict[str, Any]) -> List[Dict[str, Any]]:
        rebuilt: List[Dict[str, Any]] = []
        saw_offset_box = False
        for stbl_child in stbl.get("children") or []:
            st = stbl_child.get("type")
            if st == b"stts":
                rebuilt.append({"type": st, "payload": _payload_of_box(_build_stts(samples))})
            elif st == b"ctts":
                version = track.get("ctts_version", 0)
                rebuilt.append({"type": st, "payload": _payload_of_box(_build_ctts(samples, version))})
            elif st == b"stss":
                rebuilt.append({"type": st, "payload": _payload_of_box(_build_stss(samples))})
            elif st == b"stsc":
                rebuilt.append({"type": st, "payload": _payload_of_box(_build_stsc(samples))})
            elif st == b"stsz":
                rebuilt.append({"type": st, "payload": _payload_of_box(_build_stsz(samples))})
            elif st in (b"stco", b"co64"):
                saw_offset_box = True
                rebuilt.append({
                    "type": b"co64" if use_co64 else b"stco",
                    "payload": _payload_of_box(_build_chunk_offsets(chunk_offsets, use_co64)),
                })
            else:
                rebuilt.append(stbl_child)
        if not saw_offset_box:
            raise PartialFallback("MP4 stbl has no chunk offset table")
        return rebuilt

    def rebuild_minf(minf: Dict[str, Any]) -> Dict[str, Any]:
        new_minf = copy.deepcopy(minf)
        new_children: List[Dict[str, Any]] = []
        for child in new_minf.get("children") or []:
            if child.get("type") == b"stbl":
                stbl = copy.deepcopy(child)
                stbl["children"] = rebuild_stbl(stbl)
                new_children.append(stbl)
            else:
                new_children.append(child)
        new_minf["children"] = new_children
        return new_minf

    def rebuild_mdia(mdia: Dict[str, Any]) -> Dict[str, Any]:
        new_mdia = copy.deepcopy(mdia)
        new_children: List[Dict[str, Any]] = []
        for child in new_mdia.get("children") or []:
            mt = child.get("type")
            if mt == b"mdhd":
                new_children.append(_swap_duration_mdhd(child, media_duration))
            elif mt == b"minf":
                new_children.append(rebuild_minf(child))
            else:
                new_children.append(child)
        new_mdia["children"] = new_children
        return new_mdia

    new_children: List[Dict[str, Any]] = []
    for child in children:
        typ = child.get("type")
        if typ == b"edts":
            # The edit list was used to map incoming times to media times; the
            # output clip starts at its new time zero without an edit list.
            continue
        if typ == b"tkhd":
            new_children.append(_swap_duration_tkhd(child, movie_duration))
        elif typ == b"mdia":
            new_children.append(rebuild_mdia(child))
        else:
            new_children.append(child)
    trak["children"] = new_children
    return trak


def _assemble_mp4(
    moov: Dict[str, Any],
    selected_tracks: List[Dict[str, Any]],
    ftyp_bytes: bytes,
    reader: RemoteRangeReader,
    target: Path,
    mdat_tmp: Path,
    spool_tmp: Path,
) -> Dict[str, Any]:
    # Assign relative output offsets per selected sample and collect source ranges.
    rel = 0
    source_intervals: List[Tuple[int, int]] = []
    for track in selected_tracks:
        track["group_start_rels"] = []
        track["group_samples"] = []
        for start, count, desc in _desc_groups(track["selected"]):
            track["group_start_rels"].append(rel)
            track["group_samples"].append((start, count, desc))
            for sample in track["selected"][start:start + count]:
                sample["out_rel"] = rel
                size = int(sample["size"])
                if size > 0:
                    source_intervals.append((int(sample["offset"]), int(sample["offset"]) + size - 1))
                rel += size
    mdat_size = rel

    # Sort and coalesce selected source intervals across all tracks so an
    # interleaved audio/video mdat is fetched in a handful of range requests,
    # not once per sample. Spool fetched bytes to disk to keep memory bounded.
    source_intervals.sort()
    merged: List[Tuple[int, int]] = []
    for start, end in source_intervals:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    spool_ranges: List[Tuple[int, int, int]] = []
    with spool_tmp.open("wb") as spool:
        for start, end in merged:
            spool_offset = spool.tell()
            data = reader.read(start, end)
            expected = end - start + 1
            if len(data) != expected:
                raise PartialError("short read while assembling MP4 samples")
            spool.write(data)
            spool_ranges.append((start, spool_offset))

    import bisect

    range_starts = [item[0] for item in spool_ranges]

    written = 0
    with spool_tmp.open("rb") as src, mdat_tmp.open("wb") as out:
        for track in selected_tracks:
            for sample in track["selected"]:
                offset = int(sample["offset"])
                size = int(sample["size"])
                idx = bisect.bisect_right(range_starts, offset) - 1
                if idx < 0:
                    raise PartialError("sample offset not covered by fetched ranges")
                range_start, spool_offset = spool_ranges[idx]
                src.seek(spool_offset + (offset - range_start))
                data = src.read(size)
                if len(data) != size:
                    raise PartialError("failed to read selected sample bytes from spool")
                out.write(data)
                written += len(data)
    if written != mdat_size:
        raise PartialError("assembled MP4 sample payload does not match sample table sizes")

    def build_moov_bytes(use_co64: bool, base_offset: int) -> bytes:
        new_moov_children: List[Dict[str, Any]] = []
        max_track_movie_duration = 0
        for track in selected_tracks:
            offsets = [base_offset + rel_start for rel_start in track["group_start_rels"]]
            new_trak = _rebuild_track_for_output(
                track,
                use_co64=use_co64,
                chunk_offsets=offsets,
                movie_timescale=moov["movie_timescale"],
            )
            new_moov_children.append(new_trak)
            max_track_movie_duration = max(
                max_track_movie_duration,
                int(round(track["media_sum"] * moov["movie_timescale"] / track["timescale"])),
            )
        final_children: List[Dict[str, Any]] = []
        for child in moov["children"]:
            typ = child.get("type")
            if typ == b"mvhd":
                final_children.append(_swap_duration_mvhd(child, max_track_movie_duration))
            elif typ == b"trak":
                continue
            else:
                final_children.append(child)
        # Put rebuilt tracks after mvhd-ish boxes; order is not strictly required.
        insert_at = 1 if final_children and final_children[0].get("type") == b"mvhd" else 0
        final_children[insert_at:insert_at] = new_moov_children
        moov_payload = b"".join(_serialize_box(c) for c in final_children)
        return _pack_box(b"moov", moov_payload)

    # Determine whether 32-bit stco offsets suffice.
    use_co64 = False
    mdat_header_len = 8 if mdat_size + 8 <= 0xFFFFFFFF else 16
    placeholder_moov = build_moov_bytes(use_co64, 0)
    if len(ftyp_bytes) + len(placeholder_moov) + mdat_header_len + mdat_size > 0xFFFFFFFF:
        use_co64 = True
        placeholder_moov = build_moov_bytes(use_co64, 0)
    mdat_data_start = len(ftyp_bytes) + len(placeholder_moov) + mdat_header_len
    final_moov = build_moov_bytes(use_co64, mdat_data_start)
    if len(final_moov) != len(placeholder_moov):
        # Offsets should not change the length; fail loudly rather than corrupting offsets.
        raise PartialError("internal MP4 moov size changed while writing chunk offsets")

    out_tmp = _unique_temp(target, ".tmp")
    try:
        with out_tmp.open("wb") as out:
            out.write(ftyp_bytes)
            out.write(final_moov)
            if mdat_header_len == 8:
                out.write(struct.pack(">I4s", mdat_size + 8, b"mdat"))
            else:
                out.write(struct.pack(">I4sQ", 1, b"mdat", mdat_size + 16))
            with mdat_tmp.open("rb") as src:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        os.replace(out_tmp, target)
    except Exception:
        _remove_quiet(out_tmp)
        raise
    return {"output_bytes": len(ftyp_bytes) + len(final_moov) + mdat_header_len + mdat_size}


def _scan_mp4_top_level(reader: RemoteRangeReader) -> Tuple[Optional[bytes], int, int]:
    total = reader.total_size
    pos = 0
    ftyp: Optional[bytes] = None
    while pos + 8 <= total:
        header_end = min(total - 1, pos + 15)
        hdr = reader.read(pos, header_end)
        try:
            size, typ, header = _header_from_bytes(hdr, 0)
        except ValueError as exc:
            raise PartialFallback(f"malformed top-level MP4 box: {exc}") from exc
        if size == 0:
            size = total - pos
        if size < header or pos + size > total:
            raise PartialFallback("malformed top-level MP4 box size")
        if typ == b"ftyp":
            ftyp = reader.read(pos, pos + size - 1)
        elif typ == b"moov":
            if size > MAX_MOOV_BYTES:
                raise PartialFallback(f"MP4 moov box is too large ({size} bytes)")
            return ftyp, pos, size
        elif typ == b"moof":
            raise PartialFallback("fragmented MP4 (moof) is not supported by the progressive partial engine")
        pos += size
    raise PartialFallback("no moov box found (not a progressive MP4 or malformed)")


def _default_ftyp() -> bytes:
    payload = b"isom" + struct.pack(">I", 0x200) + b"isomiso2avc1mp41"
    return _pack_box(b"ftyp", payload)


def partial_http_mp4(
    url: str,
    out_dir: Any,
    section: str,
    *,
    filename_base: Optional[str] = None,
    title: Optional[str] = None,
    max_bytes: int = 0,
    ffmpeg: Optional[str] = None,
    user_agent: str = "",
    referer: Optional[str] = None,
    timeout: float = 30.0,
    retries: int = 2,
    allow_exact_trim: bool = True,
) -> Dict[str, Any]:
    """Fetch only the MP4 byte ranges needed for ``section`` and rebuild a clip."""
    start, end = parse_section_seconds(section)
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    client = HttpClient(
        user_agent=user_agent,
        referer=referer,
        timeout=timeout,
        retries=retries,
        max_bytes=max_bytes,
    )
    probe = client.probe_range(url)
    if not probe.range_supported:
        raise PartialFallback("server does not support HTTP Range; cannot partial-fetch progressive MP4")
    if not probe.total_size:
        raise PartialFallback("server did not report a total content length")
    if not re.search(r"mp4|quicktime|m4v", (probe.content_type or "").lower()):
        # Content-Type can be octet-stream; the box parser below is the real check.
        pass
    reader = RemoteRangeReader(client, probe)
    ftyp, moov_start, moov_size = _scan_mp4_top_level(reader)
    moov_bytes = reader.read(moov_start, moov_start + moov_size - 1)
    moov = _parse_moov(moov_bytes)
    if ftyp is None:
        ftyp = _default_ftyp()
    source_duration = moov.get("source_duration")
    effective_end = min(end, float(source_duration)) if source_duration else end
    if effective_end <= start:
        raise PartialRangeError(
            f"section {section} starts at/after media duration"
            + (f" {source_duration:.1f}s" if source_duration else "")
        )
    selected_tracks, aligned_start, aligned_end, effective_end = _select_mp4_samples(
        moov, start, effective_end
    )
    if not selected_tracks:
        raise PartialFallback("no selectable audio/video samples in the MP4")
    target = _target_path(out, filename_base, ".mp4")
    mdat_tmp = _unique_temp(target, ".mdat")
    spool_tmp = _unique_temp(target, ".spool")
    aligned_tmp = _unique_temp(target, ".aligned.mp4")
    trim_tmp: Optional[Path] = None
    try:
        _assemble_mp4(moov, selected_tracks, ftyp, reader, aligned_tmp, mdat_tmp, spool_tmp)
        requested_duration = effective_end - start
        start_diff = abs(start - aligned_start)
        end_diff = abs(effective_end - aligned_end)
        exact_needed = start_diff > 0.001 or end_diff > 0.01
        ffmpeg_bin = _ffmpeg_ok(ffmpeg)
        exact = False
        warning = ""
        target_path = target
        if exact_needed and ffmpeg_bin and allow_exact_trim:
            trim_tmp = _unique_temp(target, ".exact.mp4")
            ok, detail = _ffmpeg_exact_trim(
                aligned_tmp,
                trim_tmp,
                seek=max(0.0, start - aligned_start),
                duration=requested_duration,
                ffmpeg=ffmpeg_bin,
            )
            if ok:
                os.replace(trim_tmp, target_path)
                trim_tmp = None
                exact = True
                actual_start, actual_end = start, effective_end
            else:
                warning = f"exact trim with ffmpeg failed ({detail}); kept keyframe-aligned clip"
        if not exact:
            os.replace(aligned_tmp, target_path)
            actual_start, actual_end = aligned_start, aligned_end
            if not exact_needed:
                exact = True
            elif not ffmpeg_bin:
                warning = "ffmpeg unavailable; kept keyframe-aligned clip covering the requested section"
        pre_roll = 0.0 if exact else max(0.0, start - actual_start)
        return {
            "path": str(target_path),
            "method": "partial-mp4",
            "section_engine": "native-mp4",
            "section": section,
            "section_aligned_start": round(actual_start, 3),
            "section_aligned_end": round(actual_end, 3),
            "section_exact": bool(exact),
            "section_keyframe_aligned": not exact,
            "section_pre_roll": round(pre_roll, 3),
            "section_warning": warning or None,
            "duration_estimate": round(max(0.0, actual_end - actual_start), 3),
            "bytes_transferred": client.bytes_received,
            "requests": client.requests,
            "source_duration": round(float(source_duration), 3) if source_duration else None,
            "container": "mp4",
            "output_bytes": target_path.stat().st_size,
        }
    finally:
        _remove_quiet(mdat_tmp)
        _remove_quiet(spool_tmp)
        _remove_quiet(aligned_tmp)
        if trim_tmp is not None:
            _remove_quiet(trim_tmp)


# ---------------------------------------------------------------------------
# HLS VOD playlists
# ---------------------------------------------------------------------------

def _parse_attrs(text: str) -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i] in " ,":
            i += 1
        if i >= n:
            break
        key_start = i
        while i < n and text[i] not in "=,":
            i += 1
        key = text[key_start:i].strip()
        if i >= n or text[i] != "=":
            break
        i += 1
        if i < n and text[i] == '"':
            i += 1
            val_start = i
            while i < n and text[i] != '"':
                i += 1
            value = text[val_start:i]
            i += 1
        else:
            val_start = i
            while i < n and text[i] != ",":
                i += 1
            value = text[val_start:i].strip()
        if key:
            attrs[key.upper()] = value
    return attrs


def _parse_byterange_spec(spec: str, *, previous_end: Optional[int] = None) -> Tuple[int, int]:
    """Return (offset, length) from ``n[@o]``."""
    raw = str(spec or "").strip().strip('"')
    m = re.match(r"^(\d+)(?:@(\d+))?$", raw)
    if not m:
        raise PartialFallback(f"malformed HLS BYTERANGE value: {spec!r}")
    length = int(m.group(1))
    if m.group(2) is not None:
        offset = int(m.group(2))
    elif previous_end is not None:
        offset = previous_end
    else:
        offset = 0
    if length <= 0 or offset < 0:
        raise PartialFallback(f"invalid HLS BYTERANGE value: {spec!r}")
    return offset, length


def _hls_first_line_is_m3u8(text: str) -> bool:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped.startswith("#EXTM3U")
    return False


def _parse_hls_master(text: str, base_url: str) -> Optional[List[Dict[str, Any]]]:
    variants: List[Dict[str, Any]] = []
    pending_inf: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-SESSION-KEY:"):
            attrs = _parse_attrs(line.split(":", 1)[1])
            method = (attrs.get("METHOD") or "NONE").strip().upper()
            if method != "NONE":
                raise PartialDRMError(
                    f"HLS playlist declares encryption (SESSION-KEY METHOD={method}); encrypted/DRM streams are not supported"
                )
            continue
        if line.startswith("#EXT-X-STREAM-INF:"):
            pending_inf = line.split(":", 1)[1]
            continue
        if line.startswith("#"):
            continue
        if pending_inf is not None:
            attrs = _parse_attrs(pending_inf)
            bandwidth = 0
            try:
                bandwidth = int(re.sub(r"[^0-9].*$", "", attrs.get("BANDWIDTH", "") or "0") or 0)
            except ValueError:
                bandwidth = 0
            height = 0
            width = 0
            res = attrs.get("RESOLUTION", "")
            m = re.match(r"^(\d+)x(\d+)$", res.strip(), re.I)
            if m:
                width, height = int(m.group(1)), int(m.group(2))
            variants.append({
                "url": urllib.parse.urljoin(base_url, line),
                "bandwidth": bandwidth,
                "width": width,
                "height": height,
                "attrs": attrs,
            })
            pending_inf = None
    return variants or None


def _select_hls_variant(variants: List[Dict[str, Any]], max_height: int) -> Dict[str, Any]:
    capped = [v for v in variants if max_height <= 0 or v["height"] <= max_height]
    pool = capped or variants
    return max(pool, key=lambda v: (v["height"], v["bandwidth"]))


def _parse_hls_media(text: str, base_url: str) -> Dict[str, Any]:
    segments: List[Dict[str, Any]] = []
    has_endlist = False
    current_map: Optional[Dict[str, Any]] = None
    pending_duration: Optional[float] = None
    pending_title: Optional[str] = None
    pending_byterange: Optional[str] = None
    last_byterange_end: Dict[str, int] = {}
    total = 0.0
    line_no = 0
    for raw in text.splitlines():
        line_no += 1
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.startswith("#EXT-X-ENDLIST"):
                has_endlist = True
            elif line.startswith("#EXT-X-KEY:") or line.startswith("#EXT-X-SESSION-KEY:"):
                attrs = _parse_attrs(line.split(":", 1)[1])
                method = (attrs.get("METHOD") or "NONE").strip().upper()
                if method != "NONE":
                    raise PartialDRMError(
                        f"HLS playlist is encrypted (METHOD={method}); encrypted/DRM streams are not supported "
                        "and no keys or bypasses are used"
                    )
            elif line.startswith("#EXT-X-MAP:"):
                attrs = _parse_attrs(line.split(":", 1)[1])
                uri = attrs.get("URI")
                if not uri:
                    raise PartialFallback("HLS EXT-X-MAP has no URI")
                map_url = urllib.parse.urljoin(base_url, uri)
                map_range = attrs.get("BYTERANGE")
                parsed_range = _parse_byterange_spec(map_range) if map_range else None
                current_map = {"url": map_url, "byterange": parsed_range}
            elif line.startswith("#EXTINF:"):
                value = line.split(":", 1)[1]
                dur_text = value.split(",", 1)[0].strip()
                try:
                    pending_duration = float(dur_text)
                except ValueError as exc:
                    raise PartialFallback(f"malformed HLS EXTINF duration: {dur_text!r}") from exc
                pending_title = value.split(",", 1)[1].strip() if "," in value else ""
                if pending_duration <= 0:
                    raise PartialFallback(f"invalid HLS segment duration: {pending_duration}")
            elif line.startswith("#EXT-X-BYTERANGE:"):
                pending_byterange = line.split(":", 1)[1].strip()
            continue
        if pending_duration is None:
            raise PartialFallback(f"malformed HLS playlist: URI without EXTINF at line {line_no}")
        url = urllib.parse.urljoin(base_url, line)
        byterange = None
        if pending_byterange:
            prev = last_byterange_end.get(url)
            offset, length = _parse_byterange_spec(pending_byterange, previous_end=prev)
            byterange = (offset, length)
            last_byterange_end[url] = offset + length
        segments.append({
            "url": url,
            "duration": float(pending_duration),
            "title": pending_title or "",
            "start": total,
            "end": total + float(pending_duration),
            "byterange": byterange,
            "map": current_map,
        })
        total += float(pending_duration)
        pending_duration = None
        pending_title = None
        pending_byterange = None
    if not segments:
        raise PartialFallback("HLS media playlist has no segments")
    if not has_endlist:
        raise PartialFallback("live HLS playlist (no #EXT-X-ENDLIST) is not supported")
    return {"segments": segments, "total_duration": total, "has_endlist": has_endlist}


def _fetch_media_to_handle(
    client: HttpClient,
    url: str,
    out: Any,
    *,
    byte_range: Optional[Tuple[int, int]] = None,
    max_segment_bytes: int = 512 * 1024 * 1024,
) -> int:
    """Stream one media resource (or Range slice) into ``out``; return bytes written."""
    headers: Dict[str, str] = {}
    expected: Optional[int] = None
    if byte_range is not None:
        offset, length = byte_range
        end = offset + length - 1
        headers["Range"] = f"bytes={offset}-{end}"
        expected = length
        remaining = client.remaining()
        if remaining is not None and expected > remaining:
            raise PartialLimitError(
                f"partial download needs {expected} bytes for a segment but only {remaining} remain under the size cap"
            )
    with client.open(url, headers=headers) as resp:
        status = getattr(resp, "status", None) or resp.getcode()
        if byte_range is not None:
            if status == 200:
                raise PartialFallback("server ignored HTTP Range for an HLS BYTERANGE segment")
            if status != 206:
                raise PartialError(f"unexpected HTTP status {status} for HLS segment {url}")
            cr = resp.headers.get("Content-Range") or ""
            m = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", cr, re.I)
            if not m or int(m.group(1)) != byte_range[0] or int(m.group(2)) < byte_range[0] + byte_range[1] - 1:
                raise PartialError(f"unexpected Content-Range for HLS segment {url}: {cr!r}")
        elif status not in (200, 206):
            raise PartialError(f"unexpected HTTP status {status} for HLS segment {url}")
        total = 0
        while True:
            if client.max_bytes:
                remaining = client.max_bytes - client.bytes_received
                if remaining <= 0:
                    raise PartialLimitError(
                        f"partial download exceeded the size cap ({client.max_bytes} bytes) while transferring; stopped"
                    )
                want = min(65536, remaining)
            else:
                want = 65536
            piece = resp.read(want)
            if not piece:
                break
            total += len(piece)
            if total > max_segment_bytes:
                raise PartialLimitError(f"HLS segment exceeds the {max_segment_bytes}-byte safety cap")
            client._count(piece)
            out.write(piece)
    if expected is not None and total != expected:
        raise PartialError(f"short HLS byte-range segment: got {total} of {expected} bytes")
    if total == 0:
        raise PartialError(f"empty HLS segment: {url}")
    return total


def _fetch_hls_manifest(client: HttpClient, url: str) -> Tuple[str, str]:
    data, final_url, _ctype = client.fetch_bytes(url, max_bytes=MAX_PLAYLIST_BYTES)
    try:
        text = data.decode("utf-8-sig", errors="replace")
    except Exception as exc:  # noqa: BLE001
        raise PartialFallback(f"could not decode HLS playlist: {exc}") from exc
    if not _hls_first_line_is_m3u8(text):
        raise PartialFallback("response is not an HLS playlist (#EXTM3U missing)")
    return text, final_url


def partial_hls(
    url: str,
    out_dir: Any,
    section: str,
    *,
    filename_base: Optional[str] = None,
    max_bytes: int = 0,
    ffmpeg: Optional[str] = None,
    user_agent: str = "",
    referer: Optional[str] = None,
    timeout: float = 30.0,
    retries: int = 2,
    max_height: int = 1080,
    allow_exact_trim: bool = True,
) -> Dict[str, Any]:
    """Fetch only the HLS segments covering ``section`` and assemble/trim them."""
    start, end = parse_section_seconds(section)
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    client = HttpClient(
        user_agent=user_agent, referer=referer, timeout=timeout, retries=retries, max_bytes=max_bytes
    )
    playlist_url = url
    text, base_url = _fetch_hls_manifest(client, playlist_url)
    variant_desc = ""
    for _depth in range(3):
        variants = _parse_hls_master(text, base_url)
        if not variants:
            break
        chosen = _select_hls_variant(variants, max_height)
        variant_desc = f"{chosen.get('width')}x{chosen.get('height')} {chosen.get('bandwidth')}bps"
        playlist_url = chosen["url"]
        text, base_url = _fetch_hls_manifest(client, playlist_url)
    else:
        raise PartialFallback("nested HLS master playlists are too deep")
    if _parse_hls_master(text, base_url):
        raise PartialFallback("HLS master playlist did not resolve to a media playlist")
    media = _parse_hls_media(text, base_url)
    total_duration = float(media["total_duration"])
    effective_end = min(end, total_duration)
    if start >= effective_end:
        raise PartialRangeError(
            f"section starts at {start:g}s, beyond the HLS playlist duration of {total_duration:.1f}s"
        )
    selected = [seg for seg in media["segments"] if seg["end"] > start + 1e-9 and seg["start"] < effective_end - 1e-9]
    if not selected:
        raise PartialRangeError(f"no HLS segments overlap the requested section in {total_duration:.1f}s")
    aligned_start = float(selected[0]["start"])
    aligned_end = float(selected[-1]["end"])
    exact_needed = abs(start - aligned_start) > 0.01 or abs(effective_end - aligned_end) > 0.01
    ffmpeg_bin = _ffmpeg_ok(ffmpeg)
    target_ext = ".mp4" if ffmpeg_bin else ".ts"
    target = _target_path(out, filename_base, target_ext)
    raw_tmp = _unique_temp(target, ".part")
    converted_tmp: Optional[Path] = None
    try:
        map_cache: Dict[Tuple[str, Optional[Tuple[int, int]]], bytes] = {}
        last_map_key: Optional[Tuple[str, Optional[Tuple[int, int]]]] = None
        wrote_any = False
        with raw_tmp.open("wb") as fh:
            for seg in selected:
                map_info = seg.get("map")
                if map_info:
                    key = (map_info["url"], map_info.get("byterange"))
                    if key != last_map_key:
                        if key not in map_cache:
                            buf = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
                            try:
                                _fetch_media_to_handle(
                                    client, map_info["url"], buf,
                                    byte_range=map_info.get("byterange"),
                                    max_segment_bytes=16 * 1024 * 1024,
                                )
                                buf.seek(0)
                                map_cache[key] = buf.read()
                            finally:
                                buf.close()
                        data = map_cache[key]
                        fh.write(data)
                        last_map_key = key
                else:
                    last_map_key = None
                _fetch_media_to_handle(client, seg["url"], fh, byte_range=seg.get("byterange"))
                wrote_any = True
        if not wrote_any or raw_tmp.stat().st_size == 0:
            raise PartialError("HLS partial fetch produced no media bytes")
        with raw_tmp.open("rb") as fh:
            head = fh.read(4)
        is_ts = head[:1] == b"\x47" and not any(seg.get("map") for seg in selected)
        raw_is_mp4 = any(seg.get("map") for seg in selected) or (not is_ts)
        raw_ext = ".mp4" if raw_is_mp4 else ".ts"
        exact = False
        warning = ""
        target_path = target
        if ffmpeg_bin:
            converted_tmp = _unique_temp(target, ".ffmpeg.mp4")
            if exact_needed and allow_exact_trim:
                ok, detail = _ffmpeg_exact_trim(
                    raw_tmp, converted_tmp,
                    seek=max(0.0, start - aligned_start),
                    duration=max(0.001, effective_end - start),
                    ffmpeg=ffmpeg_bin,
                )
                if ok:
                    os.replace(converted_tmp, target_path)
                    converted_tmp = None
                    exact = True
                    actual_start, actual_end = start, effective_end
                else:
                    warning = f"exact trim with ffmpeg failed ({detail}); kept segment-aligned clip"
            else:
                ok, detail = _ffmpeg_copy_remux(raw_tmp, converted_tmp, ffmpeg_bin)
                if ok:
                    os.replace(converted_tmp, target_path)
                    converted_tmp = None
                    exact = True
                    actual_start, actual_end = aligned_start, aligned_end
                else:
                    warning = f"ffmpeg remux failed ({detail}); kept raw HLS segments"
        if not exact:
            nr = _target_path(out, filename_base, raw_ext)
            if nr != target_path:
                target_path = nr
            os.replace(raw_tmp, target_path)
            actual_start, actual_end = aligned_start, aligned_end
            if not exact_needed:
                exact = True
            elif not ffmpeg_bin:
                warning = "ffmpeg unavailable; kept segment-aligned clip covering the requested section"
        pre_roll = 0.0 if exact else max(0.0, start - actual_start)
        container = "ts" if target_path.suffix.lower() == ".ts" else "mp4"
        return {
            "path": str(target_path),
            "method": "partial-hls",
            "section_engine": "native-hls",
            "section": section,
            "section_aligned_start": round(actual_start, 3),
            "section_aligned_end": round(actual_end, 3),
            "section_exact": bool(exact),
            "section_keyframe_aligned": not exact,
            "section_pre_roll": round(pre_roll, 3),
            "section_warning": warning or None,
            "duration_estimate": round(max(0.0, actual_end - actual_start), 3),
            "bytes_transferred": client.bytes_received,
            "requests": client.requests,
            "source_duration": round(total_duration, 3),
            "container": container,
            "output_bytes": target_path.stat().st_size,
            "hls_variant": variant_desc or None,
            "hls_segments_selected": len(selected),
            "hls_segments_total": len(media["segments"]),
        }
    finally:
        _remove_quiet(raw_tmp)
        if converted_tmp is not None:
            _remove_quiet(converted_tmp)


# ---------------------------------------------------------------------------
# DASH static MPDs
# ---------------------------------------------------------------------------

def _local_name(tag: Any) -> str:
    text = str(tag or "")
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _child(elem: Any, local_name: str) -> Any:
    if elem is None:
        return None
    for child in list(elem):
        if _local_name(child.tag) == local_name:
            return child
    return None


def _children(elem: Any, local_name: str) -> List[Any]:
    if elem is None:
        return []
    return [child for child in list(elem) if _local_name(child.tag) == local_name]


def _iter_local(elem: Any, local_name: str) -> List[Any]:
    return [node for node in elem.iter() if _local_name(node.tag) == local_name]


def _parse_iso8601_duration(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    text = str(value).strip()
    m = re.match(
        r"^P(?:(?P<days>\d+(?:\.\d+)?)D)?(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?"
        r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$",
        text,
    )
    if not m:
        return None
    days = float(m.group("days") or 0)
    hours = float(m.group("hours") or 0)
    minutes = float(m.group("minutes") or 0)
    seconds = float(m.group("seconds") or 0)
    return days * 86400.0 + hours * 3600.0 + minutes * 60.0 + seconds


def _dash_fill_template(
    template: str,
    *,
    rep_id: str,
    bandwidth: str,
    number: Optional[int] = None,
    time_value: Optional[int] = None,
) -> str:
    def repl(match: re.Match) -> str:
        whole = match.group(0)
        if whole == "$$":
            return "$"
        name = match.group(1)
        width_text = match.group(2)
        if name == "RepresentationID":
            value: Any = rep_id
        elif name == "Bandwidth":
            value = bandwidth
        elif name == "Number":
            if number is None:
                raise PartialFallback("DASH URL template uses $Number$ without segment number")
            value = int(number)
        elif name == "Time":
            if time_value is None:
                raise PartialFallback("DASH URL template uses $Time$ without segment time")
            value = int(time_value)
        else:
            raise PartialFallback(f"unsupported DASH URL template variable: ${name}$")
        if width_text:
            width = int(width_text)
            return str(value).zfill(width) if str(value).isdigit() else str(value)
        return str(value)

    out = re.sub(r"\$\$|\$([A-Za-z]+)(?:%0?(\d+)d)?\$", repl, str(template or ""))
    return out


def _dash_base_url(manifest_url: str, chain: Sequence[Any]) -> str:
    base = manifest_url
    for elem in chain:
        base_el = _child(elem, "BaseURL")
        if base_el is not None and base_el.text and base_el.text.strip():
            base = urllib.parse.urljoin(base, base_el.text.strip())
    return base


def _dash_representation_track(
    rep: Any,
    aset: Any,
    period: Any,
    root: Any,
    manifest_url: str,
    period_start: float,
    period_duration: Optional[float],
) -> Dict[str, Any]:
    rep_id = str(rep.attrib.get("id") or rep.attrib.get("bandwidth") or "rep")
    bandwidth = str(rep.attrib.get("bandwidth") or "0")
    width = 0
    height = 0
    for attr_name, target in (("width", "width"), ("height", "height")):
        try:
            val = int(float(rep.attrib.get(attr_name) or aset.attrib.get("max" + attr_name.capitalize()) or 0))
        except ValueError:
            val = 0
        if target == "width":
            width = val
        else:
            height = val
    template_attrs: Dict[str, str] = {}
    timeline = None
    for elem in (period, aset, rep):
        tpl = _child(elem, "SegmentTemplate")
        if tpl is not None:
            template_attrs.update(dict(tpl.attrib))
            tl = _child(tpl, "SegmentTimeline")
            if tl is not None:
                timeline = tl
    if not template_attrs:
        raise PartialFallback("DASH representation uses SegmentBase/SegmentList (only SegmentTemplate is supported)")
    media_tpl = template_attrs.get("media")
    if not media_tpl:
        raise PartialFallback("DASH SegmentTemplate has no media template")
    init_tpl = template_attrs.get("initialization")
    try:
        timescale = int(template_attrs.get("timescale") or 1)
        start_number = int(template_attrs.get("startNumber") or 1)
        pto = int(template_attrs.get("presentationTimeOffset") or 0)
        duration_ticks = int(template_attrs.get("duration") or 0)
    except ValueError as exc:
        raise PartialFallback(f"invalid DASH SegmentTemplate numeric attribute: {exc}") from exc
    if timescale <= 0:
        raise PartialFallback("invalid DASH timescale")
    base_url = _dash_base_url(manifest_url, (root, period, aset, rep))
    timeline_segments: List[Tuple[int, int]] = []
    if timeline is not None:
        current_time: Optional[int] = None
        for s_elem in _children(timeline, "S"):
            try:
                dur = int(s_elem.attrib.get("d") or 0)
            except ValueError as exc:
                raise PartialFallback(f"invalid DASH SegmentTimeline d attribute: {exc}") from exc
            if dur <= 0:
                continue
            if s_elem.attrib.get("t") is not None:
                try:
                    current_time = int(s_elem.attrib["t"])
                except ValueError as exc:
                    raise PartialFallback(f"invalid DASH SegmentTimeline t attribute: {exc}") from exc
            if current_time is None:
                current_time = 0
            try:
                repeat = int(s_elem.attrib.get("r") or 0)
            except ValueError as exc:
                raise PartialFallback(f"invalid DASH SegmentTimeline r attribute: {exc}") from exc
            if repeat < 0:
                if period_duration is None:
                    raise PartialFallback("DASH SegmentTimeline r=-1 requires a known period duration")
                remaining_ticks = int(round(period_duration * timescale)) + pto - current_time
                repeat = max(0, (remaining_ticks + dur - 1) // dur - 1)
            if repeat > 100000 or len(timeline_segments) + repeat + 1 > 100000:
                raise PartialFallback("DASH SegmentTimeline has too many segments")
            for _ in range(repeat + 1):
                timeline_segments.append((int(current_time), dur))
                current_time += dur
    elif duration_ticks > 0:
        if period_duration is None:
            raise PartialFallback("DASH SegmentTemplate@duration needs a known period duration")
        total_ticks = int(round(period_duration * timescale)) + pto
        count = max(1, int((total_ticks + duration_ticks - 1) // duration_ticks))
        if count > 100000:
            raise PartialFallback("DASH SegmentTemplate produces too many segments")
        for i in range(count):
            timeline_segments.append((pto + i * duration_ticks, duration_ticks))
    else:
        raise PartialFallback("unsupported DASH SegmentTemplate (no SegmentTimeline or @duration)")
    if not timeline_segments:
        raise PartialFallback("DASH representation has no segments")
    segments: List[Dict[str, Any]] = []
    for idx, (seg_time, seg_dur) in enumerate(timeline_segments):
        number = start_number + idx
        start_sec = period_start + (seg_time - pto) / timescale
        end_sec = start_sec + seg_dur / timescale
        rel = _dash_fill_template(media_tpl, rep_id=rep_id, bandwidth=bandwidth, number=number, time_value=seg_time)
        segments.append({
            "number": number,
            "time": seg_time,
            "duration": seg_dur,
            "start": start_sec,
            "end": end_sec,
            "url": urllib.parse.urljoin(base_url, rel),
        })
    init_url = None
    if init_tpl:
        rel_init = _dash_fill_template(init_tpl, rep_id=rep_id, bandwidth=bandwidth)
        init_url = urllib.parse.urljoin(base_url, rel_init)
    return {
        "id": rep_id,
        "bandwidth": bandwidth,
        "width": width,
        "height": height,
        "timescale": timescale,
        "segments": segments,
        "init_url": init_url,
        "period_start": period_start,
    }


def _select_dash_representation(
    aset: Any,
    period: Any,
    root: Any,
    manifest_url: str,
    period_start: float,
    period_duration: Optional[float],
    max_height: int,
) -> Dict[str, Any]:
    reps = _children(aset, "Representation")
    if not reps:
        raise PartialFallback("DASH AdaptationSet has no Representation")
    tracks = [
        _dash_representation_track(rep, aset, period, root, manifest_url, period_start, period_duration)
        for rep in reps
    ]
    capped = [t for t in tracks if max_height <= 0 or t["height"] <= max_height or t["height"] == 0]
    pool = capped or tracks
    return max(pool, key=lambda t: (t["height"], int(t["bandwidth"] or 0) if str(t["bandwidth"]).isdigit() else 0))


def _dash_adaptation_kind(aset: Any) -> Optional[str]:
    ctype = str(aset.attrib.get("contentType") or "").lower()
    mime = str(aset.attrib.get("mimeType") or "").lower()
    if ctype == "video" or mime.startswith("video/"):
        return "video"
    if ctype == "audio" or mime.startswith("audio/"):
        return "audio"
    reps = _children(aset, "Representation")
    for rep in reps:
        rmime = str(rep.attrib.get("mimeType") or "").lower()
        if rmime.startswith("video/"):
            return "video"
        if rmime.startswith("audio/"):
            return "audio"
    return None


def _ffmpeg_mux_copy(track_paths: Sequence[Tuple[str, Path]], target: Path, ffmpeg: str, timeout: int = 1800) -> Tuple[bool, str]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for _kind, path in track_paths:
        command += ["-i", str(path)]
    maps: List[str] = []
    for idx, (kind, _path) in enumerate(track_paths):
        if kind == "video":
            maps += ["-map", f"{idx}:v:0"]
        elif kind == "audio":
            maps += ["-map", f"{idx}:a:0"]
    if not maps:
        return False, "no audio/video tracks to map"
    command += maps + ["-c", "copy", "-movflags", "+faststart", str(target)]
    code, detail = _run_ffmpeg(command, timeout=timeout)
    return code == 0 and target.is_file() and target.stat().st_size > 0, detail


def partial_dash(
    url: str,
    out_dir: Any,
    section: str,
    *,
    filename_base: Optional[str] = None,
    max_bytes: int = 0,
    ffmpeg: Optional[str] = None,
    user_agent: str = "",
    referer: Optional[str] = None,
    timeout: float = 30.0,
    retries: int = 2,
    max_height: int = 1080,
    allow_exact_trim: bool = True,
) -> Dict[str, Any]:
    """Fetch only the DASH SegmentTemplate segments covering ``section`` and mux them."""
    start, end = parse_section_seconds(section)
    ffmpeg_bin = _ffmpeg_ok(ffmpeg)
    if not ffmpeg_bin:
        raise PartialFallback("native DASH partial extraction needs ffmpeg to mux selected audio/video segments")
    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    client = HttpClient(
        user_agent=user_agent, referer=referer, timeout=timeout, retries=retries, max_bytes=max_bytes
    )
    data, manifest_url, _ctype = client.fetch_bytes(url, max_bytes=MAX_DASH_BYTES)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise PartialFallback(f"could not parse DASH MPD XML: {exc}") from exc
    if _local_name(root.tag) != "MPD":
        raise PartialFallback("response is not a DASH MPD")
    mpd_type = str(root.attrib.get("type") or "static").lower()
    if mpd_type != "static":
        raise PartialFallback(f"live/dynamic DASH MPD (type={mpd_type}) is not supported")
    if _iter_local(root, "ContentProtection"):
        raise PartialDRMError(
            "DASH MPD declares ContentProtection (DRM); encrypted streams are not supported and no keys are used"
        )
    source_duration = _parse_iso8601_duration(root.attrib.get("mediaPresentationDuration"))
    periods = _children(root, "Period")
    if len(periods) != 1:
        raise PartialFallback("native DASH supports exactly one Period")
    period = periods[0]
    period_start = _parse_iso8601_duration(period.attrib.get("start")) or 0.0
    period_duration = _parse_iso8601_duration(period.attrib.get("duration"))
    if period_duration is None and source_duration is not None:
        period_duration = max(0.0, source_duration - period_start)
    effective_duration = source_duration if source_duration is not None else (
        period_start + period_duration if period_duration is not None else None
    )
    effective_end = min(end, effective_duration) if effective_duration is not None else end
    if start >= effective_end:
        raise PartialRangeError(
            f"section starts at {start:g}s, beyond the DASH duration"
            + (f" of {effective_duration:.1f}s" if effective_duration else "")
        )
    adaptations = _children(period, "AdaptationSet")
    video_choices: List[Dict[str, Any]] = []
    audio_choices: List[Dict[str, Any]] = []
    for aset in adaptations:
        kind = _dash_adaptation_kind(aset)
        if kind not in ("video", "audio"):
            continue
        track = _select_dash_representation(aset, period, root, manifest_url, period_start, period_duration, max_height)
        track["kind"] = kind
        if kind == "video":
            video_choices.append(track)
        else:
            audio_choices.append(track)
    if not video_choices and not audio_choices:
        raise PartialFallback("DASH MPD has no video/audio AdaptationSet")
    selected_tracks: List[Dict[str, Any]] = []
    if video_choices:
        selected_tracks.append(max(video_choices, key=lambda t: (t["height"], int(t["bandwidth"] or 0) if str(t["bandwidth"]).isdigit() else 0)))
    if audio_choices:
        selected_tracks.append(max(audio_choices, key=lambda t: int(t["bandwidth"] or 0) if str(t["bandwidth"]).isdigit() else 0))
    for track in selected_tracks:
        selected = [s for s in track["segments"] if s["end"] > start + 1e-9 and s["start"] < effective_end - 1e-9]
        if not selected:
            raise PartialRangeError(
                f"no DASH {track['kind']} segments overlap the requested section"
            )
        track["selected"] = selected
    aligned_start = min(t["selected"][0]["start"] for t in selected_tracks)
    aligned_end = max(t["selected"][-1]["end"] for t in selected_tracks)
    exact_needed = abs(start - aligned_start) > 0.01 or abs(effective_end - aligned_end) > 0.01
    target = _target_path(out, filename_base, ".mp4")
    track_tmps: List[Path] = []
    aligned_tmp: Optional[Path] = None
    trim_tmp: Optional[Path] = None
    try:
        for track in selected_tracks:
            tmp = _unique_temp(target, f".{track['kind']}.mp4")
            track_tmps.append(tmp)
            with tmp.open("wb") as fh:
                if track.get("init_url"):
                    _fetch_media_to_handle(
                        client, track["init_url"], fh,
                        max_segment_bytes=32 * 1024 * 1024,
                    )
                for seg in track["selected"]:
                    _fetch_media_to_handle(client, seg["url"], fh)
            track["tmp"] = tmp
        aligned_tmp = _unique_temp(target, ".aligned.mp4")
        ok, detail = _ffmpeg_mux_copy(
            [(t["kind"], t["tmp"]) for t in selected_tracks], aligned_tmp, ffmpeg_bin
        )
        if not ok:
            raise PartialError(f"ffmpeg could not mux selected DASH segments: {detail}")
        exact = False
        warning = ""
        target_path = target
        if exact_needed and allow_exact_trim:
            trim_tmp = _unique_temp(target, ".exact.mp4")
            ok, detail = _ffmpeg_exact_trim(
                aligned_tmp, trim_tmp,
                seek=max(0.0, start - aligned_start),
                duration=max(0.001, effective_end - start),
                ffmpeg=ffmpeg_bin,
            )
            if ok:
                os.replace(trim_tmp, target_path)
                trim_tmp = None
                exact = True
                actual_start, actual_end = start, effective_end
            else:
                warning = f"exact trim with ffmpeg failed ({detail}); kept segment-aligned clip"
        if not exact:
            os.replace(aligned_tmp, target_path)
            aligned_tmp = None
            actual_start, actual_end = aligned_start, aligned_end
            if not exact_needed:
                exact = True
            else:
                warning = warning or "kept segment-aligned DASH clip covering the requested section"
        pre_roll = 0.0 if exact else max(0.0, start - actual_start)
        return {
            "path": str(target_path),
            "method": "partial-dash",
            "section_engine": "native-dash",
            "section": section,
            "section_aligned_start": round(actual_start, 3),
            "section_aligned_end": round(actual_end, 3),
            "section_exact": bool(exact),
            "section_keyframe_aligned": not exact,
            "section_pre_roll": round(pre_roll, 3),
            "section_warning": warning or None,
            "duration_estimate": round(max(0.0, actual_end - actual_start), 3),
            "bytes_transferred": client.bytes_received,
            "requests": client.requests,
            "source_duration": round(float(effective_duration), 3) if effective_duration else None,
            "container": "mp4",
            "output_bytes": target_path.stat().st_size,
            "dash_representations": [
                {"kind": t["kind"], "id": t["id"], "height": t["height"], "bandwidth": t["bandwidth"]}
                for t in selected_tracks
            ],
            "dash_segments_selected": sum(len(t["selected"]) for t in selected_tracks),
            "dash_segments_total": sum(len(t["segments"]) for t in selected_tracks),
        }
    finally:
        for tmp in track_tmps:
            _remove_quiet(tmp)
        if aligned_tmp is not None:
            _remove_quiet(aligned_tmp)
        if trim_tmp is not None:
            _remove_quiet(trim_tmp)


def partial_download(
    url: str,
    out_dir: Any,
    section: str,
    *,
    filename_base: Optional[str] = None,
    title: Optional[str] = None,
    max_bytes: int = 0,
    ffmpeg: Optional[str] = None,
    user_agent: str = "",
    referer: Optional[str] = None,
    timeout: float = 30.0,
    retries: int = 2,
    max_height: int = 1080,
) -> Dict[str, Any]:
    """Dispatch to the right native partial engine for a direct/stream URL."""
    path = urllib.parse.urlsplit(url).path.lower()
    if path.endswith(".m3u8"):
        return partial_hls(
            url, out_dir, section, filename_base=filename_base, max_bytes=max_bytes,
            ffmpeg=ffmpeg, user_agent=user_agent, referer=referer, timeout=timeout,
            retries=retries, max_height=max_height,
        )
    if path.endswith(".mpd"):
        return partial_dash(
            url, out_dir, section, filename_base=filename_base, max_bytes=max_bytes,
            ffmpeg=ffmpeg, user_agent=user_agent, referer=referer, timeout=timeout,
            retries=retries, max_height=max_height,
        )
    if path.endswith((".mp4", ".m4v", ".mov")):
        return partial_http_mp4(
            url, out_dir, section, filename_base=filename_base, title=title,
            max_bytes=max_bytes, ffmpeg=ffmpeg, user_agent=user_agent, referer=referer,
            timeout=timeout, retries=retries,
        )
    raise PartialFallback(f"native partial engine does not support this URL type ({path or 'no extension'})")

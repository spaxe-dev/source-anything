#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Offline deterministic tests for native time-range partial downloads."""
from __future__ import annotations

import contextlib
import io
import json
import re
import struct
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import partial  # noqa: E402
import sa  # noqa: E402


# ---------------------------------------------------------------------------
# Tiny synthetic MP4 builder (not real codec data; enough for box/sample tables)
# ---------------------------------------------------------------------------

def box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + typ + payload


def full_box(typ: bytes, payload: bytes, version: int = 0) -> bytes:
    return box(typ, bytes([version, 0, 0, 0]) + payload)


def _build_track(
    kind: str,
    *,
    timescale: int,
    delta: int,
    count: int,
    sample_size: int,
    chunk_offset: int,
    sync_every: int = 0,
    edit_media_time: int = 0,
    edit_entries: int = 1,
    encrypted: bool = False,
) -> bytes:
    handler = b"vide" if kind == "video" else b"soun"
    entry_type = b"avc1" if kind == "video" else b"mp4a"
    if encrypted:
        entry_type = b"encv" if kind == "video" else b"enca"
    stsd_entry = box(entry_type, b"\x00" * 78 if kind == "video" else b"\x00" * 28)
    stsd = full_box(b"stsd", struct.pack(">I", 1) + stsd_entry)

    stts = full_box(b"stts", struct.pack(">III", 1, count, delta))
    children = [stsd, stts]
    if kind == "video" and sync_every:
        syncs = list(range(1, count + 1, sync_every))
        stss = full_box(b"stss", struct.pack(">I", len(syncs)) + b"".join(struct.pack(">I", s) for s in syncs))
        children.append(stss)
    children.append(full_box(b"stsc", struct.pack(">IIII", 1, 1, count, 1)))
    children.append(full_box(b"stsz", struct.pack(">II", 0, count) + b"".join(struct.pack(">I", sample_size) for _ in range(count))))
    children.append(full_box(b"stco", struct.pack(">II", 1, chunk_offset)))
    stbl = box(b"stbl", b"".join(children))

    dinf = box(b"dinf", b"")
    minf_children = [box(b"vmhd" if kind == "video" else b"smhd", b"\x00" * 8), dinf, stbl]
    minf = box(b"minf", b"".join(minf_children))
    hdlr = full_box(b"hdlr", b"\x00" * 4 + handler + b"\x00" * 12 + b"handler\x00")
    mdhd = full_box(b"mdhd", struct.pack(">IIIIHH", 0, 0, timescale, delta * count, 0x55C4, 0))
    mdia = box(b"mdia", mdhd + hdlr + minf)

    movie_timescale = 1000
    movie_duration = int(round(delta * count * movie_timescale / timescale))
    tkhd = full_box(
        b"tkhd",
        struct.pack(">IIII", 0, 0, 1 if kind == "video" else 2, 0)
        + struct.pack(">I", movie_duration)
        + b"\x00" * 8
        + struct.pack(">hhhh", 0, 0, 0, 0)
        + b"\x00" * 36
        + struct.pack(">II", 640 << 16, 360 << 16),
    )
    trak_children = [tkhd]
    if edit_media_time or edit_entries > 1:
        entries = []
        for idx in range(edit_entries):
            mt = edit_media_time if idx == 0 else 0
            entries.append(struct.pack(">IiI", movie_duration, mt, 0x10000))
        elst = full_box(b"elst", struct.pack(">I", edit_entries) + b"".join(entries))
        trak_children.append(box(b"edts", elst))
    trak_children.append(mdia)
    return box(b"trak", b"".join(trak_children))


def build_synthetic_mp4(
    *,
    tail_moov: bool = False,
    encrypted: bool = False,
    audio_edit_offset: int = 0,
    edit_entries: int = 1,
    video_samples: int = 30,
    audio_samples: int = 60,
    sample_size_video: int = 400,
    sample_size_audio: int = 100,
) -> dict:
    """Return {'bytes', 'video_payloads', 'audio_payloads', 'duration'}."""
    ftyp = box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2avc1mp41")
    video_payloads = [
        (b"V%03d" % i) + bytes([(i * 17) % 256]) * (sample_size_video - 4) for i in range(video_samples)
    ]
    audio_payloads = [
        (b"A%03d" % i) + bytes([(i * 31) % 256]) * (sample_size_audio - 4) for i in range(audio_samples)
    ]
    video_blob = b"".join(video_payloads)
    audio_blob = b"".join(audio_payloads)
    movie_ts = 1000
    movie_dur = 15000  # 15s

    def make_moov(video_offset: int, audio_offset: int) -> bytes:
        mvhd = full_box(
            b"mvhd",
            struct.pack(">IIII", 0, 0, movie_ts, movie_dur) + b"\x00" * 80,
        )
        v = _build_track(
            "video", timescale=1000, delta=500, count=video_samples,
            sample_size=sample_size_video, chunk_offset=video_offset,
            sync_every=4, encrypted=encrypted,
        )
        a = _build_track(
            "audio", timescale=1000, delta=250, count=audio_samples,
            sample_size=sample_size_audio, chunk_offset=audio_offset,
            edit_media_time=audio_edit_offset, edit_entries=edit_entries, encrypted=encrypted,
        )
        return box(b"moov", mvhd + v + a)

    placeholder_moov = make_moov(0, 0)
    mdat_payload = video_blob + audio_blob
    mdat = box(b"mdat", mdat_payload)
    if tail_moov:
        data_offset = len(ftyp) + 8
        real_moov = make_moov(data_offset, data_offset + len(video_blob))
        data = ftyp + mdat + real_moov
    else:
        data_offset = len(ftyp) + len(placeholder_moov) + 8
        real_moov = make_moov(data_offset, data_offset + len(video_blob))
        data = ftyp + real_moov + mdat
    return {
        "bytes": data,
        "video_payloads": video_payloads,
        "audio_payloads": audio_payloads,
        "duration": 15.0,
    }


def output_sample_payloads(data: bytes) -> dict:
    """Parse our rebuilt MP4 and return track -> list of sample payload prefixes/bytes."""
    pos = 0
    moov_bytes = None
    mdat_start = None
    mdat_end = None
    while pos + 8 <= len(data):
        size = struct.unpack_from(">I", data, pos)[0]
        typ = data[pos + 4:pos + 8]
        if typ == b"moov":
            moov_bytes = data[pos:pos + size]
        elif typ == b"mdat":
            mdat_start = pos + 8
            mdat_end = pos + size
        pos += size
    assert moov_bytes is not None and mdat_start is not None and mdat_end is not None
    parsed = partial._parse_moov(moov_bytes)
    out = {}
    for track in parsed["tracks"]:
        kind = "video" if track["handler"] == b"vide" else "audio"
        payloads = []
        for sample in track["samples"]:
            off = sample["offset"]
            payloads.append(data[off:off + sample["size"]])
        out[kind] = payloads
    return out


# ---------------------------------------------------------------------------
# Local range-capable server
# ---------------------------------------------------------------------------

class LocalMediaServer:
    def __init__(self, files: dict, *, support_ranges: bool = True):
        self.files = dict(files)
        self.support_ranges = support_ranges
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                pass

            def _serve(self, method):
                path = self.path.split("?", 1)[0]
                body = outer.files.get(path)
                if body is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if isinstance(body, str):
                    body = body.encode("utf-8")
                rng = self.headers.get("Range")
                start, end = 0, len(body) - 1
                status = 200
                if rng and outer.support_ranges:
                    m = re.match(r"bytes=(\d+)-(\d*)$", rng.strip())
                    if not m:
                        self.send_response(416)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else len(body) - 1
                    end = min(end, len(body) - 1)
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(body)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = 206
                payload = body[start:end + 1]
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes" if outer.support_ranges else "none")
                self.send_header("Content-Length", str(len(payload)))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.end_headers()
                record = [path, rng, status, 0, method]
                outer.requests.append(record)
                if method == "HEAD":
                    return
                sent = 0
                try:
                    self.wfile.write(payload)
                    sent = len(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                record[3] = sent

            def do_GET(self):
                self._serve("GET")

            def do_HEAD(self):
                self._serve("HEAD")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def bytes_served(self, path=None) -> int:
        return sum(item[3] for item in self.requests if path is None or item[0] == path)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class SectionParsingTests(unittest.TestCase):
    def test_parse_timestamp_and_section(self) -> None:
        self.assertEqual(partial.parse_timestamp("90"), 90.0)
        self.assertEqual(partial.parse_timestamp("1:30"), 90.0)
        self.assertEqual(partial.parse_timestamp("00:01:30.5"), 90.5)
        self.assertEqual(partial.parse_section_seconds("00:04:25-00:04:43"), (265.0, 283.0))
        self.assertEqual(partial.parse_section_seconds("6-8"), (6.0, 8.0))
        with self.assertRaises(partial.PartialRangeError):
            partial.parse_section_seconds("8-6")


class Mp4PartialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_native_mp4_fetches_only_section_samples_and_rebuilds_valid_boxes(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]})
        try:
            result = partial.partial_http_mp4(
                server.base + "/video.mp4",
                self.out,
                "2-4",
                filename_base="clip",
                ffmpeg=None,
                user_agent="test-agent",
                retries=0,
            )
            self.assertEqual(result["method"], "partial-mp4")
            self.assertEqual(result["section_engine"], "native-mp4")
            self.assertEqual(Path(result["path"]).suffix, ".mp4")
            self.assertEqual(result["section_aligned_start"], 2.0)
            self.assertEqual(result["section_aligned_end"], 4.0)
            self.assertTrue(result["section_exact"])
            self.assertLess(result["bytes_transferred"], len(fixture["bytes"]) / 2)
            self.assertTrue(Path(result["path"]).is_file())
            payloads = output_sample_payloads(Path(result["path"]).read_bytes())
            # Keyframes at every 4 video samples (2s): section 2-4 selects video samples 4..7.
            self.assertEqual(payloads["video"], fixture["video_payloads"][4:8])
            # Audio is 0.25s/sample: section 2-4 selects samples 8..15.
            self.assertEqual(payloads["audio"], fixture["audio_payloads"][8:16])
            # The server should see a small number of Range requests, not per-sample reads.
            self.assertLessEqual(len(server.requests), 12)
            get_ranges = [item for item in server.requests if item[4] == "GET"]
            self.assertTrue(get_ranges)
            self.assertTrue(all(item[2] == 206 for item in get_ranges))
        finally:
            server.close()

    def test_native_mp4_handles_moov_at_end(self) -> None:
        fixture = build_synthetic_mp4(tail_moov=True)
        server = LocalMediaServer({"/tail.mp4": fixture["bytes"]})
        try:
            result = partial.partial_http_mp4(
                server.base + "/tail.mp4", self.out, "2-4", filename_base="tail",
                ffmpeg=None, user_agent="test-agent", retries=0,
            )
            self.assertTrue(Path(result["path"]).is_file())
            payloads = output_sample_payloads(Path(result["path"]).read_bytes())
            self.assertEqual(payloads["video"], fixture["video_payloads"][4:8])
            self.assertLess(result["bytes_transferred"], len(fixture["bytes"]) / 2)
        finally:
            server.close()

    def test_keyframe_aligned_without_ffmpeg_when_start_is_mid_gop(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]})
        try:
            result = partial.partial_http_mp4(
                server.base + "/video.mp4", self.out, "2.5-3.5", filename_base="mid",
                ffmpeg=None, user_agent="test-agent", retries=0,
            )
            self.assertFalse(result["section_exact"])
            self.assertTrue(result["section_keyframe_aligned"])
            self.assertEqual(result["section_aligned_start"], 2.0)
            self.assertEqual(result["section_pre_roll"], 0.5)
            self.assertIn("ffmpeg unavailable", result["section_warning"])
            payloads = output_sample_payloads(Path(result["path"]).read_bytes())
            self.assertEqual(payloads["video"][0], fixture["video_payloads"][4])
            self.assertEqual(len(payloads["video"]), 3)
        finally:
            server.close()

    def test_missing_range_support_falls_back_without_reading_whole_file(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]}, support_ranges=False)
        try:
            with self.assertRaises(partial.PartialFallback) as ctx:
                partial.partial_http_mp4(
                    server.base + "/video.mp4", self.out, "2-4", filename_base="none",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
            self.assertIn("Range", str(ctx.exception))
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0][0], "/video.mp4")
            self.assertEqual(server.requests[0][1], "bytes=0-0")
            self.assertEqual(server.requests[0][2], 200)
        finally:
            server.close()

    def test_encrypted_sample_entry_raises_drm_error_without_fetching_samples(self) -> None:
        fixture = build_synthetic_mp4(encrypted=True)
        server = LocalMediaServer({"/drm.mp4": fixture["bytes"]})
        try:
            with self.assertRaises(partial.PartialDRMError):
                partial.partial_http_mp4(
                    server.base + "/drm.mp4", self.out, "2-4", filename_base="drm",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
            # Only preflight + box scan/moov were read, never the sample payload ranges.
            self.assertLess(server.bytes_served(), len(fixture["bytes"]) * 0.8)
        finally:
            server.close()

    def test_complex_edit_list_falls_back(self) -> None:
        fixture = build_synthetic_mp4(edit_entries=2)
        server = LocalMediaServer({"/edit.mp4": fixture["bytes"]})
        try:
            with self.assertRaises(partial.PartialFallback):
                partial.partial_http_mp4(
                    server.base + "/edit.mp4", self.out, "2-4", filename_base="edit",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
        finally:
            server.close()

    def test_section_beyond_duration_raises_range_error(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]})
        try:
            with self.assertRaises(partial.PartialRangeError):
                partial.partial_http_mp4(
                    server.base + "/video.mp4", self.out, "99-102", filename_base="late",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
        finally:
            server.close()

    def test_ffmpeg_exact_trim_is_used_for_mid_keyframe_request(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]})
        calls = {}

        def fake_trim(source, target, *, seek, duration, ffmpeg, timeout=1800):
            calls.update({"source": Path(source), "target": Path(target), "seek": seek, "duration": duration, "ffmpeg": ffmpeg})
            Path(target).write_bytes(Path(source).read_bytes())
            return True, ""

        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(partial, "_ffmpeg_exact_trim", side_effect=fake_trim):
                result = partial.partial_http_mp4(
                    server.base + "/video.mp4", self.out, "2.5-3.5", filename_base="exact",
                    ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0,
                )
            self.assertTrue(result["section_exact"])
            self.assertFalse(result["section_keyframe_aligned"])
            self.assertEqual(result["section_aligned_start"], 2.5)
            self.assertEqual(result["section_aligned_end"], 3.5)
            self.assertAlmostEqual(calls["seek"], 0.5, places=3)
            self.assertAlmostEqual(calls["duration"], 1.0, places=3)
            self.assertEqual(Path(result["path"]).suffix, ".mp4")
        finally:
            server.close()

    def test_download_any_uses_native_partial_engine_for_direct_mp4(self) -> None:
        fixture = build_synthetic_mp4()
        server = LocalMediaServer({"/video.mp4": fixture["bytes"]})
        try:
            records = sa.download_any(
                server.base + "/video.mp4",
                self.out,
                section="2-4",
                max_mb=1,
                allow_install=False,
                timeout=20,
            )
            self.assertEqual(len(records), 1)
            entry = records[0]["entry"]
            self.assertEqual(entry["method"], "partial-mp4")
            self.assertEqual(entry["section"], "2-4")
            self.assertEqual(entry["section_engine"], "native-mp4")
            self.assertTrue(entry["section_exact"])
            self.assertLess(entry["section_bytes_transferred"], len(fixture["bytes"]) / 2)
            self.assertLess(server.bytes_served(), len(fixture["bytes"]) / 2)
        finally:
            server.close()

    def test_download_any_falls_back_when_native_engine_reports_fallback(self) -> None:
        fake_record = {"entry": {"file": "fallback.mp4", "method": "yt-dlp", "section": "2-4"}, "path": "/tmp/fallback.mp4"}
        stderr = io.StringIO()
        with mock.patch.object(partial, "partial_download", side_effect=partial.PartialFallback("not supported")), \
                mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), \
                mock.patch.object(sa, "download_via_ytdlp", return_value=fake_record) as legacy, \
                contextlib.redirect_stderr(stderr):
            records = sa.download_any(
                "http://example.invalid/clip.mp4", self.out, section="2-4", allow_install=False
            )
        self.assertEqual(records[0]["entry"]["method"], "yt-dlp")
        legacy.assert_called_once()
        self.assertIn("falling back", stderr.getvalue())

    def test_download_any_does_not_fallback_on_drm_error(self) -> None:
        fixture = build_synthetic_mp4(encrypted=True)
        server = LocalMediaServer({"/drm.mp4": fixture["bytes"]})
        try:
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_any(server.base + "/drm.mp4", self.out, section="2-4", allow_install=False)
            self.assertIn("encrypted", str(ctx.exception).lower())
        finally:
            server.close()


class HlsPartialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _media_playlist(self) -> str:
        return (
            "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n"
            + "".join(f"#EXTINF:4.0,\nseg_{i}.ts\n" for i in range(8))
            + "#EXT-X-ENDLIST\n"
        )

    def test_hls_selects_only_overlapping_segment_and_supports_ffmpeg_trim(self) -> None:
        files = {"/hls/index.m3u8": self._media_playlist()}
        for i in range(8):
            files[f"/hls/seg_{i}.ts"] = bytes([0x47]) + (b"T%03d" % i) * 200
        server = LocalMediaServer(files)
        calls = {}

        def fake_trim(source, target, *, seek, duration, ffmpeg, timeout=1800):
            calls.update({"seek": seek, "duration": duration})
            Path(target).write_bytes(b"trimmed")
            return True, ""

        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(partial, "_ffmpeg_exact_trim", side_effect=fake_trim):
                result = partial.partial_hls(
                    server.base + "/hls/index.m3u8", self.out, "6-8", filename_base="hls",
                    ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0,
                )
            self.assertEqual(result["method"], "partial-hls")
            self.assertEqual(result["hls_segments_selected"], 1)
            self.assertEqual(result["hls_segments_total"], 8)
            self.assertTrue(result["section_exact"])
            self.assertAlmostEqual(calls["seek"], 2.0, places=3)
            self.assertAlmostEqual(calls["duration"], 2.0, places=3)
            fetched = [item[0] for item in server.requests]
            self.assertEqual(fetched, ["/hls/index.m3u8", "/hls/seg_1.ts"])
            self.assertEqual(Path(result["path"]).suffix, ".mp4")
        finally:
            server.close()

    def test_hls_without_ffmpeg_returns_segment_bytes_or_ts(self) -> None:
        files = {"/hls/index.m3u8": self._media_playlist()}
        for i in range(8):
            files[f"/hls/seg_{i}.ts"] = bytes([0x47]) + (b"T%03d" % i) * 200
        server = LocalMediaServer(files)
        try:
            result = partial.partial_hls(
                server.base + "/hls/index.m3u8", self.out, "4-8", filename_base="raw",
                ffmpeg=None, user_agent="test-agent", retries=0,
            )
            self.assertEqual(Path(result["path"]).suffix, ".ts")
            self.assertEqual(Path(result["path"]).read_bytes(), files["/hls/seg_1.ts"])
            self.assertEqual(result["container"], "ts")
            self.assertEqual([item[0] for item in server.requests], ["/hls/index.m3u8", "/hls/seg_1.ts"])
        finally:
            server.close()

    def test_hls_master_playlist_picks_variant_within_height_cap(self) -> None:
        files = {
            "/hls/master.m3u8": (
                "#EXTM3U\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360\nlow/index.m3u8\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080\nhigh/index.m3u8\n"
            ),
            "/hls/low/index.m3u8": self._media_playlist(),
            "/hls/high/index.m3u8": self._media_playlist(),
        }
        for i in range(8):
            files[f"/hls/low/seg_{i}.ts"] = bytes([0x47]) + (b"L%03d" % i) * 200
            files[f"/hls/high/seg_{i}.ts"] = bytes([0x47]) + (b"H%03d" % i) * 200
        server = LocalMediaServer(files)
        try:
            result = partial.partial_hls(
                server.base + "/hls/master.m3u8", self.out, "0-4", filename_base="master360",
                ffmpeg=None, max_height=720, user_agent="test-agent", retries=0,
            )
            self.assertEqual(result["hls_variant"], "640x360 500000bps")
            self.assertEqual(Path(result["path"]).read_bytes(), files["/hls/low/seg_0.ts"])
            result2 = partial.partial_hls(
                server.base + "/hls/master.m3u8", self.out, "0-4", filename_base="master1080",
                ffmpeg=None, max_height=1080, user_agent="test-agent", retries=0,
            )
            self.assertEqual(result2["hls_variant"], "1920x1080 2500000bps")
            self.assertEqual(Path(result2["path"]).read_bytes(), files["/hls/high/seg_0.ts"])
        finally:
            server.close()

    def test_hls_byterange_and_init_map_fmp4(self) -> None:
        files = {
            "/fmp4/index.m3u8": (
                "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:4\n"
                '#EXT-X-MAP:URI="init.mp4"\n'
                "#EXTINF:4.0,\n#EXT-X-BYTERANGE:10@0\nseg.mp4\n"
                "#EXTINF:4.0,\n#EXT-X-BYTERANGE:10@10\nseg.mp4\n"
                "#EXT-X-ENDLIST\n"
            ),
            "/fmp4/init.mp4": b"INITDATA!!",
            "/fmp4/seg.mp4": b"0123456789abcdefghij",
        }
        server = LocalMediaServer(files)
        try:
            result = partial.partial_hls(
                server.base + "/fmp4/index.m3u8", self.out, "4-8", filename_base="fmp4",
                ffmpeg=None, user_agent="test-agent", retries=0,
            )
            self.assertEqual(Path(result["path"]).suffix, ".mp4")
            self.assertEqual(
                Path(result["path"]).read_bytes(),
                b"INITDATA!!" + b"abcdefghij",
            )
            ranges = [item[1] for item in server.requests if item[0] == "/fmp4/seg.mp4"]
            self.assertEqual(ranges, ["bytes=10-19"])
        finally:
            server.close()

    def test_hls_encrypted_playlist_raises_drm_error_without_fetching_segments(self) -> None:
        playlist = (
            "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
            '#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
            "#EXTINF:4.0,\nseg_0.ts\n#EXT-X-ENDLIST\n"
        )
        server = LocalMediaServer({"/hls/index.m3u8": playlist, "/hls/seg_0.ts": b"\x47seg"})
        try:
            with self.assertRaises(partial.PartialDRMError):
                partial.partial_hls(
                    server.base + "/hls/index.m3u8", self.out, "0-4", filename_base="enc",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
            self.assertEqual([item[0] for item in server.requests], ["/hls/index.m3u8"])
        finally:
            server.close()

    def test_hls_live_playlist_without_endlist_falls_back(self) -> None:
        playlist = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg_0.ts\n"
        server = LocalMediaServer({"/hls/index.m3u8": playlist, "/hls/seg_0.ts": b"\x47seg"})
        try:
            with self.assertRaises(partial.PartialFallback):
                partial.partial_hls(
                    server.base + "/hls/index.m3u8", self.out, "0-4", filename_base="live",
                    ffmpeg=None, user_agent="test-agent", retries=0,
                )
        finally:
            server.close()


class DashPartialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _mpd(self, *, extra: str = "", content_protection: bool = False) -> str:
        prot = '<ContentProtection schemeIdUri="urn:uuid:test"/>' if content_protection else ""
        return f'''<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT16S">
  <Period id="0" start="PT0S">
    <AdaptationSet id="0" contentType="video">
      {prot}
      <Representation id="v360" mimeType="video/mp4" bandwidth="800000" width="640" height="360">
        <SegmentTemplate timescale="1000" initialization="init-$RepresentationID$.m4s" media="chunk-$RepresentationID$-$Number%05d$.m4s" startNumber="1">
          <SegmentTimeline><S t="0" d="4000" r="3"/></SegmentTimeline>
        </SegmentTemplate>
      </Representation>
      <Representation id="v720" mimeType="video/mp4" bandwidth="2000000" width="1280" height="720">
        <SegmentTemplate timescale="1000" initialization="init-$RepresentationID$.m4s" media="chunk-$RepresentationID$-$Number%05d$.m4s" startNumber="1">
          <SegmentTimeline><S t="0" d="4000" r="3"/></SegmentTimeline>
        </SegmentTemplate>
      </Representation>
    </AdaptationSet>
    <AdaptationSet id="1" contentType="audio">
      <Representation id="a1" mimeType="audio/mp4" bandwidth="96000">
        <SegmentTemplate timescale="1000" initialization="init-$RepresentationID$.m4s" media="chunk-$RepresentationID$-$Number%05d$.m4s" startNumber="1">
          <SegmentTimeline><S t="0" d="4000" r="3"/></SegmentTimeline>
        </SegmentTemplate>
      </Representation>
    </AdaptationSet>
    {extra}
  </Period>
</MPD>'''

    def _files(self) -> dict:
        files = {"/dash/manifest.mpd": self._mpd()}
        for rep in ("v360", "v720", "a1"):
            files[f"/dash/init-{rep}.m4s"] = f"INIT-{rep}".encode()
            for n in range(1, 5):
                files[f"/dash/chunk-{rep}-{n:05d}.m4s"] = (f"{rep}-{n}-" * 100).encode()
        return files

    def test_dash_selects_only_needed_segments_for_video_and_audio(self) -> None:
        files = self._files()
        server = LocalMediaServer(files)
        calls = {}

        def fake_mux(track_paths, target, ffmpeg, timeout=1800):
            calls["mux"] = [(kind, Path(path).read_bytes()) for kind, path in track_paths]
            Path(target).write_bytes(b"aligned-mp4")
            return True, ""

        def fake_trim(source, target, *, seek, duration, ffmpeg, timeout=1800):
            calls["trim"] = (seek, duration)
            Path(target).write_bytes(b"exact-mp4")
            return True, ""

        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(partial, "_ffmpeg_mux_copy", side_effect=fake_mux), \
                    mock.patch.object(partial, "_ffmpeg_exact_trim", side_effect=fake_trim):
                result = partial.partial_dash(
                    server.base + "/dash/manifest.mpd", self.out, "6-8", filename_base="dash",
                    ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0, max_height=720,
                )
            self.assertEqual(result["method"], "partial-dash")
            self.assertTrue(result["section_exact"])
            self.assertAlmostEqual(calls["trim"][0], 2.0, places=3)
            self.assertAlmostEqual(calls["trim"][1], 2.0, places=3)
            reps = {item["kind"]: item for item in result["dash_representations"]}
            self.assertEqual(reps["video"]["id"], "v720")
            self.assertEqual(result["dash_segments_selected"], 2)
            fetched = [item[0] for item in server.requests]
            self.assertIn("/dash/manifest.mpd", fetched)
            self.assertIn("/dash/init-v720.m4s", fetched)
            self.assertIn("/dash/init-a1.m4s", fetched)
            self.assertIn("/dash/chunk-v720-00002.m4s", fetched)
            self.assertIn("/dash/chunk-a1-00002.m4s", fetched)
            self.assertNotIn("/dash/chunk-v720-00001.m4s", fetched)
            self.assertNotIn("/dash/chunk-v720-00003.m4s", fetched)
            self.assertEqual(Path(result["path"]).resolve(), (self.out / "dash.mp4").resolve())
        finally:
            server.close()

    def test_dash_360_cap_selects_lower_representation(self) -> None:
        files = self._files()
        server = LocalMediaServer(files)
        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"), \
                    mock.patch.object(partial, "_ffmpeg_mux_copy", side_effect=lambda tracks, target, ffmpeg, timeout=1800: (Path(target).write_bytes(b"x") or True, "")), \
                    mock.patch.object(partial, "_ffmpeg_exact_trim", side_effect=lambda source, target, **kw: (Path(target).write_bytes(b"x") or True, "")):
                result = partial.partial_dash(
                    server.base + "/dash/manifest.mpd", self.out, "4-8", filename_base="dash360",
                    ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0, max_height=360,
                )
            reps = {item["kind"]: item for item in result["dash_representations"]}
            self.assertEqual(reps["video"]["id"], "v360")
            self.assertEqual(result["dash_segments_selected"], 2)
            self.assertIn("/dash/chunk-v360-00002.m4s", [item[0] for item in server.requests])
            self.assertNotIn("/dash/chunk-v720-00002.m4s", [item[0] for item in server.requests])
        finally:
            server.close()

    def test_dash_content_protection_raises_drm_error(self) -> None:
        server = LocalMediaServer({"/dash/manifest.mpd": self._mpd(content_protection=True)})
        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"):
                with self.assertRaises(partial.PartialDRMError):
                    partial.partial_dash(
                        server.base + "/dash/manifest.mpd", self.out, "0-4", filename_base="drm",
                        ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0,
                    )
            self.assertEqual([item[0] for item in server.requests], ["/dash/manifest.mpd"])
        finally:
            server.close()

    def test_dash_dynamic_mpd_falls_back(self) -> None:
        dynamic = self._mpd().replace('type="static"', 'type="dynamic"')
        server = LocalMediaServer({"/dash/manifest.mpd": dynamic})
        try:
            with mock.patch.object(partial, "_ffmpeg_ok", return_value="/usr/bin/ffmpeg"):
                with self.assertRaises(partial.PartialFallback):
                    partial.partial_dash(
                        server.base + "/dash/manifest.mpd", self.out, "0-4", filename_base="dynamic",
                        ffmpeg="/usr/bin/ffmpeg", user_agent="test-agent", retries=0,
                    )
        finally:
            server.close()

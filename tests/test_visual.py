#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Offline tests for real-frame visual evidence, pixel checks and review records."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sa  # noqa: E402
import visual  # noqa: E402

W, H = visual.ANALYSIS_WIDTH, visual.ANALYSIS_HEIGHT


def _frame(*, value: int = 128, gradient: bool = False, top_black: int = 0, bottom_black: int = 0) -> bytes:
    pixels = bytearray(W * H)
    for y in range(H):
        for x in range(W):
            if y < top_black or y >= H - bottom_black:
                pixels[y * W + x] = 0
            elif gradient:
                pixels[y * W + x] = (x * 3 + y * 2 + value) % 256
            else:
                pixels[y * W + x] = value
    return bytes(pixels)


def _write_sheet(path: Path, content: bytes = b"fake-jpeg-contact-sheet") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


class HelperTests(unittest.TestCase):
    def test_timecode_slug_and_image_sniffing(self) -> None:
        self.assertEqual(visual.timecode(0.25), "00:00:00.25")
        self.assertEqual(visual.timecode(75.5), "00:01:15.50")
        self.assertIsNone(visual.timecode(None))
        self.assertEqual(visual.slugify("Rain & Neon — 4K/B-roll"), "rain-neon-4k-b-roll")
        self.assertRegex(visual.visual_slug("clip.mp4"), r"^clip-mp4-[0-9a-f]{6}$")
        self.assertEqual(visual.sniff_image_extension(b"\xff\xd8\xff\xe0" + b"0" * 20), ".jpg")
        self.assertEqual(visual.sniff_image_extension(b"\x89PNG\r\n\x1a\n" + b"0" * 20), ".png")
        self.assertEqual(visual.sniff_image_extension(b"RIFF0000WEBPVP8 "), ".webp")
        self.assertIsNone(visual.sniff_image_extension(b"<html>error</html>", "text/html", "https://x/a.jpg"))
        self.assertIsNone(visual.sniff_image_extension(b"not an image", "application/octet-stream", "https://x/a.bin"))


class ProbeAndPixelTests(unittest.TestCase):
    def test_probe_media_parses_streams_and_skips_attached_pic(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "video", "codec_name": "mjpeg", "width": 640, "height": 480, "disposition": {"attached_pic": 1}},
                {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "r_frame_rate": "30/1", "disposition": {"attached_pic": 0}},
                {"codec_type": "audio", "codec_name": "aac", "disposition": {"attached_pic": 0}},
            ],
            "format": {"format_name": "mov,mp4", "duration": "12.5", "size": "1000"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"fake")
            with mock.patch.object(visual, "_run", return_value=(0, json.dumps(payload), "")) as run:
                probe = visual.probe_media(clip, ffprobe="ffprobe")
        self.assertEqual(probe["width"], 1920)
        self.assertEqual(probe["height"], 1080)
        self.assertEqual(probe["duration"], 12.5)
        self.assertEqual(probe["video_codec"], "h264")
        self.assertEqual(probe["audio_codec"], "aac")
        self.assertIn("ffprobe", run.call_args.args[0][0])

    def test_probe_media_errors_without_video_or_on_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"fake")
            with mock.patch.object(visual, "_run", return_value=(0, json.dumps({"streams": [{"codec_type": "audio"}]}), "")):
                with self.assertRaises(visual.VisualError):
                    visual.probe_media(clip, ffprobe="ffprobe")
            with mock.patch.object(visual, "_run", return_value=(0, "not json", "")):
                with self.assertRaises(visual.VisualError):
                    visual.probe_media(clip, ffprobe="ffprobe")
            with mock.patch.object(visual, "_run", return_value=(1, "", "boom")):
                with self.assertRaises(visual.VisualError):
                    visual.probe_media(clip, ffprobe="ffprobe")
            with mock.patch.object(visual, "find_ffprobe", return_value=None):
                with self.assertRaises(visual.VisualError):
                    visual.probe_media(clip)

    def test_analyze_pixels_normal_gradient(self) -> None:
        raw = _frame(value=20, gradient=True) + _frame(value=40, gradient=True) + _frame(value=60, gradient=True)
        with mock.patch.object(visual, "_run", return_value=(0, raw, "")):
            result = visual.analyze_pixels("clip.mp4", duration=3.0, ffmpeg="ffmpeg")
        self.assertTrue(result["available"])
        self.assertEqual(result["frames_analyzed"], 3)
        self.assertGreater(result["mean_detail"], visual.ANALYSIS_DETAIL_THRESHOLD)
        self.assertGreater(result["mean_motion"], 0.0)
        self.assertEqual(result["dark_frame_ratio"], 0.0)
        self.assertEqual(result["letterbox_pct"], 0.0)
        self.assertNotIn("near-static frame sequence (possible freeze/static image)", result["warnings"])

    def test_analyze_pixels_black_static_and_letterbox_warnings(self) -> None:
        black = _frame(value=0)
        with mock.patch.object(visual, "_run", return_value=(0, black * 4, "")):
            dark = visual.analyze_pixels("black.mp4", duration=3.0, max_frames=4, ffmpeg="ffmpeg")
        self.assertEqual(dark["dark_frame_ratio"], 1.0)
        self.assertEqual(dark["letterbox_pct"], 0.0)
        self.assertEqual(dark["pillarbox_pct"], 0.0)
        self.assertTrue(any("dark/black" in item for item in dark["warnings"]))
        self.assertTrue(any("low pixel detail" in item for item in dark["warnings"]))
        self.assertTrue(any("near-static" in item for item in dark["warnings"]))

        identical = _frame(value=100, gradient=True)
        with mock.patch.object(visual, "_run", return_value=(0, identical * 4, "")):
            static = visual.analyze_pixels("static.mp4", duration=3.0, max_frames=4, ffmpeg="ffmpeg")
        self.assertEqual(static["mean_motion"], 0.0)
        self.assertEqual(static["static_frame_ratio"], 1.0)
        self.assertTrue(any("near-static" in item for item in static["warnings"]))

        letterboxed = b"".join(
            _frame(value=10 + index * 10, gradient=True, top_black=5, bottom_black=5)
            for index in range(4)
        )
        with mock.patch.object(visual, "_run", return_value=(0, letterboxed, "")):
            bars = visual.analyze_pixels("bars.mp4", duration=3.0, max_frames=4, ffmpeg="ffmpeg")
        self.assertGreaterEqual(bars["letterbox_pct"], 15.0)
        self.assertTrue(any("letterbox" in item for item in bars["warnings"]))

    def test_analyze_pixels_unavailable_conditions(self) -> None:
        with mock.patch.object(visual, "_run", return_value=(0, b"", "")):
            empty = visual.analyze_pixels("x.mp4", duration=1.0, ffmpeg="ffmpeg")
        self.assertFalse(empty["available"])
        with mock.patch.object(visual, "_run", return_value=(1, b"", "decode broke")):
            failed = visual.analyze_pixels("x.mp4", duration=1.0, ffmpeg="ffmpeg")
        self.assertFalse(failed["available"])
        self.assertIn("decode broke", failed["reason"])
        with mock.patch.object(visual, "find_ffmpeg", return_value=None):
            missing = visual.analyze_pixels("x.mp4", duration=1.0)
        self.assertFalse(missing["available"])


    def test_analyze_frame_image_metrics_signature_and_blank_flags(self) -> None:
        W, H = visual.ANALYSIS_WIDTH, visual.ANALYSIS_HEIGHT

        def gradient_gray():
            return bytes((x * 3 + y * 2) % 256 for y in range(H) for x in range(W))

        with mock.patch.object(visual, "find_ffmpeg", return_value="/fake/ffmpeg"):
            with mock.patch.object(visual, "_run", return_value=(0, gradient_gray(), "")):
                gradient = visual.analyze_frame_image("frame.jpg", ffmpeg="/fake/ffmpeg")
            with mock.patch.object(visual, "_run", return_value=(0, bytes(W * H), "")):
                blank = visual.analyze_frame_image("blank.jpg", ffmpeg="/fake/ffmpeg")
            with mock.patch.object(visual, "_run", return_value=(0, b"short", "")):
                broken = visual.analyze_frame_image("bad.jpg", ffmpeg="/fake/ffmpeg")
        self.assertTrue(gradient["available"])
        for key in ("mean_brightness", "brightness_std", "entropy", "detail", "laplacian_variance", "signature", "low_detail", "severe_blank"):
            self.assertIn(key, gradient)
        self.assertEqual(len(gradient["signature"]), visual.FRAME_SIGNATURE_GRID ** 2)
        self.assertGreater(gradient["entropy"], 1.0)
        self.assertGreater(gradient["laplacian_variance"], 0.0)
        self.assertFalse(gradient["severe_blank"])
        self.assertTrue(blank["severe_blank"])
        self.assertTrue(blank["low_detail"])
        self.assertEqual(blank["entropy"], 0.0)
        self.assertEqual(blank["detail"], 0.0)
        self.assertFalse(broken["available"])
        self.assertIn("too few bytes", broken["reason"])


class BuildEvidenceTests(unittest.TestCase):
    def _patch_build(self, *, frames_fail_on=None, fail_all=False, fail_timestamps=None, warnings=None, mechanical_warnings=None, probe_durations=None):
        probes = {}
        durations = list(probe_durations or [3.0])
        call_index = {"probe": 0}

        def fake_probe(source, **kwargs):
            idx = call_index["probe"]
            call_index["probe"] += 1
            duration = durations[min(idx, len(durations) - 1)]
            probe = {
                "width": 640,
                "height": 360,
                "duration": duration,
                "video_codec": "h264",
                "audio_codec": "aac",
                "r_frame_rate": "25/1",
                "format": "mov,mp4",
                "size_bytes": 1234,
            }
            probes[source] = probe
            return probe

        extract_calls = []

        def fake_extract(source, dest, timestamp, **kwargs):
            extract_calls.append((source, timestamp))
            near_failed = bool(
                fail_timestamps
                and timestamp is not None
                and any(abs(float(timestamp) - float(target)) <= 0.26 for target in fail_timestamps)
            )
            if fail_all or near_failed or (frames_fail_on is not None and len(extract_calls) == frames_fail_on):
                raise visual.VisualError("boom frame")
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"frame:" + str(timestamp).encode("ascii"))

        def fake_tile(frame_dir, count, sheet_path, **kwargs):
            Path(sheet_path).write_bytes(b"sheet:" + str(count).encode("ascii"))
            return int((count + kwargs.get("columns", 3) - 1) // kwargs.get("columns", 3))

        def fake_analyze(*args, **kwargs):
            return {
                "available": True,
                "method": "mock pixels",
                "frames_analyzed": 5,
                "mean_brightness": 120.0,
                "brightness_std": 40.0,
                "dark_frame_ratio": 0.0,
                "mean_detail": 9.0,
                "mean_motion": 2.0,
                "static_frame_ratio": 0.0,
                "letterbox_pct": 0.0,
                "pillarbox_pct": 0.0,
                "warnings": list(mechanical_warnings or []),
            }

        patches = [
            mock.patch.object(visual, "probe_media", side_effect=fake_probe),
            mock.patch.object(visual, "extract_frame", side_effect=fake_extract),
            mock.patch.object(visual, "tile_frames", side_effect=fake_tile),
            mock.patch.object(visual, "analyze_pixels", side_effect=fake_analyze),
            mock.patch.object(visual, "find_ffmpeg", return_value="/fake/ffmpeg"),
            mock.patch.object(visual, "find_ffprobe", return_value="/fake/ffprobe"),
        ]
        return patches, extract_calls

    def test_build_local_video_evidence_and_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "previews" / "clip"
            patches, calls = self._patch_build(probe_durations=[3.0], mechanical_warnings=["frame warning"])
            for patcher in patches:
                patcher.start()
            try:
                result = visual.build_visual_evidence(
                    ["clip.mp4"], out, base_dir=base, samples=6, columns=3, frame_width=320
                )
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(result["evidence_type"], "video_frames")
            self.assertEqual(result["frame_count"], 6)
            self.assertEqual(result["columns"], 3)
            self.assertEqual(result["rows"], 2)
            self.assertEqual(result["contact_sheet"], "previews/clip/contact-sheet.jpg")
            self.assertEqual(result["frames"][0]["path"], "previews/clip/frame-01.jpg")
            self.assertEqual([frame["timestamp"] for frame in result["frames"]], [0.25, 0.75, 1.25, 1.75, 2.25, 2.75])
            self.assertEqual([frame["timecode"] for frame in result["frames"]][0], "00:00:00.25")
            self.assertIn("frame warning", result["warnings"])
            self.assertEqual(result["mechanical"]["frames_analyzed"], 5)
            self.assertTrue(result["needs_visual_review"])
            self.assertIsNone(result["review"])
            self.assertEqual(len(calls), 6)

    def test_build_sampling_range_multi_source_offsets_and_thinning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Two preview segments, each 2s, offsets 10s and 30s; 6 samples split 3/3.
            patches, calls = self._patch_build(probe_durations=[2.0, 2.0])
            for patcher in patches:
                patcher.start()
            try:
                result = visual.build_visual_evidence(
                    [
                        {"path": "segment-a.mp4", "start": 0.0, "end": 2.0, "offset": 10.0, "label": "preview 10-12s"},
                        {"path": "segment-b.mp4", "start": 0.0, "end": 2.0, "offset": 30.0, "label": "preview 30-32s"},
                    ],
                    base / "out",
                    base_dir=base,
                    samples=6,
                )
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(result["frame_count"], 6)
            self.assertEqual(len(calls), 6)
            self.assertEqual([frame["timestamp"] for frame in result["frames"]], [10.333, 11.0, 11.667, 30.333, 31.0, 31.667])
            self.assertEqual(result["frames"][0]["source_label"], "preview 10-12s")
            self.assertEqual(result["mechanical"]["sources_analyzed"], 2)
            self.assertEqual(result["mechanical"]["frames_analyzed"], 10)

    def test_build_partial_extraction_failure_warns_and_keeps_contiguous_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            patches, _calls = self._patch_build(fail_timestamps=[1.125], probe_durations=[3.0])
            for patcher in patches:
                patcher.start()
            try:
                result = visual.build_visual_evidence(["clip.mp4"], base / "out", base_dir=base, samples=4)
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(result["frame_count"], 3)
            self.assertEqual([frame["index"] for frame in result["frames"]], [1, 2, 3])
            self.assertEqual([Path(frame["path"]).name for frame in result["frames"]], ["frame-01.jpg", "frame-02.jpg", "frame-03.jpg"])
            self.assertTrue(any("skipped during extraction" in item for item in result["warnings"]))

    def test_build_all_frames_failed_or_missing_ffmpeg_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            patches, _ = self._patch_build(fail_all=True, probe_durations=[3.0])
            for patcher in patches:
                patcher.start()
            try:
                with self.assertRaises(visual.VisualError):
                    visual.build_visual_evidence(["clip.mp4"], Path(tmp) / "out", samples=1)
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
        with mock.patch.object(visual, "find_ffmpeg", return_value=None):
            with self.assertRaises(visual.VisualError):
                visual.build_visual_evidence(["clip.mp4"], "/tmp/never", samples=1)

    def test_build_drops_near_duplicate_and_blank_frames_and_warns_low_detail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "out"
            patches, _calls = self._patch_build(probe_durations=[3.0])
            for patcher in patches:
                patcher.start()

            def signature(value):
                return [float(value)] * (visual.FRAME_SIGNATURE_GRID ** 2)

            def metrics_for(dest, **kwargs):
                raw = Path(dest).read_bytes().decode("ascii", errors="replace")
                timestamp = float(raw.split("frame:", 1)[1]) if "frame:" in raw else 0.0
                if abs(timestamp - 0.75) < 0.01:
                    # Near-duplicate of the 0.25s frame (signature distance ~2).
                    return {"available": True, "mean_brightness": 100.0, "brightness_std": 30.0, "entropy": 3.5, "detail": 8.0, "laplacian_variance": 900.0, "signature": signature(12), "low_detail": False, "severe_blank": False}
                if abs(timestamp - 1.75) < 0.01:
                    return {"available": True, "mean_brightness": 2.0, "brightness_std": 1.0, "entropy": 0.1, "detail": 0.1, "laplacian_variance": 2.0, "signature": signature(0), "low_detail": True, "severe_blank": True}
                if abs(timestamp - 2.75) < 0.01:
                    return {"available": True, "mean_brightness": 16.0, "brightness_std": 20.0, "entropy": 1.9, "detail": 2.2, "laplacian_variance": 240.0, "signature": signature(250), "low_detail": True, "severe_blank": False}
                value = {0.25: 10.0, 1.25: 100.0, 2.25: 200.0}.get(round(timestamp, 2), 50.0)
                return {"available": True, "mean_brightness": 110.0, "brightness_std": 40.0, "entropy": 4.0, "detail": 7.0, "laplacian_variance": 1200.0, "signature": signature(value), "low_detail": False, "severe_blank": False}

            try:
                with mock.patch.object(visual, "analyze_frame_image", side_effect=metrics_for) as analyzer:
                    result = visual.build_visual_evidence(["clip.mp4"], out, base_dir=base, samples=6)
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(analyzer.call_count, 6)
            self.assertEqual(result["frame_count"], 4)
            self.assertEqual([frame["timestamp"] for frame in result["frames"]], [0.25, 1.25, 2.25, 2.75])
            self.assertEqual([Path(frame["path"]).name for frame in result["frames"]], ["frame-01.jpg", "frame-02.jpg", "frame-03.jpg", "frame-04.jpg"])
            self.assertEqual(sorted(path.name for path in out.glob("frame-*.jpg")), ["frame-01.jpg", "frame-02.jpg", "frame-03.jpg", "frame-04.jpg"])
            reasons = [item["reason"] for item in result["dropped_frames"]]
            self.assertCountEqual(reasons, ["near_duplicate", "severe_blank"])
            dup = next(item for item in result["dropped_frames"] if item["reason"] == "near_duplicate")
            self.assertLessEqual(dup["signature_distance"], visual.FRAME_NEAR_DUPLICATE_DIFF)
            self.assertEqual(dup["duplicate_of_frame"], 1)
            warnings = " ".join(result["warnings"])
            self.assertIn("near-duplicate", warnings)
            self.assertIn("severe blank/dark", warnings)
            self.assertIn("low-information", warnings)
            self.assertIn("frame-04.jpg", warnings)
            for frame in result["frames"]:
                self.assertIn("metrics", frame)
                self.assertIn("laplacian_variance", frame["metrics"])
                self.assertIn("signature", frame["metrics"])
                self.assertEqual(len(frame["metrics"]["signature"]), 64)

    def test_build_near_duplicate_threshold_and_same_shot_warning(self) -> None:
        def signature(value):
            return [float(value)] * (visual.FRAME_SIGNATURE_GRID ** 2)

        def run_build(samples, value_by_timestamp):
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                patches, calls = self._patch_build(probe_durations=[3.0])
                for patcher in patches:
                    patcher.start()

                def metrics_for(dest, **kwargs):
                    raw = Path(dest).read_bytes().decode("ascii", errors="replace")
                    timestamp = round(float(raw.split("frame:", 1)[1]), 2) if "frame:" in raw else 0.0
                    value = value_by_timestamp.get(timestamp, 50.0)
                    return {
                        "available": True, "mean_brightness": 110.0, "brightness_std": 40.0,
                        "entropy": 4.0, "detail": 7.0, "laplacian_variance": 1200.0,
                        "signature": signature(value), "low_detail": False, "severe_blank": False,
                    }

                try:
                    with mock.patch.object(visual, "analyze_frame_image", side_effect=metrics_for):
                        result = visual.build_visual_evidence(["clip.mp4"], base / "out", base_dir=base, samples=samples)
                finally:
                    for patcher in reversed(patches):
                        patcher.stop()
                return result, calls

        # A distance of 9 is above the old 7.5 threshold but is now dropped as near-duplicate.
        dropped, calls = run_build(3, {0.5: 0, 1.5: 9, 2.5: 100})
        self.assertEqual(len(calls), 3)
        self.assertEqual(dropped["frame_count"], 2)
        self.assertEqual([item["reason"] for item in dropped["dropped_frames"]], ["near_duplicate"])
        self.assertEqual(dropped["dropped_frames"][0]["signature_distance"], 9.0)
        self.assertIn("near-duplicate", " ".join(dropped["warnings"]))

        # Frames at distance 14 are kept, but explicitly warned as same-shot/similar.
        kept, _calls = run_build(2, {0.75: 0, 2.25: 14})
        self.assertEqual(kept["frame_count"], 2)
        self.assertEqual(kept["dropped_frames"], [])
        self.assertEqual(len(kept["same_shot_pairs"]), 1)
        self.assertEqual(kept["same_shot_pairs"][0]["signature_distance"], 14.0)
        self.assertIn("same-shot/similar frames kept", " ".join(kept["warnings"]))

    def test_build_selects_best_frame_per_segment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            patches, calls = self._patch_build(probe_durations=[3.0])
            for patcher in patches:
                patcher.start()
            metrics_sequence = [
                {"mean_brightness": 14.0, "entropy": 2.0, "detail": 1.2, "laplacian_variance": 80.0},
                {"mean_brightness": 110.0, "entropy": 4.2, "detail": 8.8, "laplacian_variance": 1200.0},
                {"mean_brightness": 80.0, "entropy": 3.1, "detail": 4.4, "laplacian_variance": 600.0},
            ]
            idx = {"n": 0}

            def metrics_for(dest, **kwargs):
                data = metrics_sequence[idx["n"] % len(metrics_sequence)]
                idx["n"] += 1
                return {
                    "available": True,
                    "signature": [float(idx["n"])] * (visual.FRAME_SIGNATURE_GRID ** 2),
                    "low_detail": bool(data["detail"] < 3.0),
                    "severe_blank": False,
                    **data,
                }

            try:
                with mock.patch.object(visual, "analyze_frame_image", side_effect=metrics_for) as analyzer:
                    result = visual.build_visual_evidence(
                        [{
                            "path": "seg-a.mp4", "start": 0.0, "end": 3.0, "offset": 10.0,
                            "label": "preview 10-13s", "sample_count": 3, "best_per_source": True,
                        }],
                        base / "out",
                        base_dir=base,
                        samples=3,
                    )
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(analyzer.call_count, 3)
            self.assertEqual(result["frame_count"], 1)
            frame = result["frames"][0]
            self.assertEqual(frame["timestamp"], 11.5)
            self.assertEqual(frame["metrics"]["detail"], 8.8)
            self.assertEqual(Path(frame["path"]).name, "frame-01.jpg")
            self.assertEqual(sorted(p.name for p in (base / "out").glob("frame-*.jpg")), ["frame-01.jpg"])
            self.assertEqual(len(result["segment_frame_selection"]), 1)
            selection = result["segment_frame_selection"][0]
            self.assertEqual(selection["candidate_frames"], 3)
            self.assertEqual(selection["selected_detail"], 8.8)
            self.assertEqual(len(calls), 3)

    def test_build_suppresses_same_shot_warning_only_for_distant_low_info_frames(self) -> None:
        def run_offsets(offsets):
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                patches, _calls = self._patch_build(probe_durations=[3.0, 3.0])
                for patcher in patches:
                    patcher.start()
                idx = {"n": 0}

                def metrics_for(dest, **kwargs):
                    value = 0.0 if idx["n"] == 0 else 14.0
                    idx["n"] += 1
                    return {
                        "available": True, "mean_brightness": 15.0, "brightness_std": 12.0,
                        "entropy": 2.2, "detail": 2.0, "laplacian_variance": 100.0,
                        "signature": [value] * (visual.FRAME_SIGNATURE_GRID ** 2),
                        "low_detail": True, "severe_blank": False,
                    }

                try:
                    with mock.patch.object(visual, "analyze_frame_image", side_effect=metrics_for):
                        result = visual.build_visual_evidence(
                            [
                                {"path": "seg-a.mp4", "start": 0.0, "end": 3.0, "offset": offsets[0], "label": "seg-a", "sample_count": 1, "best_per_source": True},
                                {"path": "seg-b.mp4", "start": 0.0, "end": 3.0, "offset": offsets[1], "label": "seg-b", "sample_count": 1, "best_per_source": True},
                            ],
                            base / "out",
                            base_dir=base,
                            samples=2,
                        )
                finally:
                    for patcher in reversed(patches):
                        patcher.stop()
                return result

        distant = run_offsets([0.0, 31.0])
        self.assertEqual(distant["frame_count"], 2)
        self.assertEqual(distant["same_shot_pairs"], [])
        self.assertNotIn("same-shot", " ".join(distant["warnings"]))
        close = run_offsets([0.0, 2.0])
        self.assertEqual(close["frame_count"], 2)
        self.assertEqual(len(close["same_shot_pairs"]), 1)
        self.assertIn("same-shot", " ".join(close["warnings"]))

    def test_build_thumbnail_only_warns_and_uses_single_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            patches, calls = self._patch_build(probe_durations=[0.04])
            for patcher in patches:
                patcher.start()
            try:
                result = visual.build_visual_evidence(
                    [{"path": "thumb.jpg", "is_image": True}],
                    base / "thumb-out",
                    base_dir=base,
                    evidence_type="thumbnail_only",
                    samples=6,
                )
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            self.assertEqual(result["evidence_type"], "thumbnail_only")
            self.assertEqual(result["frame_count"], 1)
            self.assertIsNone(result["frames"][0]["timestamp"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(any("thumbnail/poster only" in item for item in result["warnings"]))

    def test_build_rejects_empty_or_bad_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(visual, "find_ffmpeg", return_value="/fake/ffmpeg"), mock.patch.object(
                visual, "find_ffprobe", return_value="/fake/ffprobe"
            ), mock.patch.object(
                visual,
                "probe_media",
                return_value={"duration": 3.0, "width": 640, "height": 360, "video_codec": "h264", "audio_codec": "aac", "r_frame_rate": "25/1", "format": "mp4"},
            ):
                with self.assertRaises(visual.VisualError):
                    visual.build_visual_evidence(["clip.mp4"], Path(tmp) / "out", start=2.0, end=1.0)
                with self.assertRaises(visual.VisualError):
                    visual.build_visual_evidence([], Path(tmp) / "out")


class ReviewAndThumbnailTests(unittest.TestCase):
    def _visual(self, base: Path) -> dict:
        sheet = base / "contact.jpg"
        _write_sheet(sheet)
        return {
            "evidence_type": "video_frames",
            "contact_sheet": "contact.jpg",
            "sheet_sha256": visual.sha256_file(sheet),
            "frames": [{"index": 1}, {"index": 2}],
            "warnings": ["letterbox"],
            "needs_visual_review": True,
            "review": None,
        }

    def test_record_review_pass_reject_uncertain_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            info = self._visual(base)
            passed = visual.record_review(info, base_dir=base, verdict="pass", matches="raw moonwalk", notes="checked", reviewer="reviewer-a")
            self.assertEqual(passed["review"]["verdict"], "pass")
            self.assertFalse(passed["needs_visual_review"])
            self.assertEqual(passed["review"]["matches"], "raw moonwalk")
            self.assertEqual(passed["review"]["frames_reviewed"], 2)
            self.assertEqual(info["review"], None)  # input dict not mutated
            rejected = visual.record_review(info, base_dir=base, verdict="reject", issues="wrong year")
            self.assertTrue(rejected["needs_visual_review"])
            self.assertEqual(rejected["review"]["issues"], "wrong year")
            with self.assertRaises(visual.VisualError):
                visual.record_review(info, base_dir=base, verdict="reject")
            with self.assertRaises(visual.VisualError):
                visual.record_review(info, base_dir=base, verdict="maybe")
            with self.assertRaises(visual.VisualError):
                visual.record_review(info, base_dir=base, verdict="pass")  # pass needs matches
            with self.assertRaises(visual.VisualError):
                visual.record_review(dict(info, evidence_type="thumbnail_only"), base_dir=base, verdict="pass", matches="x")
            changed = dict(info, sheet_sha256="0" * 64)
            with self.assertRaises(visual.VisualError):
                visual.record_review(changed, base_dir=base, verdict="pass", matches="x")
            missing = dict(info, contact_sheet="missing.jpg")
            with self.assertRaises(visual.VisualError):
                visual.record_review(missing, base_dir=base, verdict="pass", matches="x")
            with self.assertRaises(visual.VisualError):
                visual.record_review({}, base_dir=base, verdict="pass", matches="x")

    def test_fetch_thumbnail_local_server_magic_size_and_errors(self) -> None:
        jpeg = b"\xff\xd8\xff\xe0" + b"0" * 60
        png = b"\x89PNG\r\n\x1a\n" + b"1" * 30
        routes = {
            "/ok.jpg": (200, "image/jpeg", jpeg),
            "/ok.png": (200, "application/octet-stream", png),
            "/html": (200, "text/html", b"<html>blocked</html>"),
            "/big.jpg": (200, "image/jpeg", b"\xff\xd8\xff" + b"x" * 200),
            "/missing.jpg": (404, "text/plain", b"no"),
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                status, ctype, body = routes.get(self.path, (404, "text/plain", b"no"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                info = visual.fetch_thumbnail(base + "/ok.jpg", Path(tmp) / "thumbs")
                self.assertEqual(info["extension"], ".jpg")
                self.assertEqual(info["bytes"], len(jpeg))
                self.assertEqual(Path(info["path"]).name, "thumbnail.jpg")
                self.assertEqual(visual.sha256_file(info["path"]), hashlib.sha256(jpeg).hexdigest())
                png_info = visual.fetch_thumbnail(base + "/ok.png", Path(tmp) / "thumbs-png")
                self.assertEqual(png_info["extension"], ".png")
                with self.assertRaises(visual.VisualError):
                    visual.fetch_thumbnail(base + "/html", Path(tmp) / "thumbs")
                with self.assertRaises(visual.VisualError):
                    visual.fetch_thumbnail(base + "/big.jpg", Path(tmp) / "thumbs", max_bytes=50)
                with self.assertRaises(visual.VisualError):
                    visual.fetch_thumbnail(base + "/missing.jpg", Path(tmp) / "thumbs")
                with self.assertRaises(visual.VisualError):
                    visual.fetch_thumbnail("file:///etc/passwd", Path(tmp) / "thumbs")
        finally:
            server.shutdown()
            server.server_close()


class CertificateAndCliIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        # Offline tests must not depend on ffmpeg/ffprobe being installed on the runner.
        self._ffmpeg_patch = mock.patch.object(sa, "find_ffmpeg", return_value="/fake/ffmpeg")
        self._ffprobe_patch = mock.patch.object(sa, "find_ffprobe", return_value="/fake/ffprobe")
        self._ffmpeg_patch.start()
        self._ffprobe_patch.start()

    def tearDown(self) -> None:
        self._ffprobe_patch.stop()
        self._ffmpeg_patch.stop()

    def _run_main(self, argv: list) -> tuple:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = sa.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def _fake_visual(self, out_dir: Path, file_name: str = "clip.mp4") -> dict:
        sheet_rel = f"previews/{Path(file_name).stem}/contact-sheet.jpg"
        sheet = out_dir / sheet_rel
        _write_sheet(sheet)
        return {
            "version": 1,
            "evidence_type": "video_frames",
            "frame_origin": "local_download",
            "generated_at": "2026-12-22T00:00:00Z",
            "contact_sheet": sheet_rel,
            "frame_dir": f"previews/{Path(file_name).stem}",
            "sheet_sha256": visual.sha256_file(sheet),
            "sheet_bytes": sheet.stat().st_size,
            "frame_count": 6,
            "columns": 3,
            "rows": 2,
            "frames": [
                {"index": i, "path": f"previews/{Path(file_name).stem}/frame-{i:02d}.jpg", "timestamp": i * 0.5, "timecode": f"00:00:0{i}.50", "source_label": file_name}
                for i in range(1, 7)
            ],
            "media": {"width": 640, "height": 360, "duration": 3.0, "video_codec": "h264", "audio_codec": "aac", "r_frame_rate": "25/1", "format": "mp4"},
            "mechanical": {
                "available": True,
                "method": "mock pixels",
                "frames_analyzed": 6,
                "mean_brightness": 100.0,
                "brightness_std": 20.0,
                "dark_frame_ratio": 0.0,
                "mean_detail": 9.0,
                "mean_motion": 2.0,
                "static_frame_ratio": 0.0,
                "letterbox_pct": 0.0,
                "pillarbox_pct": 0.0,
                "warnings": [],
            },
            "warnings": ["mock warning"],
            "needs_visual_review": True,
            "review": None,
        }

    def test_build_evidence_uses_relative_paths_and_review_roundtrip_in_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "footage"
            out.mkdir()
            clip = out / "clip.mp4"
            clip.write_bytes(b"fake video")
            sheet_rel = "previews/clip/contact-sheet.jpg"
            sheet = out / sheet_rel
            _write_sheet(sheet)
            evidence = {
                "version": 1,
                "evidence_type": "video_frames",
                "frame_origin": "local_download",
                "generated_at": "2026-12-22T00:00:00Z",
                "contact_sheet": sheet_rel,
                "frame_dir": "previews/clip",
                "sheet_sha256": visual.sha256_file(sheet),
                "sheet_bytes": sheet.stat().st_size,
                "frame_count": 2,
                "columns": 2,
                "rows": 1,
                "frames": [
                    {"index": 1, "path": "previews/clip/frame-01.jpg", "timestamp": 0.0, "timecode": "00:00:00.00", "source_label": "clip.mp4"},
                    {"index": 2, "path": "previews/clip/frame-02.jpg", "timestamp": 1.0, "timecode": "00:00:01.00", "source_label": "clip.mp4"},
                ],
                "media": {"width": 640, "height": 360, "duration": 2.0, "video_codec": "h264", "audio_codec": "aac", "r_frame_rate": "25/1", "format": "mp4"},
                "mechanical": {"available": True, "frames_analyzed": 2, "mean_brightness": 100.0, "brightness_std": 20.0, "dark_frame_ratio": 0.0, "mean_detail": 8.0, "mean_motion": 1.0, "static_frame_ratio": 0.0, "letterbox_pct": 0.0, "pillarbox_pct": 0.0, "warnings": []},
                "warnings": [],
                "needs_visual_review": True,
                "review": None,
            }
            entry = {
                "file": "clip.mp4",
                "title": "Clip",
                "source_url": "https://example.test/clip.mp4",
                "license": sa.NO_LICENSE,
                "downloaded_at": sa.utc_now(),
                "method": "direct",
                "bytes": 10,
            }
            sa.write_manifest(out, [entry])
            record = {"entry": dict(entry), "path": str(clip)}
            with mock.patch.object(sa.visual, "build_visual_evidence", return_value=evidence) as build:
                attached = sa._attach_visual_evidence(record, out)
            self.assertIsNotNone(attached)
            self.assertEqual(record["entry"]["visual"]["contact_sheet"], sheet_rel)
            self.assertEqual(record["entry"]["contact_sheet"], sheet_rel)
            self.assertTrue(record["entry"]["needs_visual_review"])
            self.assertEqual(build.call_args.kwargs["base_dir"], out)

            # preview of the same local file attaches to its manifest entry
            with mock.patch.object(sa.visual, "build_visual_evidence", return_value=evidence):
                code, stdout, stderr = self._run_main(["preview", str(clip), "--out", str(out), "--json", "--no-install"])
            self.assertEqual(code, 0, stderr)
            payload = json.loads(stdout)
            self.assertEqual(payload["out_dir"], str(out.resolve()))
            self.assertEqual(payload["targets"][0]["visual"]["evidence_type"], "video_frames")
            self.assertEqual(payload["targets"][0]["attached_to_manifest"], "clip.mp4")
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["assets"][0]["visual"]["contact_sheet"], sheet_rel)

            # review pass updates manifest/CREDITS and marks needs_visual_review false
            code, stdout, stderr = self._run_main([
                "review", str(out), "--file", "clip.mp4", "--verdict", "pass",
                "--matches", "raw test pattern", "--notes", "checked sheet", "--json",
            ])
            self.assertEqual(code, 0, stderr)
            reviewed = json.loads(stdout)
            self.assertEqual(reviewed["visual"]["review"]["verdict"], "pass")
            self.assertFalse(reviewed["needs_visual_review"])
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            asset = manifest["assets"][0]
            self.assertEqual(asset["visual"]["review"]["verdict"], "pass")
            self.assertEqual(asset["visual"]["review"]["matches"], "raw test pattern")
            self.assertFalse(asset["needs_visual_review"])
            credits = (out / "CREDITS.md").read_text(encoding="utf-8")
            self.assertIn("**Contact sheet:**", credits)
            self.assertIn("**Visual review:** pass", credits)
            self.assertIn("raw test pattern", credits)

            # reject/uncertain need issues or notes; file path shorthand works
            code, _stdout, stderr = self._run_main(["review", str(clip), "--verdict", "reject"])
            self.assertEqual(code, 2)
            self.assertIn("needs --issues or --notes", stderr)
            code, stdout, _stderr = self._run_main([
                "review", str(clip), "--verdict", "reject", "--issues", "wrong team", "--json",
            ])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout)["visual"]["review"]["verdict"], "reject")
            self.assertTrue(json.loads(stdout)["needs_visual_review"])

    def test_review_errors_missing_manifest_evidence_multiple_assets_and_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "empty"
            out.mkdir()
            code, _stdout, stderr = self._run_main(["review", str(out), "--verdict", "pass"])
            self.assertEqual(code, 2)
            self.assertIn("no sources.json", stderr)

            out2 = Path(tmp) / "multi"
            out2.mkdir()
            entry = {
                "file": "a.mp4", "title": "A", "license": sa.NO_LICENSE, "downloaded_at": "now", "method": "direct", "bytes": 1,
            }
            sa.write_manifest(out2, [entry, dict(entry, file="b.mp4")])
            code, _stdout, stderr = self._run_main(["review", str(out2), "--verdict", "pass"])
            self.assertEqual(code, 2)
            self.assertIn("multiple assets", stderr)
            code, _stdout, stderr = self._run_main(["review", str(out2), "--file", "a.mp4", "--verdict", "pass"])
            self.assertEqual(code, 2)
            self.assertIn("no visual evidence", stderr)

            out3 = Path(tmp) / "hash"
            out3.mkdir()
            sheet = out3 / "previews" / "x" / "contact-sheet.jpg"
            _write_sheet(sheet)
            bad = {
                "file": "a.mp4", "title": "A", "license": sa.NO_LICENSE, "downloaded_at": "now", "method": "direct", "bytes": 1,
                "visual": {"contact_sheet": "previews/x/contact-sheet.jpg", "sheet_sha256": "0" * 64, "evidence_type": "video_frames"},
            }
            sa.write_manifest(out3, [bad])
            code, _stdout, stderr = self._run_main(["review", str(out3), "--verdict", "pass", "--matches", "seen"])
            self.assertEqual(code, 2)
            self.assertIn("changed since", stderr)

    def test_cmd_download_auto_attaches_visual_and_no_contact_sheet_skips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "downloads"
            out.mkdir()
            clip = out / "clip.mp4"
            clip.write_bytes(b"fake video")
            entry = {
                "file": "clip.mp4", "title": "Clip", "source_url": "https://example.test/x", "license": sa.NO_LICENSE,
                "downloaded_at": sa.utc_now(), "method": "direct", "bytes": 10,
            }
            evidence = self._fake_visual(out)
            with mock.patch.object(sa, "download_any", return_value=[{"entry": dict(entry), "path": str(clip)}]), mock.patch.object(
                sa.visual, "build_visual_evidence", return_value=evidence
            ) as build:
                code, stdout, stderr = self._run_main(["download", "https://example.test/x", "--out", str(out), "--json"])
            self.assertEqual(code, 0, stderr)
            self.assertEqual(build.call_count, 1)
            result = json.loads(stdout)
            self.assertEqual(result["downloads"][0]["entry"]["visual"]["contact_sheet"], "previews/clip/contact-sheet.jpg")
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["assets"][0]["visual"]["evidence_type"], "video_frames")
            self.assertIn("Visual review:** pending", (out / "CREDITS.md").read_text(encoding="utf-8"))

            out2 = Path(tmp) / "downloads2"
            out2.mkdir()
            clip2 = out2 / "clip2.mp4"
            clip2.write_bytes(b"fake video")
            entry2 = dict(entry, file="clip2.mp4")
            with mock.patch.object(sa, "download_any", return_value=[{"entry": dict(entry2), "path": str(clip2)}]), mock.patch.object(
                sa.visual, "build_visual_evidence", return_value=evidence
            ) as build2:
                code, stdout, stderr = self._run_main(["download", "https://example.test/x", "--out", str(out2), "--json", "--no-contact-sheet"])
            self.assertEqual(code, 0, stderr)
            self.assertEqual(build2.call_count, 0)
            self.assertNotIn("visual", json.loads(stdout)["downloads"][0]["entry"])

    def test_attach_visual_evidence_unavailable_failure_and_enabled_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            clip = out / "clip.mp4"
            clip.write_bytes(b"not real video")
            entry = {"file": "clip.mp4", "title": "Clip"}
            record = {"entry": entry, "path": str(clip)}
            with mock.patch.object(sa.visual, "build_visual_evidence", side_effect=RuntimeError("ffmpeg broken")):
                evidence = sa._attach_visual_evidence(record, out)
            self.assertEqual(evidence["evidence_type"], "unavailable")
            self.assertIn("ffmpeg broken", evidence["error"])
            self.assertTrue(entry["needs_visual_review"])
            self.assertIsNone(sa._attach_visual_evidence(record, out, enabled=False))
            self.assertIsNone(sa._attach_visual_evidence({"entry": entry, "path": str(out / "missing.mp4")}, out))
            with mock.patch.object(sa, "find_ffmpeg", return_value=None):
                missing_entry = {"file": "clip.mp4", "title": "Clip"}
                missing_record = {"entry": missing_entry, "path": str(clip)}
                unavailable = sa._attach_visual_evidence(missing_record, out)
                self.assertIn("ffmpeg", unavailable["error"])
                self.assertEqual(unavailable["evidence_type"], "unavailable")

    def test_parser_defaults_and_no_contact_sheet_flags(self) -> None:
        parser = sa.build_parser()
        find_args = parser.parse_args(["find", "Apollo 11"])
        self.assertTrue(find_args.contact_sheet)
        find_no = parser.parse_args(["find", "Apollo 11", "--no-contact-sheet"])
        self.assertFalse(find_no.contact_sheet)
        download_args = parser.parse_args(["download", "https://example.test/x"])
        self.assertTrue(download_args.contact_sheet)
        download_no = parser.parse_args(["download", "https://example.test/x", "--no-contact-sheet"])
        self.assertFalse(download_no.contact_sheet)
        preview_args = parser.parse_args(["preview", "clip.mp4"])
        self.assertEqual(preview_args.samples, visual.DEFAULT_SAMPLES)
        self.assertEqual(preview_args.columns, visual.DEFAULT_COLUMNS)
        self.assertEqual(preview_args.frame_width, visual.DEFAULT_FRAME_WIDTH)
        self.assertEqual(preview_args.out, "previews")
        self.assertEqual(preview_args.func, sa.cmd_preview)
        review_args = parser.parse_args(["review", "footage/out", "--verdict", "pass"])
        self.assertEqual(review_args.func, sa.cmd_review)
        self.assertEqual(review_args.verdict, "pass")


class RemotePreviewHelperTests(unittest.TestCase):
    def test_download_preview_segments_builds_offsets_and_format_selector(self) -> None:
        commands: list[list] = []

        def fake_run(command, **kwargs):
            commands.append(list(command))
            output = command[command.index("-o") + 1]
            prefix = output.split("%(ext)s")[0]
            Path(prefix + "mp4").write_bytes(b"clip-bytes")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.subprocess, "run", side_effect=fake_run
        ), mock.patch.object(
            visual, "probe_media", return_value={"duration": 2.5, "width": 854, "height": 480, "video_codec": "h264"}
        ):
            specs, errors = sa._download_preview_clip_segments(
                "yt-dlp",
                "https://www.youtube.com/watch?v=test",
                100.0,
                Path(tmp),
                range_start=None,
                range_end=None,
                samples=6,
                ffmpeg=sys.executable,
            )
        self.assertEqual(errors, [])
        self.assertEqual(len(specs), 6)
        offsets = [item["offset"] for item in specs]
        self.assertEqual(offsets, sorted(offsets))
        self.assertLess(offsets[0], 20.0)
        self.assertGreater(offsets[-1], 80.0)
        self.assertTrue(all(item["end"] == 2.5 and item["start"] == 0.0 for item in specs))
        self.assertTrue(all(item.get("sample_count") == 3 for item in specs))
        self.assertTrue(all(item.get("best_per_source") for item in specs))
        self.assertFalse(any(item.get("retry_shifted") for item in specs))
        self.assertEqual(len(commands), 6)
        command = commands[0]
        self.assertIn("bestvideo[height<=480][ext=mp4]/bestvideo[height<=480]/best[height<=480][ext=mp4]/best[height<=480]/worstvideo[height<=480]/worst", command)
        self.assertIn("--download-sections", command)
        self.assertIn("--force-keyframes-at-cuts", command)
        self.assertIn("--ffmpeg-location", command)

    def test_download_preview_segments_retries_transient_failure_once(self) -> None:
        calls: list[list] = []
        failed_once = {"done": False}

        def fake_run(command, **kwargs):
            calls.append(list(command))
            output = command[command.index("-o") + 1]
            prefix = output.split("%(ext)s")[0]
            if "window-0." in output and not failed_once["done"]:
                failed_once["done"] = True
                return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: ffmpeg exited with code 8")
            Path(prefix + "mp4").write_bytes(b"clip-bytes")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.subprocess, "run", side_effect=fake_run
        ), mock.patch.object(
            visual, "probe_media", return_value={"duration": 1.6, "width": 854, "height": 358, "video_codec": "h264"}
        ), contextlib.redirect_stderr(io.StringIO()) as err:
            specs, errors = sa._download_preview_clip_segments(
                "yt-dlp", "https://www.youtube.com/watch?v=test", 100.0, Path(tmp),
                range_start=None, range_end=None, samples=6, ffmpeg=sys.executable,
            )
        self.assertEqual(errors, [])
        self.assertEqual(len(specs), 6)
        self.assertEqual(len(calls), 7)  # six windows plus one retry of the transient failure
        self.assertIn("retrying once", err.getvalue())
        self.assertTrue(specs[0].get("retry_shifted"))
        first_section = calls[0][calls[0].index("--download-sections") + 1]
        retry_section = calls[1][calls[1].index("--download-sections") + 1]
        self.assertNotEqual(first_section, retry_section)
        self.assertIn("shifted offset", err.getvalue())

    def test_download_preview_segments_reports_failure_and_rejects_bad_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="ERROR: segment boom"),
        ), contextlib.redirect_stderr(io.StringIO()):
            specs, errors = sa._download_preview_clip_segments(
                "yt-dlp", "https://example.test/v", 30.0, Path(tmp),
                range_start=None, range_end=None, samples=6, ffmpeg=sys.executable,
            )
        self.assertEqual(specs, [])
        self.assertTrue(any("segment boom" in item for item in errors))
        with tempfile.TemporaryDirectory() as tmp:
            specs, errors = sa._download_preview_clip_segments(
                "yt-dlp", "https://example.test/v", None, Path(tmp),
                range_start=None, range_end=None, samples=6, ffmpeg=None,
            )
        self.assertEqual(specs, [])
        self.assertTrue(errors)

    def test_preview_remote_falls_back_to_thumbnail_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            thumb = out / "previews" / "x" / "thumbnail.jpg"
            _write_sheet(thumb, b"\xff\xd8\xff\xe0thumb")
            evidence = {
                "version": 1,
                "evidence_type": "thumbnail_only",
                "contact_sheet": "previews/x/contact-sheet.jpg",
                "frame_count": 1,
                "frames": [{"index": 1, "timestamp": None, "timecode": None}],
                "warnings": ["preview segments failed", "thumbnail/poster only"],
                "mechanical": {"available": True},
                "needs_visual_review": True,
                "review": None,
            }
            with mock.patch.object(sa, "find_ytdlp", return_value="yt-dlp"), mock.patch.object(
                sa, "ytdlp_probe", return_value={"title": "Clip title", "duration": 31.0, "thumbnail": "https://img.example/t.jpg", "webpage_url": "https://example.test/v"}
            ), mock.patch.object(
                sa.visual, "fetch_thumbnail", return_value={"path": str(thumb)}
            ), mock.patch.object(
                sa, "_download_preview_clip_segments", return_value=([], ["segment 1 failed: boom"])
            ), mock.patch.object(
                sa.visual, "build_visual_evidence", return_value=evidence
            ) as build:
                result = sa._preview_remote_target(
                    "https://example.test/v",
                    out,
                    samples=6,
                    columns=3,
                    frame_width=320,
                    start=None,
                    end=None,
                    thumbnail_only=False,
                    allow_install=False,
                    ytdlp="yt-dlp",
                    ffmpeg="/usr/bin/ffmpeg",
                    ffprobe="/usr/bin/ffprobe",
                    timeout=60,
                )
            self.assertEqual(result["kind"], "yt_dlp_url")
            self.assertEqual(result["title"], "Clip title")
            self.assertEqual(result["visual"]["evidence_type"], "thumbnail_only")
            self.assertEqual(result["preview_segment_errors"], ["segment 1 failed: boom"])
            self.assertEqual(result["segment_errors"], ["segment 1 failed: boom"])
            self.assertEqual(result["visual"]["segment_errors"], ["segment 1 failed: boom"])
            kwargs = build.call_args.kwargs
            self.assertEqual(kwargs["evidence_type"], "thumbnail_only")
            self.assertTrue(any("preview segments failed" in item for item in kwargs["warnings"]))

    def test_thumbnail_only_preview_uses_separate_directory_and_keeps_frame_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            probe = {
                "title": "Clip title", "duration": 31.0,
                "thumbnail": "https://img.example/t.jpg", "webpage_url": "https://example.test/v",
            }
            build_dirs: list[tuple[Path, str]] = []

            def fake_fetch(url, output_dir, **kwargs):
                output_dir = Path(output_dir)
                output_dir.mkdir(parents=True, exist_ok=True)
                thumb = output_dir / "thumbnail.jpg"
                thumb.write_bytes(b"\xff\xd8\xff\xe0thumb")
                return {"path": str(thumb)}

            def fake_build(sources, output_dir, **kwargs):
                output_dir = Path(output_dir)
                output_dir.mkdir(parents=True, exist_ok=True)
                sheet = output_dir / "contact-sheet.jpg"
                sheet.write_bytes(b"sheet:" + str(kwargs.get("evidence_type")).encode("ascii"))
                evidence_type = str(kwargs.get("evidence_type"))
                build_dirs.append((output_dir, evidence_type))
                frames = [
                    {"index": 1, "path": str(output_dir / "frame-01.jpg"), "timestamp": 0.5, "timecode": "00:00:00.50", "source_label": "x"}
                ]
                return {
                    "version": 1,
                    "evidence_type": evidence_type,
                    "contact_sheet": sheet.relative_to(out).as_posix(),
                    "frame_count": len(sources) if evidence_type == "video_frames" else 1,
                    "frames": frames,
                    "warnings": [],
                    "mechanical": {},
                    "needs_visual_review": True,
                    "review": None,
                }

            common = dict(
                samples=6, columns=3, frame_width=320, start=None, end=None,
                allow_install=False, ytdlp="yt-dlp", ffmpeg="/usr/bin/ffmpeg", ffprobe="/usr/bin/ffprobe", timeout=60,
            )
            with mock.patch.object(sa, "ytdlp_probe", return_value=dict(probe)), mock.patch.object(
                sa.visual, "fetch_thumbnail", side_effect=fake_fetch
            ), mock.patch.object(sa.visual, "build_visual_evidence", side_effect=fake_build), mock.patch.object(
                sa, "_download_preview_clip_segments", return_value=([{"path": "seg1.mp4"}], [])
            ):
                frames_result = sa._preview_remote_target(
                    "https://example.test/v", out, thumbnail_only=False, **common
                )
                self.assertEqual(frames_result["visual"]["evidence_type"], "video_frames")
                frames_sheet = Path(frames_result["contact_sheet"])
                self.assertTrue(frames_sheet.is_file())
                frames_bytes = frames_sheet.read_bytes()
                thumb_result = sa._preview_remote_target(
                    "https://example.test/v", out, thumbnail_only=True, **common
                )
            self.assertEqual(thumb_result["visual"]["evidence_type"], "thumbnail_only")
            self.assertEqual([item[1] for item in build_dirs], ["video_frames", "thumbnail_only"])
            frames_dir, _ = build_dirs[0]
            thumb_dir, _ = build_dirs[1]
            self.assertNotEqual(frames_dir, thumb_dir)
            self.assertIn("thumbnail", thumb_dir.name)
            self.assertEqual(frames_sheet.read_bytes(), frames_bytes)  # previous frame sheet not overwritten
            self.assertNotEqual(Path(thumb_result["contact_sheet"]), frames_sheet)
            self.assertTrue(Path(thumb_result["contact_sheet"]).is_file())

    def test_preview_remote_reports_unresolvable_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sa, "find_ytdlp", return_value=None):
            result = sa._preview_remote_target(
                "https://example.test/not-video",
                Path(tmp),
                samples=6, columns=3, frame_width=320, start=None, end=None,
                thumbnail_only=True, allow_install=False, ytdlp=None, ffmpeg=None, ffprobe=None, timeout=10,
            )
        self.assertIn("yt-dlp", result["error"])
        with tempfile.TemporaryDirectory() as tmp:
            result = sa._preview_target(
                "not-a-url-or-file", Path(tmp), samples=6, columns=3, frame_width=320,
                start=None, end=None, thumbnail_only=False, allow_install=False,
                ytdlp=None, ffmpeg=None, ffprobe=None,
            )
        self.assertIn("not an existing local file", result["error"])


if __name__ == "__main__":
    unittest.main()

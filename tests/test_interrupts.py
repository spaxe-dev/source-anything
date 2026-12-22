#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Offline tests for SIGINT/SIGTERM handling, partial cleanup and incremental state."""
from __future__ import annotations

import contextlib
import io
import json
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sa  # noqa: E402


def _entry(name: str, title: str) -> dict:
    return {
        "file": name,
        "source_url": "https://example.test/" + name,
        "direct_url": "https://example.test/" + name,
        "title": title,
        "publisher": "Example",
        "creator": "Example",
        "license": sa.NO_LICENSE,
        "license_url": None,
        "rights_note": sa.RIGHTS_NOTE,
        "section": None,
        "method": "yt-dlp",
        "downloaded_at": "2026-12-21T00:00:00Z",
        "bytes": 10,
    }


def _record(out_dir: Path, name: str, title: str, angle: str = "general") -> dict:
    path = out_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"media-bytes")
    entry = _entry(name, title)
    entry["angle"] = angle
    return {"entry": entry, "path": str(path)}


def _yt_candidate(video_id: str, title: str) -> dict:
    return {
        "id": video_id,
        "title": title,
        "channel": "NASA",
        "verified": True,
        "duration": 60,
        "views": 100,
        "width": 1920,
        "height": 1080,
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }


class SignalCleanupAndStateTests(unittest.TestCase):
    def test_signal_handlers_install_invoke_and_restore(self) -> None:
        previous = signal.getsignal(signal.SIGTERM)
        with sa._install_signal_handlers():
            self.assertIs(signal.getsignal(signal.SIGTERM), sa._interrupt_signal_handler)
            self.assertIs(signal.getsignal(signal.SIGINT), sa._interrupt_signal_handler)
            with self.assertRaises(sa.SourceAnythingInterrupted) as ctx:
                sa._interrupt_signal_handler(signal.SIGTERM, None)
            self.assertEqual(ctx.exception.signum, int(signal.SIGTERM))
            self.assertEqual(sa._interrupted_exit_code(ctx.exception), 128 + int(signal.SIGTERM))
            self.assertEqual(sa._signal_name(int(signal.SIGTERM)), "SIGTERM")
        self.assertIs(signal.getsignal(signal.SIGTERM), previous)

    def test_cleanup_stale_parts_removes_only_partial_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in ("clip.mp4.part", ".clip.mp4.abc123.part", "clip.mp4.part-Frag4", "clip.ytdl", "clip.mp4"):
                (out / name).write_bytes(b"x")
            (out / "frag" / "chunk.part").parent.mkdir()
            (out / "frag" / "chunk.part").write_bytes(b"nested")
            (out / "frag" / "keep.mp4").write_bytes(b"real")
            (out / "subdir.part").mkdir()
            cleaned = sa._cleanup_stale_parts(out)
            self.assertEqual(
                cleaned,
                [".clip.mp4.abc123.part", "clip.mp4.part", "clip.mp4.part-Frag4", "clip.ytdl", "frag/chunk.part"],
            )
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["clip.mp4", "frag", "subdir.part"])
            self.assertEqual(sorted(p.name for p in (out / "frag").iterdir()), ["keep.mp4"])

    def test_cmd_find_interrupt_cleans_active_partial_writes_state_and_prints_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            out.mkdir()
            (out / "old.mp4.part").write_bytes(b"stale")
            (out / "old.ytdl").write_text("stale", encoding="utf-8")
            (out / "frag").mkdir()
            (out / "frag" / "chunk.part").write_bytes(b"stale nested")
            candidates = [
                _yt_candidate("one00000001", "Apollo 11 first clip"),
                _yt_candidate("two00000002", "Apollo 11 second clip"),
            ]
            calls: list[str] = []
            seen: dict = {}
            state_before_second: dict = {}

            def fake_download(url, target_dir, **kwargs):
                target_dir = Path(target_dir)
                calls.append(url)
                if len(calls) == 1:
                    seen["stale_at_start"] = (out / "old.mp4.part").exists() or (out / "old.ytdl").exists()
                    seen["first_state"] = json.loads((out / "find-state.json").read_text(encoding="utf-8"))
                    return _record(target_dir, "first.mp4", "First clip", angle="general")
                state_before_second.update(json.loads((out / "find-state.json").read_text(encoding="utf-8")))
                (target_dir / "second.mp4.part").write_bytes(b"in-flight bytes")
                raise sa.SourceAnythingInterrupted(int(signal.SIGTERM))

            parser = sa.build_parser()
            args = parser.parse_args([
                "find", "Apollo 11", "--sources", "youtube", "--angles", "onboard",
                "--per-angle", "2", "--download", "2", "--min-confidence", "0",
                "--out", str(out), "--no-install", "--json", "--no-contact-sheet",
            ])
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in candidates]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download), contextlib.redirect_stdout(
                stdout
            ), contextlib.redirect_stderr(stderr):
                code = sa.cmd_find(args)
            self.assertEqual(code, 128 + int(signal.SIGTERM), stderr.getvalue())
            self.assertEqual(len(calls), 2)
            self.assertFalse(seen.get("stale_at_start"))  # stale parts cleaned at start
            self.assertTrue((out / "first.mp4").exists())
            self.assertFalse((out / "second.mp4.part").exists())
            self.assertFalse((out / "old.mp4.part").exists())
            self.assertFalse((out / "old.ytdl").exists())
            self.assertFalse((out / "frag" / "chunk.part").exists())
            self.assertEqual(seen["first_state"]["state"], "running")
            self.assertEqual(len(seen["first_state"]["downloads"]), 0)
            self.assertEqual(seen["first_state"]["active_download"]["url"], candidates[0]["url"])
            self.assertEqual(len(state_before_second["downloads"]), 1)
            self.assertEqual(state_before_second["active_download"]["url"], candidates[1]["url"])
            self.assertEqual(state_before_second["state"], "running")
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["interrupted"])
            self.assertEqual(payload["state"], "interrupted")
            self.assertEqual(payload["signal_name"], "SIGTERM")
            self.assertEqual(len(payload["downloads"]), 1)
            self.assertEqual(payload["interrupted_download"]["url"], candidates[1]["url"])
            self.assertIn("second.mp4.part", payload["partial_files_cleaned"])
            self.assertIn("old.mp4.part", payload["partial_files_cleaned"])
            self.assertIn("old.ytdl", payload["partial_files_cleaned"])
            self.assertIn("frag/chunk.part", payload["partial_files_cleaned"])
            self.assertEqual(Path(payload["manifest"]).resolve(), (out / "sources.json").resolve())
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])
            state = json.loads((out / "find-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["state"], "interrupted")
            self.assertTrue(state["interrupted"])
            self.assertEqual(state["signal_name"], "SIGTERM")
            self.assertEqual(len(state["downloads"]), 1)
            self.assertIn("interrupted by SIGTERM", stderr.getvalue())

    def test_run_find_dry_run_does_not_clean_stale_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            (out / "frag").mkdir(parents=True)
            stale = [out / "old.mp4.part", out / "old.ytdl", out / "frag" / "chunk.part"]
            for path in stale:
                path.write_bytes(b"stale")
            candidates = [_yt_candidate("one00000001", "Apollo 11 first clip")]
            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in candidates]
            ):
                payload = sa.run_find(
                    "Apollo 11", angles_arg="onboard", sources=["youtube"],
                    per_angle=1, download_n=1, min_confidence=0.0, min_height=0,
                    out_dir=str(out), allow_install=False, contact_sheet=False, dry_run=True,
                )
            self.assertTrue(payload.get("dry_run"))
            self.assertTrue(payload.get("plan"))
            for path in stale:
                self.assertTrue(path.exists(), path)
            self.assertFalse((out / "find-state.json").exists())

    def test_run_find_still_propagates_keyboard_interrupt_and_keeps_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            candidates = [
                _yt_candidate("one00000001", "Apollo 11 first clip"),
                _yt_candidate("two00000002", "Apollo 11 second clip"),
            ]
            calls = {"n": 0}

            def fake_download(url, target_dir, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return _record(Path(target_dir), "first.mp4", "First clip", angle="general")
                raise KeyboardInterrupt("killed")

            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in candidates]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
                with self.assertRaises(KeyboardInterrupt):
                    sa.run_find(
                        "Apollo 11", angles_arg="onboard", sources=["youtube"],
                        per_angle=2, download_n=2, min_confidence=0.0,
                        out_dir=str(out), allow_install=False, contact_sheet=False,
                    )
            state = json.loads((out / "find-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["state"], "running")
            self.assertEqual(len(state["downloads"]), 1)
            self.assertEqual(state["active_download"]["url"], candidates[1]["url"])
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])

    def test_download_direct_keyboard_interrupt_cleans_active_partial(self) -> None:
        sa._drain_cleaned_partials()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)

            def interrupted_fetch(media_url, target_dir, name_base, *args, **kwargs):
                part = Path(target_dir) / (name_base + "mp4.part")
                part.write_bytes(b"half")
                raise KeyboardInterrupt("killed mid-transfer")

            with mock.patch.object(sa, "_direct_fetch_once", side_effect=interrupted_fetch):
                with self.assertRaises(KeyboardInterrupt):
                    sa.download_direct("https://cdn.example.org/clip.mp4", out)
            self.assertEqual([p.name for p in out.iterdir()], [])
            expected_part = sa._direct_name_base("https://cdn.example.org/clip.mp4", None) + "mp4.part"
            self.assertIn(expected_part, sa._drain_cleaned_partials())

    def test_ytdlp_keyboard_interrupt_removes_new_partial_files(self) -> None:
        sa._drain_cleaned_partials()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)

            def interrupted_run(command, **kwargs):
                (out / "clip.mp4.part").write_bytes(b"partial")
                (out / "clip.mp4.ytdl").write_text("state", encoding="utf-8")
                raise KeyboardInterrupt("killed subprocess")

            with mock.patch.object(sa, "find_ffmpeg", return_value=None), mock.patch.object(
                sa.subprocess, "run", side_effect=interrupted_run
            ):
                with self.assertRaises(KeyboardInterrupt):
                    sa.download_via_ytdlp(
                        "https://example.test/watch?v=abc", out, ytdlp="/fake/yt-dlp", allow_install=False,
                    )
            self.assertEqual([p.name for p in out.iterdir()], [])
            drained = sa._drain_cleaned_partials()
            self.assertIn("clip.mp4.part", drained)
            self.assertIn("clip.mp4.ytdl", drained)

    def test_cmd_download_interrupt_cleans_partial_and_writes_state_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            calls: list[str] = []

            def fake_download_any(url, target_dir, **kwargs):
                target_dir = Path(target_dir)
                calls.append(url)
                if len(calls) == 1:
                    return [_record(target_dir, "first.mp4", "First clip")]
                (target_dir / "second.mp4.part").write_bytes(b"partial")
                raise sa.SourceAnythingInterrupted(int(signal.SIGINT))

            parser = sa.build_parser()
            args = parser.parse_args([
                "download", "https://example.test/first.mp4", "https://example.test/second.mp4",
                "--out", str(out), "--no-install", "--no-contact-sheet", "--json",
            ])
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(sa, "download_any", side_effect=fake_download_any), contextlib.redirect_stdout(
                stdout
            ), contextlib.redirect_stderr(stderr):
                code = sa.cmd_download(args)
            self.assertEqual(code, 128 + int(signal.SIGINT), stderr.getvalue())
            self.assertFalse((out / "second.mp4.part").exists())
            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["interrupted"])
            self.assertEqual(payload["signal_name"], "SIGINT")
            self.assertEqual(len(payload["downloads"]), 1)
            self.assertIn("second.mp4.part", payload["partial_files_cleaned"])
            state = json.loads((out / "download-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["state"], "interrupted")
            self.assertEqual([item["entry"]["file"] for item in state["downloads"]], ["first.mp4"])
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])
            self.assertIn("download interrupted by SIGINT", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

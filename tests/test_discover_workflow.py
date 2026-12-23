#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""End-to-end loopback fixture: discover -> preview -> partial download -> review."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SA = ROOT / "skills" / "source-anything" / "scripts" / "sa.py"
FIXTURE_MP4 = ROOT / "tests" / "fixtures" / "tiny.mp4"
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class DiscoverPreviewPartialReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.media = FIXTURE_MP4.read_bytes()
        cls.page_html = (
            "<!doctype html><html><head>"
            "<title>San Francisco Earthquake 1906 archive film</title>"
            "<meta name=\"description\" content=\"Restored San Francisco Earthquake 1906 archive footage\">"
            "</head><body>"
            "<p>Rare San Francisco Earthquake 1906 footage from the archive.</p>"
            "<video controls src=\"/downloads/earthquake-1906.mp4\"></video>"
            "<iframe src=\"/embed/player\"></iframe>"
            "</body></html>"
        ).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _serve(self, send_body: bool) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/robots.txt":
                    body = b"User-agent: *\nAllow: /\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if send_body:
                        self.wfile.write(body)
                    return
                if path in ("/archive/item", "/archive/item/"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(cls.page_html)))
                    self.end_headers()
                    if send_body:
                        self.wfile.write(cls.page_html)
                    return
                if path == "/embed/player":
                    body = b"<html><head><title>Archive player shell</title></head><body><p>Player shell</p></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if send_body:
                        self.wfile.write(body)
                    return
                if path == "/downloads/earthquake-1906.mp4":
                    data = cls.media
                    total = len(data)
                    start, end = 0, total - 1
                    status = 200
                    range_header = self.headers.get("Range")
                    if range_header and range_header.startswith("bytes="):
                        spec = range_header[len("bytes="):].split(",", 1)[0].strip()
                        first, _, last = spec.partition("-")
                        try:
                            if first:
                                start = int(first)
                                if last:
                                    end = min(int(last), total - 1)
                            else:
                                suffix = int(last)
                                start = max(0, total - suffix)
                        except ValueError:
                            start, end = 0, total - 1
                        start = max(0, min(start, total - 1))
                        end = max(start, min(end, total - 1))
                        status = 206
                    body = data[start : end + 1]
                    self.send_response(status)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(body)))
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.end_headers()
                    if send_body:
                        try:
                            self.wfile.write(body)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                    return
                self.send_response(404)
                self.send_header("Content-Type", "text/plain")
                body = b"not found"
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if send_body:
                    self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                self._serve(True)

            def do_HEAD(self):  # noqa: N802
                self._serve(False)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _run_sa(self, *args: str, cwd: Path) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["SOURCE_ANYTHING_NO_INSTALL"] = "1"
        env["SOURCE_ANYTHING_SEARCH_PROVIDER"] = "none"
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, str(SA), *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    def _discover_direct_candidate(self, cwd: Path) -> tuple[dict, str, str]:
        proc = self._run_sa(
            "discover", "san francisco earthquake 1906",
            "--url", self.base + "/archive/item",
            "--no-provider", "--depth", "0", "--timeout", "10", "--delay", "0",
            "--kind", "video", "--json",
            cwd=cwd,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        payload = json.loads(proc.stdout)
        urls = {item["url"]: item for item in payload["candidates"]}
        self.assertIn(self.base + "/downloads/earthquake-1906.mp4", urls)
        self.assertIn(self.base + "/embed/player", urls)
        self.assertEqual(urls[self.base + "/downloads/earthquake-1906.mp4"]["validation"]["status"], "valid")
        self.assertEqual(urls[self.base + "/embed/player"]["kind"], "iframe")
        self.assertEqual(urls[self.base + "/embed/player"]["availability"], "available")
        self.assertTrue(all(item.get("media_kind") == "video" for item in payload["candidates"]))
        return payload, self.base + "/downloads/earthquake-1906.mp4", self.base + "/embed/player"

    def test_discover_page_candidates_and_partial_download_ci_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            payload, media_url, vimeo_url = self._discover_direct_candidate(cwd)
            self.assertEqual(payload["limits"]["kind"], "video")
            out_dir = cwd / "out"
            proc = self._run_sa(
                "download", media_url,
                "--section", "00:00:00-00:00:01",
                "--out", str(out_dir), "--no-contact-sheet", "--no-install", "--json",
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            result = json.loads(proc.stdout)
            self.assertEqual(len(result["downloads"]), 1)
            item = result["downloads"][0]
            self.assertEqual(item["entry"]["method"], "partial-mp4")
            self.assertEqual(item["entry"]["section"], "00:00:00-00:00:01")
            self.assertTrue(Path(item["path"]).is_file())
            self.assertTrue((out_dir / "sources.json").is_file())
            self.assertEqual(vimeo_url, self.base + "/embed/player")

    def test_discover_handoff_downloads_direct_candidate_ci_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            out_root = cwd / "handoff"
            proc = self._run_sa(
                "discover", "san francisco earthquake 1906",
                "--url", self.base + "/archive/item",
                "--no-provider", "--depth", "0", "--timeout", "10", "--delay", "0",
                "--kind", "video", "--download", "1", "--out", str(out_root), "--json",
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            payload = json.loads(proc.stdout)
            handoff = payload["handoff"]
            self.assertEqual(handoff["errors"], [])
            self.assertEqual(
                [item["url"] for item in handoff["selected"]],
                [self.base + "/downloads/earthquake-1906.mp4"],
            )
            self.assertEqual(len(handoff["downloads"]), 1)
            downloaded = handoff["downloads"][0]
            self.assertEqual(downloaded["entry"]["angle"], "discover")
            self.assertTrue(Path(downloaded["path"]).is_file())
            self.assertTrue((out_root / "downloads" / "sources.json").is_file())
            self.assertTrue((out_root / "downloads" / "CREDITS.md").is_file())
            self.assertTrue(handoff["download_dir"].endswith("downloads"))

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe are required for real preview/review frames")
    def test_discover_preview_partial_download_and_review_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            payload, media_url, _vimeo_url = self._discover_direct_candidate(cwd)
            self.assertGreaterEqual(payload["stats"]["validated_direct_candidates"], 1)

            preview_dir = cwd / "previews"
            proc = self._run_sa(
                "preview", media_url, "--out", str(preview_dir),
                "--samples", "3", "--json", "--no-install",
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            preview = json.loads(proc.stdout)["targets"][0]
            self.assertIsNone(preview.get("error"), preview)
            visual = preview["visual"]
            self.assertEqual(visual["evidence_type"], "video_frames")
            self.assertGreaterEqual(visual["frame_count"], 1)
            self.assertTrue(visual.get("sheet_sha256"))
            sheet = Path(preview["contact_sheet"])
            self.assertTrue(sheet.is_file())
            self.assertTrue(sheet.is_relative_to(preview_dir))

            out_dir = cwd / "out"
            proc = self._run_sa(
                "download", media_url,
                "--section", "00:00:00-00:00:01",
                "--out", str(out_dir), "--no-install", "--json",
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            download = json.loads(proc.stdout)["downloads"][0]
            entry = download["entry"]
            self.assertEqual(entry["method"], "partial-mp4")
            self.assertEqual(entry["section"], "00:00:00-00:00:01")
            self.assertEqual(entry["visual"]["evidence_type"], "video_frames")
            self.assertTrue(entry["needs_visual_review"])
            sheet_path = out_dir / entry["visual"]["contact_sheet"]
            self.assertTrue(sheet_path.is_file())

            proc = self._run_sa(
                "review", str(out_dir), "--file", entry["file"],
                "--verdict", "pass",
                "--matches", "colour test-pattern frames from the fixture clip",
                "--notes", "end-to-end loopback fixture",
                "--json",
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            reviewed = json.loads(proc.stdout)
            self.assertEqual(reviewed["visual"]["review"]["verdict"], "pass")
            self.assertFalse(reviewed["needs_visual_review"])
            manifest = json.loads((out_dir / "sources.json").read_text(encoding="utf-8"))
            asset = manifest["assets"][0]
            self.assertEqual(asset["visual"]["review"]["verdict"], "pass")
            self.assertFalse(asset["needs_visual_review"])
            self.assertIn("**Visual review:** pass", (out_dir / "CREDITS.md").read_text(encoding="utf-8"))


def _available_ytdlp() -> bool:
    env_bin = os.environ.get("YT_DLP")
    if env_bin and Path(env_bin).is_file():
        binary = str(Path(env_bin))
    elif shutil.which("yt-dlp"):
        binary = shutil.which("yt-dlp") or ""
    else:
        cache = Path.home() / ".cache" / "source-anything" / "bin" / "yt-dlp"
        binary = str(cache) if cache.is_file() else ""
    if not binary:
        return False
    try:
        probe = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


class DiscoverHlsDashHandoffTests(unittest.TestCase):
    """Live-tool HLS/DASH discover -> preview/download handoff (skips without ffmpeg/yt-dlp)."""

    @classmethod
    def setUpClass(cls) -> None:
        if not (HAS_FFMPEG and _available_ytdlp()):
            raise unittest.SkipTest("ffmpeg/ffprobe and yt-dlp are required for HLS/DASH preview/download")
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        hls_dir = root / "hls"
        dash_dir = root / "dash"
        hls_dir.mkdir()
        dash_dir.mkdir()
        tiny = FIXTURE_MP4
        commands = [
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(tiny),
                "-c:v", "libx264", "-preset", "veryfast", "-g", "24", "-keyint_min", "24",
                "-sc_threshold", "0", "-f", "hls", "-hls_time", "1", "-hls_list_size", "0",
                "-hls_playlist_type", "vod", "-hls_segment_filename", str(hls_dir / "seg%03d.ts"),
                str(hls_dir / "index.m3u8"),
            ],
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(tiny),
                "-c:v", "libx264", "-preset", "veryfast", "-g", "24", "-keyint_min", "24",
                "-sc_threshold", "0", "-f", "dash", "-seg_duration", "1", "-use_template", "1",
                "-use_timeline", "0", str(dash_dir / "manifest.mpd"),
            ],
        ]
        for command in commands:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0:
                cls.tmp.cleanup()
                raise unittest.SkipTest(f"ffmpeg could not generate HLS/DASH fixtures: {proc.stderr[:200]}")
        cls.root = root
        page = (
            "<!doctype html><html><head><title>Rare rocket launch 1968 footage</title>"
            "<meta name=\"description\" content=\"Rare rocket launch 1968 restored HLS DASH footage\">"
            "</head><body><p>Rare rocket launch 1968 restored film.</p>"
            "<video controls><source src=\"/hls/index.m3u8\" type=\"application/vnd.apple.mpegurl\">"
            "<source src=\"/dash/manifest.mpd\" type=\"application/dash+xml\"></video>"
            "</body></html>"
        ).encode("utf-8")
        types = {
            ".m3u8": "application/vnd.apple.mpegurl",
            ".mpd": "application/dash+xml",
            ".ts": "video/mp2t",
            ".m4s": "video/iso.segment",
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _serve(self, send_body: bool) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/robots.txt":
                    data, ctype = b"User-agent: *\nAllow: /\n", "text/plain"
                elif path == "/page":
                    data, ctype = page, "text/html; charset=utf-8"
                else:
                    file_path = cls.root / path.lstrip("/")
                    try:
                        file_path.resolve().relative_to(cls.root.resolve())
                    except ValueError:
                        self.send_response(403)
                        self.end_headers()
                        return
                    if not file_path.is_file():
                        self.send_response(404)
                        self.end_headers()
                        return
                    data = file_path.read_bytes()
                    ctype = types.get(file_path.suffix, "application/octet-stream")
                start, end = 0, len(data) - 1
                status = 200
                range_header = self.headers.get("Range")
                if range_header and range_header.startswith("bytes="):
                    spec = range_header[len("bytes="):].split(",", 1)[0].strip()
                    first, _, last = spec.partition("-")
                    try:
                        if first:
                            start = int(first)
                            if last:
                                end = min(int(last), len(data) - 1)
                        else:
                            start = max(0, len(data) - int(last))
                    except ValueError:
                        start, end = 0, len(data) - 1
                    start = max(0, min(start, len(data) - 1))
                    end = max(start, min(end, len(data) - 1))
                    status = 206
                body = data[start : end + 1]
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(body)))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.end_headers()
                if send_body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def do_GET(self):  # noqa: N802
                self._serve(True)

            def do_HEAD(self):  # noqa: N802
                self._serve(False)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            cls.tmp.cleanup()

    def test_discover_handoff_previews_and_downloads_hls_and_dash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            out_root = cwd / "handoff"
            env = os.environ.copy()
            env["SOURCE_ANYTHING_SEARCH_PROVIDER"] = "none"
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [
                    sys.executable, str(SA), "discover", "rare rocket launch 1968",
                    "--url", self.base + "/page", "--no-provider", "--depth", "0",
                    "--timeout", "10", "--delay", "0",
                    "--preview", "2", "--download", "2", "--out", str(out_root), "--json",
                ],
                cwd=str(cwd), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=180,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-1000:] + proc.stdout[:1000])
            payload = json.loads(proc.stdout)
            by_url = {item["url"]: item for item in payload["candidates"]}
            hls_url = self.base + "/hls/index.m3u8"
            dash_url = self.base + "/dash/manifest.mpd"
            self.assertIn(hls_url, by_url)
            self.assertIn(dash_url, by_url)
            self.assertEqual(by_url[hls_url]["kind"], "stream")
            self.assertEqual(by_url[dash_url]["kind"], "stream")
            self.assertTrue(by_url[hls_url]["validation"]["ok"])
            self.assertTrue(by_url[dash_url]["validation"]["ok"])
            handoff = payload["handoff"]
            self.assertEqual(handoff["errors"], [])
            self.assertEqual(sorted(item["url"] for item in handoff["selected"]), sorted([hls_url, dash_url]))
            self.assertEqual(len(handoff["previews"]), 2)
            for preview in handoff["previews"]:
                self.assertIsNone(preview.get("error"), preview)
                visual = preview.get("visual") or {}
                self.assertEqual(visual.get("evidence_type"), "video_frames")
                self.assertGreaterEqual(visual.get("frame_count", 0), 1)
                self.assertTrue(Path(preview["contact_sheet"]).is_file())
            self.assertEqual(len(handoff["downloads"]), 2)
            for download in handoff["downloads"]:
                self.assertEqual(download["entry"]["angle"], "discover")
                self.assertTrue(Path(download["path"]).is_file())
            self.assertTrue((out_root / "downloads" / "sources.json").is_file())
            self.assertTrue((out_root / "downloads" / "CREDITS.md").is_file())


if __name__ == "__main__":
    unittest.main()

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
            "<iframe src=\"https://player.vimeo.com/video/1076737285\"></iframe>"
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
        self.assertIn("https://player.vimeo.com/video/1076737285", urls)
        self.assertEqual(urls[self.base + "/downloads/earthquake-1906.mp4"]["validation"]["status"], "valid")
        self.assertTrue(all(item.get("media_kind") == "video" for item in payload["candidates"]))
        return payload, self.base + "/downloads/earthquake-1906.mp4", "https://player.vimeo.com/video/1076737285"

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
            self.assertEqual(vimeo_url, "https://player.vimeo.com/video/1076737285")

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


if __name__ == "__main__":
    unittest.main()

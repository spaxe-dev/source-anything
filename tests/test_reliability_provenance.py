#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Regression tests for download reliability, provenance, error UX, filenames and defaults.

Offline and deterministic: local loopback HTTP servers, mocked search/research and
fake yt-dlp scripts only. No network access and no real media.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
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

import sa  # noqa: E402

MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 400


class LocalServer:
    """Threaded loopback HTTP server serving fixed media bytes."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append(self.path)
                path = self.path.split("?", 1)[0]
                status, ctype, body = outer.routes.get(path, (404, "text/plain", b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def yt_entry(cid: str, title: str, *, duration: float = 60, verified: bool = True, channel: str = "NASA") -> dict:
    return {
        "id": cid,
        "title": title,
        "channel": channel,
        "verified": verified,
        "duration": duration,
        "views": 100_000,
        "width": 1920,
        "height": 1080,
        "url": f"https://www.youtube.com/watch?v={cid}",
    }


def fake_record(out_dir: Path, name: str = "clip.mp4", **entry_overrides) -> dict:
    entry = {
        "file": name,
        "source_url": f"https://example.test/{name}",
        "direct_url": None,
        "title": "Example clip",
        "publisher": "Example publisher",
        "creator": "Example publisher",
        "license": sa.NO_LICENSE,
        "license_url": None,
        "rights_note": sa.RIGHTS_NOTE,
        "section": None,
        "method": "yt-dlp",
        "downloaded_at": "2026-12-21T00:00:00Z",
        "bytes": 100,
        "angle": None,
        "shot": None,
    }
    entry.update(entry_overrides)
    return {"entry": entry, "path": str(out_dir / name)}


def fake_research_payload(candidates, *, sites=None, subject="Apollo 11"):
    return {
        "subject": subject,
        "generated_at": "2026-12-21T00:00:00Z",
        "entity": {"subject": subject, "name": subject, "resolved": True},
        "sources": [],
        "sites": sites or [],
        "candidates": candidates,
        "provider": {"name": None, "enabled": False, "error": None, "note": "none"},
        "errors": [],
        "limits": {"candidates": 12},
        "stats": {},
    }


def research_candidate(url: str, *, title="", found_on="https://official.example/", kind="media", **extra):
    candidate = {
        "kind": kind,
        "category": "video",
        "title": title,
        "url": url,
        "confidence": 0.9,
        "score": 4.2,
        "reason": "embedded on inspected page",
        "found_on": found_on,
        "source_type": "inspect",
        "official": True,
        "downloadable": True,
        "download_mode": "auto",
        "media_kind": "video",
        "license_url": None,
        "note": None,
    }
    candidate.update(extra)
    return candidate


FAKE_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if "--version" in sys.argv:
    print("fake-yt-dlp 1.0")
    sys.exit(0)
mode = os.environ.get("FAKE_YTDLP_MODE", "success")
counter_path = os.environ.get("FAKE_YTDLP_COUNTER")
count = 0
if counter_path:
    counter = Path(counter_path)
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(count + 1), encoding="utf-8")
if mode == "traceback":
    print("Traceback (most recent call last):", file=sys.stderr)
    print('  File "yt_dlp/YoutubeDL.py", line 12, in <module>', file=sys.stderr)
    print("    raise DownloadError()", file=sys.stderr)
    print("OSError: [Errno 122] Disk quota exceeded", file=sys.stderr)
    print("ERROR: unable to download video data: HTTP Error 403: Forbidden", file=sys.stderr)
    sys.exit(1)
if mode == "unsupported":
    print("ERROR: Unsupported URL: https://example.test/x", file=sys.stderr)
    sys.exit(1)
if mode == "fail-once":
    if count == 0:
        print("ERROR: unable to download video data: HTTP Error 403: Forbidden", file=sys.stderr)
        sys.exit(1)
elif mode == "always-403":
    print("ERROR: unable to download video data: HTTP Error 403: Forbidden", file=sys.stderr)
    sys.exit(1)
if mode == "duration-filter":
    limit = "?"
    if "--match-filter" in sys.argv:
        limit = sys.argv[sys.argv.index("--match-filter") + 1]
    if "--no-quiet" in sys.argv:
        print(f"[download] Fake Clip does not pass filter ({limit}), skipping ..")
    sys.exit(0)
if mode == "max-filesize-error":
    print("ERROR: File is larger than max-filesize (1M). Aborting.", file=sys.stderr)
    sys.exit(1)
if mode == "filter-error":
    print("[download] Fake Clip does not pass filter (duration <=? 5), skipping ..", file=sys.stderr)
    sys.exit(1)
if mode == "big":
    tmpl = sys.argv[sys.argv.index("-o") + 1]
    out = Path(tmpl.split("%(title", 1)[0])
    out.mkdir(parents=True, exist_ok=True)
    info = {"title": "Fake Clip", "id": "abc123", "duration": 12.5, "uploader": "Tester",
            "extractor_key": "Youtube", "webpage_url": "https://example.test/watch?v=abc123"}
    final = out / "Fake Clip [abc123].mp4"
    final.write_bytes(b"\x00" * 1_500_000)
    final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
    print(str(final))
    sys.exit(0)
tmpl = sys.argv[sys.argv.index("-o") + 1]
out = Path(tmpl.split("%(title", 1)[0])
out.mkdir(parents=True, exist_ok=True)
title = os.environ.get("FAKE_YTDLP_TITLE", "Fake Clip")
info = {"title": title, "id": "abc123", "duration": 12.5, "uploader": "Tester", "channel": "Tester Channel",
        "extractor_key": "Youtube", "webpage_url": "https://example.test/watch?v=abc123"}
final = out / f"{title} [abc123].mp4"
final.write_bytes(b"\x00" * 100)
final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
print(str(final))
'''


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class IncrementalManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_youtube_find(self, downloads, raw, **kwargs):
        def fake_search(ytdlp, query, fetch_n, timeout=90):
            return [dict(item) for item in raw.get(query, [])]

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", side_effect=fake_search
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=downloads) as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["youtube"], out_dir=str(self.out), allow_install=False, **kwargs
            )
        return payload, downloader

    def test_find_persists_manifest_and_credits_after_each_download(self) -> None:
        raw = {
            "Apollo 11": [
                yt_entry("one00000001", "Apollo 11 landing footage"),
                yt_entry("two00000002", "Apollo 11 second clip"),
            ]
        }
        first = fake_record(self.out, "first.mp4", title="First clip", angle="general")
        writes = []
        real_write_manifest = sa.write_manifest

        def spy_write_manifest(out_dir, entries, **kwargs):
            writes.append([entry["file"] for entry in entries])
            return real_write_manifest(out_dir, entries, **kwargs)

        with mock.patch.object(sa, "write_manifest", side_effect=spy_write_manifest), mock.patch.object(
            sa, "download_via_ytdlp", side_effect=[first, RuntimeError("later failure")]
        ), mock.patch.object(sa, "yt_search", side_effect=lambda *a, **k: [dict(item) for item in raw["Apollo 11"]]), \
                mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"):
            payload = sa.run_find(
                "Apollo 11", sources=["youtube"], download_n=2, per_angle=2,
                out_dir=str(self.out), allow_install=False,
            )
        # One incremental write for the successful download; the failed second URL did not erase it.
        self.assertEqual(writes, [["first.mp4"]])
        manifest = json.loads((self.out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])
        self.assertEqual(manifest["assets"][0]["title"], "First clip")
        self.assertEqual(manifest["project"], "Apollo 11")
        credits = (self.out / "CREDITS.md").read_text(encoding="utf-8")
        self.assertIn("First clip", credits)
        self.assertEqual(len(payload["downloads"]), 1)
        self.assertTrue(any("later failure" in err["message"] for err in payload["download_errors"]))

    def test_find_interruption_keeps_completed_download_provenance(self) -> None:
        raw = {
            "Apollo 11": [
                yt_entry("one00000001", "Apollo 11 first clip"),
                yt_entry("two00000002", "Apollo 11 second clip"),
            ]
        }
        first = fake_record(self.out, "first.mp4", title="First clip")
        with self.assertRaises(KeyboardInterrupt):
            self._run_youtube_find([first, KeyboardInterrupt("killed")], raw, download_n=2, per_angle=2)
        manifest = json.loads((self.out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])
        self.assertIn("First clip", (self.out / "CREDITS.md").read_text(encoding="utf-8"))
        # Atomic writes leave no temp files or broken JSON behind.
        self.assertEqual(
            [path.name for path in self.out.iterdir() if path.name.startswith(".sources.json.")],
            [],
        )

    def test_write_manifest_updates_existing_file_entry_without_duplicating(self) -> None:
        first = fake_record(self.out, "clip.mp4", title="First title", shot="hand added")
        sa.write_manifest(self.out, [first["entry"]])
        updated = fake_record(self.out, "clip.mp4", title="Updated title", angle="research")
        sa.write_manifest(self.out, [updated["entry"]])
        manifest = json.loads((self.out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["assets"]), 1)
        asset = manifest["assets"][0]
        self.assertEqual(asset["title"], "Updated title")
        self.assertEqual(asset["angle"], "research")
        # Hand-added fields not present in the new entry survive the merge.
        self.assertEqual(asset["shot"], "hand added")

    def test_cmd_download_writes_manifest_after_each_url_even_if_later_url_fails(self) -> None:
        args = argparse.Namespace(
            out=str(self.out),
            urls=["https://example.test/first.mp4", "https://example.test/second.mp4"],
            embedded=False,
            section=None,
            max_height=1080,
            max_mb=0,
            max_duration=0,
            limit=1,
            no_install=True,
            json=True,
        )
        first = fake_record(self.out, "first.mp4", title="First saved clip")
        stdout = io.StringIO()
        with mock.patch.object(
            sa, "download_any", side_effect=[[first], RuntimeError("second URL exploded")]
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = sa.cmd_download(args)
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(len(payload["downloads"]), 1)
        self.assertTrue(any("second URL exploded" in item["message"] for item in payload["errors"]))
        manifest = json.loads((self.out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual([asset["file"] for asset in manifest["assets"]], ["first.mp4"])
        self.assertEqual(manifest["project"], "First saved clip")
        self.assertIn("First saved clip", (self.out / "CREDITS.md").read_text(encoding="utf-8"))


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class YtdlpRetryAndErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.fake = self.root / "fake-yt-dlp"
        self.fake.write_text(FAKE_YTDLP, encoding="utf-8")
        self.fake.chmod(0o755)
        self.counter = self.root / "counter.txt"
        self._probe = mock.patch.object(sa, "_probe_media", return_value={})
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def _download(self, mode: str, **kwargs):
        env = {"FAKE_YTDLP_MODE": mode, "FAKE_YTDLP_COUNTER": str(self.counter)}
        kwargs.setdefault("retry_backoff", 0)
        with mock.patch.dict(os.environ, env), mock.patch.object(sa, "find_ffmpeg", return_value=None):
            return sa.download_via_ytdlp(
                "https://example.test/watch?v=abc123",
                self.out,
                ytdlp=str(self.fake),
                allow_install=False,
                **kwargs,
            )

    def _attempts(self) -> int:
        return int(self.counter.read_text(encoding="utf-8")) if self.counter.exists() else 0

    def test_transient_403_is_retried_once_and_succeeds(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            record = self._download("fail-once")
        self.assertEqual(self._attempts(), 2)
        self.assertEqual(record["entry"]["title"], "Fake Clip")
        self.assertTrue(Path(record["path"]).exists())
        self.assertIn("transient failure", stderr.getvalue())
        self.assertIn("retry 1", stderr.getvalue())
        self.assertIn("403", stderr.getvalue())

    def test_persistent_403_reports_final_error_after_one_retry(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(RuntimeError) as ctx:
                self._download("always-403")
        self.assertEqual(self._attempts(), 2)
        message = str(ctx.exception)
        self.assertIn("HTTP Error 403", message)
        self.assertIn("yt-dlp failed", message)
        self.assertNotIn("Traceback", message)
        self.assertTrue(stderr.getvalue().count("transient failure") == 1)
        self.assertEqual([p.name for p in self.out.iterdir()] if self.out.exists() else [], [])

    def test_non_transient_error_is_not_retried(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            self._download("unsupported")
        self.assertEqual(self._attempts(), 1)
        self.assertIn("Unsupported URL", str(ctx.exception))

    def test_find_retries_transient_403_before_falling_through(self) -> None:
        raw = {"Apollo 11": [yt_entry("retry000001", "Apollo 11 landing footage")]}
        out = self.root / "find-out"
        env = {"FAKE_YTDLP_MODE": "fail-once", "FAKE_YTDLP_COUNTER": str(self.counter)}
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sa, "find_ytdlp", return_value=str(self.fake)), \
                mock.patch.object(sa, "find_ffmpeg", return_value=None), \
                mock.patch.object(sa, "yt_search", return_value=[dict(item) for item in raw["Apollo 11"]]), \
                mock.patch.object(sa.time, "sleep") as sleeper, contextlib.redirect_stderr(stderr):
            payload = sa.run_find(
                "Apollo 11", sources=["youtube"], download_n=1, out_dir=str(out), allow_install=False
            )
        self.assertEqual(self._attempts(), 2)
        self.assertIn(mock.call(1.0), sleeper.call_args_list)
        self.assertEqual(len(payload["downloads"]), 1)
        self.assertEqual(payload["downloads"][0]["entry"]["title"], "Fake Clip")
        self.assertTrue((out / "sources.json").exists())
        self.assertIn("retry 1", stderr.getvalue())

    def test_traceback_noise_is_summarized_unless_verbose(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(RuntimeError) as ctx:
                self._download("traceback", transient_retries=0)
        message = str(ctx.exception)
        self.assertEqual(message, "yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden")
        self.assertNotIn("Traceback", message)
        self.assertNotIn("\n", message)
        self.assertNotIn("Traceback", stderr.getvalue())

        self.counter.unlink(missing_ok=True)
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_VERBOSE": "1"}), contextlib.redirect_stderr(stderr):
            with self.assertRaises(RuntimeError):
                self._download("traceback", transient_retries=0)
        self.assertIn("Traceback", stderr.getvalue())
        self.assertIn("verbose yt-dlp stderr", stderr.getvalue())

    def test_transient_classifier_covers_403_5xx_network_but_not_challenges_or_404(self) -> None:
        for text in (
            "ERROR: unable to download video data: HTTP Error 403: Forbidden",
            "ERROR: HTTP Error 500: Internal Server Error",
            "ERROR: unable to download webpage: HTTP Error 503: Service Unavailable",
            "ERROR: HTTP Error 429: Too Many Requests",
            "ERROR: Unable to download webpage: <urlopen error [Errno 104] Connection reset by peer>",
            "ERROR: The read operation timed out",
        ):
            self.assertTrue(sa._is_transient_ytdlp_error(text), msg=text)
        for text in (
            "ERROR: Sign in to confirm you're not a bot. Use --cookies-from-browser",
            "ERROR: Unsupported URL: https://accounts.google.com/ServiceLogin",
            "ERROR: HTTP Error 403: Forbidden (private video; sign in required)",
            "ERROR: HTTP Error 404: Not Found",
            "ERROR: Video unavailable",
            "ERROR: Requested format is not available",
        ):
            self.assertFalse(sa._is_transient_ytdlp_error(text), msg=text)

    def test_limit_errors_suggest_raising_cap_or_using_section(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DurationLimitError) as ctx:
                self._download("duration-filter", max_duration=5)
        self.assertIn("--max-duration 5", str(ctx.exception))
        self.assertIn("Raise --max-duration", str(ctx.exception))
        self.assertIn("--section START-END", str(ctx.exception))

        with self.assertRaises(sa.DownloadLimitError) as ctx:
            self._download("big", max_mb=1)
        self.assertIn("--max-mb 1", str(ctx.exception))
        self.assertIn("Raise --max-mb", str(ctx.exception))
        self.assertIn("--section START-END", str(ctx.exception))

        # Non-zero yt-dlp exits for --max-filesize / --match-filter are limit errors too, not retried.
        self.counter.unlink()
        with self.assertRaises(sa.DownloadLimitError) as ctx:
            self._download("max-filesize-error", max_mb=1)
        self.assertEqual(self._attempts(), 1)
        self.assertIn("Raise --max-mb", str(ctx.exception))
        self.assertIn("--section START-END", str(ctx.exception))

        self.counter.unlink()
        with self.assertRaises(sa.DurationLimitError) as ctx:
            self._download("filter-error", max_duration=5)
        self.assertEqual(self._attempts(), 1)
        self.assertIn("Raise --max-duration", str(ctx.exception))
        self.assertIn("--section START-END", str(ctx.exception))


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class FilenameAndAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.fake = self.root / "fake-yt-dlp"
        self.fake.write_text(FAKE_YTDLP, encoding="utf-8")
        self.fake.chmod(0o755)
        self._probe = mock.patch.object(sa, "_probe_media", return_value={})
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def _download(self, title: str):
        with mock.patch.dict(os.environ, {"FAKE_YTDLP_MODE": "success", "FAKE_YTDLP_TITLE": title}), \
                mock.patch.object(sa, "find_ffmpeg", return_value=None):
            return sa.download_via_ytdlp(
                "https://example.test/watch?v=abc123", self.out, ytdlp=str(self.fake), allow_install=False
            )

    def test_normalize_filename_fullwidth_punctuation(self) -> None:
        self.assertEqual(
            sa._normalize_filename("Dune： Part Three ｜ Official Trailer [okkQl4_nkRs].mp4"),
            "Dune - Part Three - Official Trailer [okkQl4_nkRs].mp4",
        )
        self.assertEqual(
            sa._normalize_filename("TEL AVIV ERUPTS： Clashes ｜ Live.webm"),
            "TEL AVIV ERUPTS - Clashes - Live.webm",
        )
        self.assertEqual(sa._normalize_filename("Spider-Man – No Way Home…mp4"), "Spider-Man - No Way Home...mp4")
        self.assertEqual(sa._normalize_filename("Plain Clip [abc123].mp4"), "Plain Clip [abc123].mp4")
        cleaned = sa._normalize_filename("Dune： Part Three ｜ Official Trailer.mp4")
        for bad in ("：", "｜", "|", ":", "\u3000"):
            self.assertNotIn(bad, cleaned)

    def test_ytdlp_download_normalizes_filename_and_avoids_collisions(self) -> None:
        title = "Dune： Part Three ｜ Official Trailer"
        first = self._download(title)
        self.assertEqual(Path(first["path"]).name, "Dune - Part Three - Official Trailer [abc123].mp4")
        self.assertEqual(first["entry"]["file"], "Dune - Part Three - Official Trailer [abc123].mp4")
        self.assertTrue(Path(first["path"]).exists())
        self.assertFalse((self.out / f"{title} [abc123].mp4").exists())

        second = self._download(title)
        self.assertEqual(Path(second["path"]).name, "Dune - Part Three - Official Trailer [abc123] (2).mp4")
        self.assertTrue(Path(second["path"]).exists())
        self.assertTrue(Path(first["path"]).exists())

    def test_attribution_helpers_humanize_cdn_and_filenames(self) -> None:
        self.assertEqual(
            sa._readable_publisher(
                "https://www.dunemovie.net/",
                "https://d2bu9v0mnky9ur.cloudfront.net/mobile-home-highres-70117b8bbb.mp4",
            ),
            "dunemovie.net",
        )
        self.assertTrue(
            sa._readable_publisher(None, "https://d2bu9v0mnky9ur.cloudfront.net/x.mp4").startswith(
                "Unknown publisher (CDN:"
            )
        )
        self.assertEqual(sa._normalize_publisher("www.nasa.gov"), "nasa.gov")
        self.assertEqual(
            sa._readable_media_title("mobile-home-highres-70117b8bbb.mp4", None, fallback="Unknown"),
            "Mobile home highres",
        )
        self.assertEqual(
            sa._readable_media_title(
                "Dune: Part Three | Official Movie Site",
                "https://d2bu9v0mnky9ur.cloudfront.net/mobile-home-highres-70117b8bbb.mp4",
            ),
            "Dune: Part Three | Official Movie Site",
        )
        self.assertEqual(
            sa._resolve_research_title(
                {"title": "mobile home highres 70117b8bbb", "url": "https://cdn.example/x/mobile-home-highres-70117b8bbb.mp4"},
                origin_title="Dune: Part Three | Official Movie Site",
                entity_name="Dune",
            ),
            "Dune: Part Three | Official Movie Site",
        )
        self.assertEqual(
            sa._resolve_research_title(
                {"title": "mobile home highres 70117b8bbb", "url": "https://cdn.example/x/mobile-home-highres-70117b8bbb.mp4"},
                origin_title=None,
                entity_name="Dune",
            ),
            "Mobile home highres",
        )


class LimitGuidanceAndFindReportingTests(unittest.TestCase):
    def test_direct_duration_limit_suggests_raising_cap_or_section(self) -> None:
        server = LocalServer({"/clip.mp4": (200, "video/mp4", MP4_BYTES)})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(sa, "_probe_media", return_value={"duration": 120.0}):
                    with self.assertRaises(sa.DurationLimitError) as ctx:
                        sa.download_direct(server.base + "/clip.mp4", Path(tmp) / "out", max_duration=60, backoff=0)
                message = str(ctx.exception)
                self.assertIn("120.0s", message)
                self.assertIn("--max-duration 60", message)
                self.assertIn("Raise --max-duration", message)
                self.assertIn("--section START-END", message)
                self.assertIn("--max-duration 121", message)
        finally:
            server.close()

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_find_reports_skipped_overlong_candidates_and_still_downloads_next(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            raw = {
                "Apollo 11": [
                    yt_entry("long0000001", "Apollo 11 official highlights", duration=900),
                    yt_entry("short000002", "Apollo 11 landing clip", duration=60),
                ]
            }
            record = fake_record(out, "short.mp4", title="Apollo 11 landing clip")

            def fake_download(url, target_dir, **kwargs):
                if "long0000001" in url:
                    raise AssertionError("overlong candidate must be skipped before download")
                return record

            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in raw["Apollo 11"]]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
                payload = sa.run_find(
                    "Apollo 11", sources=["youtube"], per_angle=2, download_n=2, max_duration=600,
                    out_dir=str(out), allow_install=False,
                )
            self.assertEqual(len(payload["downloads"]), 1)
            self.assertEqual(payload["downloads"][0]["entry"]["file"], "short.mp4")
            self.assertEqual(len(payload["limit_skips"]), 1)
            skip = payload["limit_skips"][0]
            self.assertEqual(skip["reason"], "duration_limit")
            self.assertEqual(skip["limit_type"], "max_duration")
            self.assertEqual(skip["limit"], 600)
            self.assertEqual(skip["duration"], 900)
            self.assertEqual(skip["suggested_max_duration"], 901)
            self.assertEqual(skip["url"], "https://www.youtube.com/watch?v=long0000001")
            self.assertIn("Apollo 11 official highlights", skip["message"])
            self.assertIn("Raise --max-duration", skip["message"])
            self.assertIn("--section START-END", skip["message"])
            self.assertIn(skip, payload["download_errors"])
            long_candidate = next(
                cand for cand in payload["angles"][0]["candidates"] if cand["id"] == "long0000001"
            )
            self.assertEqual(long_candidate["download_skipped"]["reason"], "duration_limit")
            self.assertEqual(long_candidate["download_skipped"]["limit"], 600)
            markdown = sa.render_find_markdown(payload)
            self.assertIn("download skipped:", markdown)
            self.assertIn("Raise --max-duration", markdown)
            self.assertIn("--section START-END", markdown)
            json.dumps(payload)

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_find_reports_download_size_limit_with_structured_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            raw = {"Apollo 11": [yt_entry("one00000001", "Apollo 11 landing clip", duration=60)]}

            def fake_download(url, target_dir, **kwargs):
                raise sa.DownloadLimitError(
                    "download did not complete within --max-mb 180; removed partial files. "
                    "Raise --max-mb (or 0 for unlimited) or download a shorter clip with --section START-END on the chosen URL."
                )

            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in raw["Apollo 11"]]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
                payload = sa.run_find(
                    "Apollo 11", sources=["youtube"], download_n=1, max_mb=180,
                    out_dir=str(out), allow_install=False,
                )
            self.assertEqual(payload["downloads"], [])
            self.assertEqual(len(payload["limit_skips"]), 1)
            skip = payload["limit_skips"][0]
            self.assertEqual(skip["reason"], "size_limit")
            self.assertEqual(skip["limit_type"], "max_mb")
            self.assertEqual(skip["limit"], 180)
            self.assertEqual(skip["title"], "Apollo 11 landing clip")
            self.assertIn("Raise --max-mb", skip["message"])
            self.assertIn("--section START-END", skip["message"])
            candidate = payload["angles"][0]["candidates"][0]
            self.assertEqual(candidate["download_skipped"]["reason"], "size_limit")
            # Wrapped direct-download size errors are classified from their message too.
            wrapped = RuntimeError(
                "direct download failed: file is larger than --max-mb 80. Raise --max-mb (or 0 for unlimited) "
                "or download a shorter clip with --section START-END on the chosen URL."
            )
            fields = sa._limit_error_fields(wrapped, 1800, 80)
            self.assertIsNotNone(fields)
            self.assertEqual(fields["reason"], "size_limit")
            self.assertEqual(fields["limit"], 80)
            duration_fields = sa._limit_error_fields(
                RuntimeError("direct download failed: downloaded media is 100.0s, longer than --max-duration 30s"),
                30,
                0,
            )
            self.assertEqual(duration_fields["reason"], "duration_limit")
            self.assertIsNone(sa._limit_error_fields(RuntimeError("HTTP 403 Forbidden"), 30, 0))

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_find_max_duration_zero_allows_long_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            raw = {"Apollo 11": [yt_entry("long0000001", "Apollo 11 official highlights", duration=9000)]}
            record = fake_record(out, "long.mp4", title="Apollo 11 official highlights")
            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(item) for item in raw["Apollo 11"]]
            ), mock.patch.object(sa, "download_via_ytdlp", return_value=record) as downloader:
                payload = sa.run_find(
                    "Apollo 11", sources=["youtube"], download_n=1, max_duration=0,
                    min_confidence=0.0, total_mb=0, out_dir=str(out), allow_install=False,
                )
            downloader.assert_called_once()
            self.assertEqual(len(payload["downloads"]), 1)
            self.assertNotIn("limit_skips", payload)


class ResearchAttributionAndLabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.server = LocalServer(
            {
                "/media/mobile-home-highres-70117b8bbb.mp4": (200, "video/mp4", MP4_BYTES),
                "/clip.mp4": (200, "video/mp4", MP4_BYTES),
            }
        )

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def test_find_research_propagates_page_title_origin_and_credits(self) -> None:
        out = self.root / "dune-out"
        media_url = self.server.base + "/media/mobile-home-highres-70117b8bbb.mp4"
        page_url = self.server.base + "/films/dune"
        candidate = research_candidate(
            media_url,
            title="mobile home highres 70117b8bbb",
            found_on=page_url,
            reason="embedded on inspected page",
            auto_download=True,
        )
        research_payload = fake_research_payload(
            [candidate],
            sites=[
                {
                    "url": self.server.base + "/",
                    "final_url": self.server.base + "/",
                    "title": "Dune: Part Three | Official Movie Site",
                    "pages_inspected": [
                        {"url": page_url, "final_url": page_url, "title": "Dune: Part Three | Official Movie Site", "error": None}
                    ],
                }
            ],
            subject="Dune",
        )
        with mock.patch.object(
            sa.scout, "scout", return_value={"query": "Dune", "kind": "all", "results": [], "errors": []}
        ), mock.patch.object(sa.research, "research", return_value=research_payload), mock.patch.object(
            sa, "_probe_media", return_value={}
        ):
            payload = sa.run_find(
                "Dune", sources=["wikimedia"], research_enabled=True, download_research_n=1,
                out_dir=str(out), allow_install=False, timeout=30,
            )
        self.assertEqual(len(payload["downloads"]), 1)
        entry = payload["downloads"][0]["entry"]
        self.assertEqual(entry["angle"], "research")
        self.assertIn("shot", entry)
        self.assertEqual(entry["title"], "Dune: Part Three | Official Movie Site")
        self.assertNotIn("mobile-home-highres", entry["title"])
        self.assertEqual(entry["origin_page"], page_url)
        self.assertEqual(entry["page_title"], "Dune: Part Three | Official Movie Site")
        self.assertEqual(entry["publisher"], "127.0.0.1")
        self.assertEqual(entry["research"]["found_on"], page_url)
        self.assertEqual(entry["research"]["subject"], "Dune")
        manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
        asset = manifest["assets"][0]
        self.assertEqual(asset["origin_page"], page_url)
        self.assertEqual(asset["research"]["found_on"], page_url)
        self.assertEqual(asset["angle"], "research")
        self.assertEqual(manifest["project"], "Dune")
        credits = (out / "CREDITS.md").read_text(encoding="utf-8")
        self.assertIn("**Title:** Dune: Part Three | Official Movie Site", credits)
        self.assertIn(f"**Found on page:** {page_url}", credits)
        self.assertIn("**Research provenance:**", credits)
        self.assertIn("subject: Dune", credits)
        self.assertIn("**Shot type:** research", credits)

    def test_credits_surfaces_research_found_on_for_legacy_entries(self) -> None:
        out = self.root / "legacy-credits"
        entry = {
            "file": "loop.mp4",
            "source_url": "https://d2bu9v0mnky9ur.cloudfront.net/mobile-home-highres-70117b8bbb.mp4",
            "direct_url": "https://d2bu9v0mnky9ur.cloudfront.net/mobile-home-highres-70117b8bbb.mp4",
            "title": "mobile-home-highres-70117b8bbb.mp4",
            "publisher": "d2bu9v0mnky9ur.cloudfront.net",
            "research": {
                "subject": "Dune",
                "entity": "Dune",
                "kind": "media",
                "category": "video",
                "confidence": 0.8,
                "reason": "embedded on inspected page",
                "found_on": "https://www.dunemovie.net/",
                "official": True,
            },
            "downloaded_at": "2026-12-21T00:00:00Z",
            "method": "direct",
        }
        _, credits_path = sa.write_manifest(out, [entry])
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("**Title:** Mobile home highres", credits)
        self.assertIn("**Publisher / creator:** dunemovie.net", credits)
        self.assertIn("**Found on page:** https://www.dunemovie.net/", credits)
        self.assertIn("**Research provenance:**", credits)

    def test_cmd_download_angle_shot_and_project_name_labels(self) -> None:
        out = self.root / "labelled-out"
        args = argparse.Namespace(
            out=str(out),
            urls=[self.server.base + "/clip.mp4"],
            embedded=False,
            section=None,
            max_height=1080,
            max_mb=0,
            max_duration=0,
            limit=1,
            no_install=True,
            json=True,
            angle="b-roll",
            shot="02 street at night",
            project_name="Night City Film",
        )
        stdout = io.StringIO()
        patched_probe = {"duration": None}
        with mock.patch.object(sa, "_probe_media", return_value=patched_probe), \
                mock.patch.object(sa, "_probe_duration", return_value=None), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = sa.cmd_download(args)
        self.assertEqual(code, 0)
        manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["project"], "Night City Film")
        asset = manifest["assets"][0]
        self.assertEqual(asset["angle"], "b-roll")
        self.assertEqual(asset["shot"], "02 street at night")
        credits = (out / "CREDITS.md").read_text(encoding="utf-8")
        self.assertIn("**Shot type:** b-roll", credits)
        self.assertIn("**Shot label:** 02 street at night", credits)
        parser = sa.build_parser()
        parsed = parser.parse_args(
            ["download", "https://example.test/a.mp4", "--angle", "onboard", "--shot", "03", "--project-name", "Film"]
        )
        self.assertEqual(parsed.angle, "onboard")
        self.assertEqual(parsed.shot, "03")
        self.assertEqual(parsed.project_name, "Film")
        defaults = parser.parse_args(["download", "https://example.test/a.mp4"])
        self.assertIsNone(defaults.angle)
        self.assertIsNone(defaults.shot)
        self.assertIsNone(defaults.project_name)

    def test_cmd_download_derives_project_name_from_entry_and_keeps_existing(self) -> None:
        out = self.root / "derived-project"
        out.mkdir(parents=True, exist_ok=True)
        (out / "sources.json").write_text(
            json.dumps({"project": "Existing Film", "assets": []}), encoding="utf-8"
        )

        def make_args(project_name=None):
            return argparse.Namespace(
                out=str(out),
                urls=["https://example.test/a.mp4"],
                embedded=False,
                section=None,
                max_height=1080,
                max_mb=0,
                max_duration=0,
                limit=1,
                no_install=True,
                json=True,
                project_name=project_name,
            )

        record = fake_record(out, "a.mp4", title="Dune - Part Three - Official Trailer", file="a.mp4")
        with mock.patch.object(sa, "download_any", return_value=[record]), contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(io.StringIO()):
            code = sa.cmd_download(make_args())
        self.assertEqual(code, 0)
        manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["project"], "Existing Film")
        self.assertEqual(manifest["assets"][0]["angle"], None)
        self.assertEqual(manifest["assets"][0]["shot"], None)

        # Fresh folder derives project from the downloaded item; explicit flag overrides an existing value.
        fresh = self.root / "fresh-project"
        record2 = fake_record(fresh, "trailer.mp4", title="Dune - Part Three - Official Trailer", file="trailer.mp4")
        args2 = argparse.Namespace(
            out=str(fresh), urls=["https://example.test/trailer.mp4"], embedded=False, section=None,
            max_height=1080, max_mb=0, max_duration=0, limit=1, no_install=True, json=True,
        )
        with mock.patch.object(sa, "download_any", return_value=[record2]), contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(io.StringIO()):
            sa.cmd_download(args2)
        self.assertEqual(
            json.loads((fresh / "sources.json").read_text(encoding="utf-8"))["project"],
            "Dune - Part Three - Official Trailer",
        )
        explicit_args = argparse.Namespace(
            out=str(fresh), urls=["https://example.test/trailer.mp4"], embedded=False, section=None,
            max_height=1080, max_mb=0, max_duration=0, limit=1, no_install=True, json=True,
            project_name="Explicit Project",
        )
        with mock.patch.object(sa, "download_any", return_value=[record2]), contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(io.StringIO()):
            sa.cmd_download(explicit_args)
        self.assertEqual(
            json.loads((fresh / "sources.json").read_text(encoding="utf-8"))["project"],
            "Explicit Project",
        )


class LoginAndResearchErrorTests(unittest.TestCase):
    def test_login_and_challenge_url_detection(self) -> None:
        for url in (
            "https://accounts.google.com/ServiceLogin?continue=https://www.youtube.com/",
            "https://accounts.google.com/v3/signin/rejected?foo=1",
            "https://www.youtube.com/signin?next=/",
            "https://example.test/login?next=/media",
            "https://example.test/account/challenge",
            "https://challenges.cloudflare.com/turnstile/v0/api.js",
            "https://login.microsoftonline.com/common/oauth2/authorize",
        ):
            self.assertTrue(sa._is_login_or_challenge_url(url), msg=url)
        for url in (
            "https://www.youtube.com/watch?v=abc123",
            "https://cdn.example.test/media/clip.mp4",
            "https://archive.org/details/sample_item",
            "https://example.test/press-kit",
            "https://example.test/news/author-interview",
        ):
            self.assertFalse(sa._is_login_or_challenge_url(url), msg=url)

    def test_inspect_skips_login_iframes_and_reports_them(self) -> None:
        html = (
            "<html><head><title>Login Fallback Page</title></head><body>"
            '<iframe src="https://accounts.google.com/ServiceLogin?continue=https://www.youtube.com/"></iframe>'
            '<video src="/clip.mp4"></video></body></html>'
        )
        with mock.patch.object(sa.embed, "fetch_html", return_value=("https://example.test/page", html)):
            reports = sa.inspect_urls(["https://example.test/page"], probe_ytdlp=False)
        report = reports[0]
        self.assertEqual([c["url"] for c in report["candidates"]], ["https://example.test/clip.mp4"])
        self.assertEqual(len(report["skipped_candidates"]), 1)
        self.assertIn("accounts.google.com/ServiceLogin", report["skipped_candidates"][0]["url"])
        markdown = sa.render_inspect_markdown(reports)
        self.assertIn("Skipped login/challenge candidate(s): 1", markdown)

        login_only = '<html><head><title>Only Login</title></head><body><iframe src="https://accounts.google.com/ServiceLogin?x=1"></iframe></body></html>'
        with mock.patch.object(sa.embed, "fetch_html", return_value=("https://example.test/page", login_only)):
            reports = sa.inspect_urls(["https://example.test/page"], probe_ytdlp=False)
        self.assertEqual(reports[0]["candidates"], [])
        self.assertIn("Skipped login/challenge URL(s)", reports[0]["note"])

    def test_download_embedded_skips_login_candidates_without_calling_ytdlp(self) -> None:
        html = (
            "<html><head><title>Login Only</title></head><body>"
            '<iframe src="https://accounts.google.com/ServiceLogin?continue=https://www.youtube.com/"></iframe>'
            "</body></html>"
        )
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.embed, "fetch_html", return_value=("https://example.test/page", html)
        ), mock.patch.object(sa, "find_ytdlp") as finder, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_embedded_page("https://example.test/page", Path(tmp) / "out", allow_install=False)
        finder.assert_not_called()
        self.assertIn("login/challenge", str(ctx.exception).lower())

    def test_download_any_rejects_login_url_before_any_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sa, "find_ytdlp") as finder:
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_any(
                    "https://accounts.google.com/ServiceLogin?continue=https://www.youtube.com/",
                    Path(tmp) / "out",
                    allow_install=False,
                )
            finder.assert_not_called()
        self.assertIn("login", str(ctx.exception).lower())
        self.assertIn("does not follow logins", str(ctx.exception))

    def test_find_groups_repeated_research_errors_with_install_guidance(self) -> None:
        guidance = (
            "no direct media, stream or player iframe found in the page HTML "
            "(the player may need JavaScript; re-run with --render (optional Playwright: "
            "pip install playwright && playwright install chromium, or Obscura via OBSCURA_BIN; "
            "see references/optional-browser.md), or try a direct URL or another source)"
        )
        errors = [
            {"source": "inspect", "message": f"https://example.test/page-{index}: {guidance}"}
            for index in range(9)
        ]
        payload = fake_research_payload([])
        payload["errors"] = errors
        with mock.patch.object(
            sa.scout, "scout", return_value={"query": "Apollo 11", "kind": "all", "results": [], "errors": []}
        ), mock.patch.object(sa.research, "research", return_value=payload):
            result = sa.run_find("Apollo 11", sources=["wikimedia"], research_enabled=True, allow_install=False)
        research_errors = [item for item in result["errors"] if item["source"] == "research:inspect"]
        self.assertEqual(len(research_errors), 1)
        grouped = research_errors[0]
        self.assertEqual(grouped["count"], 9)
        self.assertEqual(len(grouped["urls"]), 9)
        self.assertIn("same error for 9 URLs", grouped["message"])
        self.assertIn("pip install playwright", grouped["message"])
        markdown = sa.render_find_markdown(result)
        self.assertEqual(markdown.count("pip install playwright"), 1)
        # The research payload itself still carries the individual per-page errors.
        self.assertEqual(len(result["research"]["errors"]), 9)

    def test_find_groups_identical_research_errors_without_url_prefix(self) -> None:
        payload = fake_research_payload([])
        payload["errors"] = [{"source": "site", "message": "homepage timed out"} for _ in range(3)]
        with mock.patch.object(
            sa.scout, "scout", return_value={"query": "Apollo 11", "kind": "all", "results": [], "errors": []}
        ), mock.patch.object(sa.research, "research", return_value=payload):
            result = sa.run_find("Apollo 11", sources=["wikimedia"], research_enabled=True, allow_install=False)
        grouped = [item for item in result["errors"] if item["source"] == "research:site"]
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["count"], 3)
        self.assertIn("repeated 3 times", grouped[0]["message"])
        # Single errors keep the original shape (no count key).
        single = sa._group_research_errors([{"source": "site", "message": "once"}])
        self.assertEqual(single, [{"source": "research:site", "message": "once"}])

    def test_cmd_download_reports_one_line_error_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(
                out=str(Path(tmp) / "out"),
                urls=["https://example.test/page"],
                embedded=False,
                section=None,
                max_height=1080,
                max_mb=0,
                max_duration=0,
                limit=1,
                no_install=True,
                json=True,
            )
            noisy = RuntimeError(
                "download failed: first line\nTraceback (most recent call last):\n  File \"x.py\", line 1\nRuntimeError: boom"
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(sa, "download_any", side_effect=noisy), contextlib.redirect_stdout(
                stdout
            ), contextlib.redirect_stderr(stderr):
                code = sa.cmd_download(args)
            self.assertEqual(code, 1)
            payload = json.loads(stdout.getvalue())
            message = payload["errors"][0]["message"]
            self.assertNotIn("Traceback", message)
            self.assertNotIn("\n", message)
            self.assertIn("first line", message)
            self.assertNotIn("Traceback", stderr.getvalue())
            self.assertEqual(len(stderr.getvalue().strip().splitlines()), 2)

            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_VERBOSE": "1"}), mock.patch.object(
                sa, "download_any", side_effect=noisy
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                sa.cmd_download(args)
            self.assertIn("Traceback", stderr.getvalue())


class DefaultsAndProjectNameTests(unittest.TestCase):
    def test_parser_defaults_are_shared_and_explicit(self) -> None:
        parser = sa.build_parser()
        find_args = parser.parse_args(["find", "Apollo 11"])
        download_args = parser.parse_args(["download", "https://example.test/a.mp4"])
        self.assertEqual(sa.FIND_DEFAULT_MAX_DURATION, 1800)
        self.assertEqual(sa.DOWNLOAD_DEFAULT_MAX_DURATION, 0)
        self.assertEqual(find_args.max_duration, sa.FIND_DEFAULT_MAX_DURATION)
        self.assertEqual(download_args.max_duration, sa.DOWNLOAD_DEFAULT_MAX_DURATION)
        self.assertEqual(find_args.max_height, 1080)
        self.assertEqual(download_args.max_height, 1080)
        self.assertEqual(find_args.max_mb, 0)
        self.assertEqual(download_args.max_mb, 0)
        self.assertEqual(parser.parse_args(["find", "Apollo 11", "--max-duration", "0"]).max_duration, 0)
        self.assertEqual(
            parser.parse_args(["download", "https://example.test/a.mp4", "--max-duration", "1800"]).max_duration,
            1800,
        )
        find_help = " ".join(parser._subparsers._group_actions[0].choices["find"].format_help().split())
        download_help = " ".join(parser._subparsers._group_actions[0].choices["download"].format_help().split())
        self.assertIn("1800", find_help)
        self.assertIn("download defaults to 0", find_help)
        self.assertIn("find defaults to 1800", download_help)
        self.assertIn("0 = no limit", download_help)
        self.assertIn("same for download", find_help)
        self.assertIn("same for find", download_help)

    def test_find_project_name_defaults_to_subject_and_can_be_overridden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = {"Doomsday": [yt_entry("one00000001", "Doomsday official trailer")]}
            out = root / "doomsday"
            record = fake_record(out, "trailer.mp4", title="Doomsday official trailer")

            def run(**kwargs):
                with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                    sa, "yt_search", return_value=[dict(item) for item in raw["Doomsday"]]
                ), mock.patch.object(sa, "download_via_ytdlp", return_value=record):
                    return sa.run_find(
                        "Doomsday", sources=["youtube"], download_n=1, out_dir=str(out),
                        allow_install=False, **kwargs,
                    )

            run()
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["project"], "Doomsday")
            self.assertNotEqual(manifest["project"], out.name)

            run(project_name="Doomsday Feature Film")
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["project"], "Doomsday Feature Film")

            # Without an explicit override a later run keeps the existing project name.
            run()
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["project"], "Doomsday Feature Film")
            parser = sa.build_parser()
            parsed = parser.parse_args(["find", "Doomsday", "--project-name", "My Film"])
            self.assertEqual(parsed.project_name, "My Film")


if __name__ == "__main__":
    unittest.main()

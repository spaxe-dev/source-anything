#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Download reliability tests: range resume, retries, caps, duration, codecs.

Stdlib only and deterministic: local HTTP servers and fake yt-dlp/ffmpeg
scripts; no network access.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import sa  # noqa: E402

MP4_PREFIX = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 48
BODY = MP4_PREFIX + (b"0123456789abcdef" * 20000)  # ~320 KB


def with_prefix(extra: bytes) -> bytes:
    return MP4_PREFIX + extra


class LocalServer:
    """Tiny threaded HTTP server with a per-test dispatch callback."""

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                record = {
                    "path": self.path,
                    "range": self.headers.get("Range"),
                    "headers": dict(self.headers.items()),
                }
                outer.requests.append(record)
                outer.dispatch(self, record)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def send_bytes(handler, status: int, body: bytes, content_type: str = "video/mp4", headers=None) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    for key, value in (headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    if body:
        try:
            handler.wfile.write(body)
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def send_stream_without_length(handler, body: bytes, content_type: str = "video/mp4") -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(body)
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass


def send_truncated(handler, body: bytes, cut: int, content_type: str = "video/mp4", headers=None) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    for key, value in (headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(body[:cut])
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass
    try:
        handler.connection.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def send_range_aware(
    handler,
    body: bytes,
    range_header,
    *,
    content_type: str = "video/mp4",
    ignore_range: bool = False,
    truncate_at=None,
    advertise_ranges: bool = True,
) -> None:
    total = len(body)
    headers = {"Accept-Ranges": "bytes"} if advertise_ranges else {}
    status = 200
    payload = body
    if range_header and not ignore_range:
        match = re.fullmatch(r"bytes=(\d+)-", range_header.strip())
        if match:
            start = int(match.group(1))
            if start >= total:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{total}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            status = 206
            payload = body[start:]
            headers["Content-Range"] = f"bytes {start}-{total - 1}/{total}"
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(payload)))
    for key, value in headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    if truncate_at is not None and truncate_at < len(payload):
        handler.close_connection = True
        try:
            handler.wfile.write(payload[:truncate_at])
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        try:
            handler.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        return
    try:
        handler.wfile.write(payload)
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass


class DirectDownloadTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.servers = []
        self._probe = mock.patch.object(sa, "_probe_media", return_value={})
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        for server in self.servers:
            server.close()
        self._tmp.cleanup()

    def serve(self, dispatch) -> LocalServer:
        server = LocalServer(dispatch)
        self.servers.append(server)
        return server

    def part_for(self, url: str, ext: str = "mp4", title=None) -> Path:
        return self.out / f"{sa._direct_name_base(url, title)}{ext}.part"

    def target_for(self, url: str, ext: str = "mp4", title=None) -> Path:
        return self.out / f"{sa._direct_name_base(url, title)}{ext}"

    def files(self):
        if not self.out.exists():
            return []
        return sorted(path.name for path in self.out.iterdir() if path.is_file())


class RangeResumeTests(DirectDownloadTestCase):
    def test_resume_after_truncated_response_with_206(self) -> None:
        cut = 100_000
        body = BODY

        def dispatch(handler, record):
            if record["range"]:
                send_range_aware(handler, body, record["range"])
            else:
                send_truncated(handler, body, cut)

        server = self.serve(dispatch)
        url = server.base + "/resume.mp4"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 2)
        self.assertIsNone(server.requests[0]["range"])
        self.assertEqual(server.requests[1]["range"], f"bytes={cut}-")
        target = Path(record["path"])
        self.assertEqual(target.read_bytes(), body)
        self.assertEqual(self.files(), [target.name])
        self.assertEqual(record["entry"]["bytes"], len(body))
        self.assertEqual(record["entry"]["resumed_from_bytes"], cut)
        self.assertEqual(record["entry"]["source_url"], url)

    def test_pre_existing_part_is_resumed(self) -> None:
        body = with_prefix(b"R" * 250_000)
        cut = 50_000

        def dispatch(handler, record):
            send_range_aware(handler, body, record["range"])

        server = self.serve(dispatch)
        url = server.base + "/movie.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        part = self.part_for(url)
        part.write_bytes(body[:cut])
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.requests[0]["range"], f"bytes={cut}-")
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        self.assertEqual(self.files(), [Path(record["path"]).name])
        self.assertEqual(record["entry"]["resumed_from_bytes"], cut)

    def test_server_ignoring_range_restarts_from_zero_on_200(self) -> None:
        body = with_prefix(b"F" * 200_000)

        def dispatch(handler, record):
            send_range_aware(handler, body, record["range"], ignore_range=True)

        server = self.serve(dispatch)
        url = server.base + "/fallback.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        self.part_for(url).write_bytes(b"stale partial bytes" * 100)
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 1)
        self.assertTrue((server.requests[0]["range"] or "").startswith("bytes="))
        # 200 means ignore the Range header and overwrite, never append.
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        self.assertEqual(self.files(), [Path(record["path"]).name])
        self.assertNotIn("resumed_from_bytes", record["entry"])

    def test_416_with_complete_part_finalizes_without_refetching(self) -> None:
        body = with_prefix(b"C" * 5000)

        def dispatch(handler, record):
            total = len(body)
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{total}")
            handler.send_header("Content-Type", "video/mp4")
            handler.send_header("Content-Length", "0")
            handler.end_headers()

        server = self.serve(dispatch)
        url = server.base + "/complete.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        self.part_for(url).write_bytes(body)
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.requests[0]["range"], f"bytes={len(body)}-")
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        self.assertEqual(record["entry"]["bytes"], len(body))
        self.assertEqual(record["entry"]["resumed_from_bytes"], len(body))
        self.assertEqual(self.files(), [Path(record["path"]).name])

    def test_416_with_stale_part_restarts_fresh(self) -> None:
        body = with_prefix(b"S" * 5000)

        def dispatch(handler, record):
            if record["range"]:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{len(body)}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
            else:
                send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/stale.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        self.part_for(url).write_bytes(b"tiny")
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(server.requests[0]["range"], "bytes=4-")
        self.assertIsNone(server.requests[1]["range"])
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        self.assertEqual(self.files(), [Path(record["path"]).name])

    def test_corrupt_part_is_discarded_and_restarted(self) -> None:
        body = with_prefix(b"G" * 120_000)
        cut = 1000

        def dispatch(handler, record):
            send_range_aware(handler, body, record["range"])

        server = self.serve(dispatch)
        url = server.base + "/corrupt.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        garbage = b"<html>not media</html>" * 100
        self.part_for(url).write_bytes(garbage)
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(server.requests[0]["range"], f"bytes={len(garbage)}-")
        self.assertIsNone(server.requests[1]["range"])
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        self.assertGreater(len(body), cut)

    def test_zero_byte_part_is_ignored(self) -> None:
        body = with_prefix(b"Z" * 100)

        def dispatch(handler, record):
            send_range_aware(handler, body, record["range"])

        server = self.serve(dispatch)
        url = server.base + "/zero.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        self.part_for(url).write_bytes(b"")
        record = sa.download_direct(url, self.out, backoff=0)
        self.assertIsNone(server.requests[0]["range"])
        self.assertEqual(Path(record["path"]).read_bytes(), body)


class RetryTests(DirectDownloadTestCase):
    def test_5xx_retries_with_exponential_backoff_then_succeeds(self) -> None:
        body = with_prefix(b"R" * 1000)
        state = {"count": 0}

        def dispatch(handler, record):
            state["count"] += 1
            if state["count"] <= 2:
                send_bytes(handler, 503, b"busy", "text/plain")
            else:
                send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/flaky.mp4"
        with mock.patch.object(sa.time, "sleep") as sleeper, contextlib.redirect_stderr(io.StringIO()):
            record = sa.download_direct(url, self.out, backoff=0.5)
        self.assertEqual(len(server.requests), 3)
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [0.5, 1.0])
        self.assertEqual(Path(record["path"]).read_bytes(), body)

    def test_5xx_exhausted_raises_and_cleans_up(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 502, b"bad gateway", "text/plain")

        server = self.serve(dispatch)
        url = server.base + "/down.mp4"
        with mock.patch.object(sa.time, "sleep") as sleeper, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(url, self.out, retries=2, backoff=0.25)
        self.assertEqual(len(server.requests), 3)
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [0.25, 0.5])
        self.assertFalse(ctx.exception.fallback)
        self.assertEqual(ctx.exception.status, 502)
        self.assertEqual(self.files(), [])

    def test_exhausted_retries_remove_partial_file(self) -> None:
        def dispatch(handler, record):
            if not record["range"]:
                send_truncated(handler, BODY, 100_000)
            else:
                send_bytes(handler, 503, b"busy", "text/plain")

        server = self.serve(dispatch)
        url = server.base + "/partial.mp4"
        with mock.patch.object(sa.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(url, self.out, retries=1, backoff=0)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(self.files(), [])

    def test_non_retryable_4xx_is_not_retried(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 404, b"nope", "text/plain")

        server = self.serve(dispatch)
        url = server.base + "/missing.mp4"
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa.download_direct(url, self.out, retries=3, backoff=0)
        self.assertEqual(len(server.requests), 1)
        self.assertFalse(ctx.exception.fallback)
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.files(), [])

    def test_429_is_retryable(self) -> None:
        body = with_prefix(b"Q" * 100)
        state = {"count": 0}

        def dispatch(handler, record):
            state["count"] += 1
            if state["count"] == 1:
                send_bytes(handler, 429, b"slow down", "text/plain")
            else:
                send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/limited.mp4"
        with mock.patch.object(sa.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            record = sa.download_direct(url, self.out, backoff=0)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(Path(record["path"]).read_bytes(), body)


class RateLimitAndUserAgentTests(DirectDownloadTestCase):
    def test_429_honors_retry_after_with_jitter_and_policy_ua(self) -> None:
        body = with_prefix(b"R" * 200)
        state = {"count": 0}

        def dispatch(handler, record):
            state["count"] += 1
            if state["count"] == 1:
                send_bytes(handler, 429, b"slow down", "text/plain", headers={"Retry-After": "2"})
            else:
                send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/wikimedia-like.webm"
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            sa.time, "sleep"
        ) as sleeper, mock.patch.object(sa.random, "uniform", return_value=0.25) as rnd, contextlib.redirect_stderr(
            io.StringIO()
        ):
            record = sa.download_direct(url, self.out, backoff=0.5)
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(Path(record["path"]).read_bytes(), body)
        rnd.assert_called_once_with(0.0, 0.4)
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [2.25])
        headers = {key.lower(): value for key, value in server.requests[0]["headers"].items()}
        ua = headers.get("user-agent", "")
        self.assertIn("source-anything/0.3.0", ua)
        self.assertIn("github.com/spaxe-dev/source-anything", ua)
        self.assertNotIn("Mozilla", ua)
        self.assertNotIn("Chrome", ua)
        self.assertNotIn("AppleWebKit", ua)

    def test_429_long_retry_after_stops_immediately_and_reports_cleanly(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 429, b"rate limited", "text/plain", headers={"Retry-After": "120"})

        server = self.serve(dispatch)
        url = server.base + "/pinned.webm"
        with mock.patch.object(sa.time, "sleep") as sleeper, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(url, self.out, backoff=0.5)
        self.assertEqual(len(server.requests), 1)
        sleeper.assert_not_called()
        error = ctx.exception
        self.assertFalse(error.fallback)
        self.assertEqual(error.status, 429)
        message = str(error)
        self.assertIn("HTTP 429", message)
        self.assertIn("rate limited", message)
        self.assertIn("120", message)
        self.assertIn("retry cap", message)
        self.assertEqual(self.files(), [])

    def test_download_any_rate_limit_error_is_not_duplicated(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 429, b"rate limited", "text/plain", headers={"Retry-After": "120"})

        server = self.serve(dispatch)
        with mock.patch.object(sa.time, "sleep"), mock.patch.object(sa, "find_ytdlp") as finder, contextlib.redirect_stderr(
            io.StringIO()
        ):
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_any(server.base + "/pinned.webm", self.out, allow_install=False)
            finder.assert_not_called()
        message = str(ctx.exception)
        self.assertIn("HTTP 429", message)
        self.assertNotIn("direct download failed: direct download failed", message)
        self.assertEqual(self.files(), [])

    def test_429_without_retry_after_uses_bounded_jitter_backoff(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 429, b"slow down", "text/plain")

        server = self.serve(dispatch)
        url = server.base + "/busy.mp4"
        with mock.patch.object(sa.time, "sleep") as sleeper, mock.patch.object(
            sa.random, "uniform", return_value=0.2
        ) as rnd, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(url, self.out, retries=1, backoff=0.5)
        self.assertEqual(len(server.requests), 2)
        rnd.assert_called_once_with(0.0, 0.25)
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [0.7])
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("still rate limited after 2 attempt", str(ctx.exception))
        self.assertEqual(self.files(), [])

    def test_retry_after_parser_accepts_seconds_and_http_date(self) -> None:
        self.assertEqual(sa._parse_retry_after_header("2.5"), 2.5)
        self.assertIsNone(sa._parse_retry_after_header("not-a-date"))
        self.assertIsNone(sa._parse_retry_after_header(None))
        future = datetime.now(timezone.utc) + timedelta(seconds=5)
        parsed = sa._parse_retry_after_header(format_datetime(future, usegmt=True))
        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, 2.0)
        self.assertLessEqual(parsed, 6.0)

    def test_media_user_agent_contact_and_override_support(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            ua = sa._media_user_agent()
            self.assertIn("source-anything/0.3.0", ua)
            self.assertIn("github.com/spaxe-dev/source-anything", ua)
            self.assertNotIn("Mozilla", ua)
            self.assertNotIn("Chrome", ua)
            self.assertEqual(sa._effective_media_ua(), ua)
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_CONTACT": "ops@example.org"}, clear=True):
            ua = sa._media_user_agent()
            self.assertIn("source-anything/0.3.0", ua)
            self.assertIn("ops@example.org", ua)
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_WEB_UA": "curl/8.5.0"}, clear=True):
            self.assertEqual(sa._media_user_agent(), "curl/8.5.0")
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_UA": "my-agent/1.0 (a@b)"}, clear=True):
            self.assertEqual(sa._media_user_agent(), "my-agent/1.0 (a@b)")


class DirectCapAndDurationTests(DirectDownloadTestCase):
    def test_content_length_over_cap_cleans_existing_part(self) -> None:
        body = MP4_PREFIX + b"\x00" * (1_200_000)

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/big.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        part = self.part_for(url)
        part.write_bytes(body[:100])
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa.download_direct(url, self.out, max_mb=1, backoff=0)
        self.assertFalse(ctx.exception.fallback)
        self.assertIn("max-mb", str(ctx.exception))
        self.assertEqual(self.files(), [])

    def test_streaming_cap_without_content_length_cleans_part(self) -> None:
        body = MP4_PREFIX + b"\x00" * (1_300_000)

        def dispatch(handler, record):
            send_stream_without_length(handler, body)

        server = self.serve(dispatch)
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa.download_direct(server.base + "/chunked.mp4", self.out, max_mb=1, backoff=0)
        self.assertFalse(ctx.exception.fallback)
        self.assertIn("max-mb", str(ctx.exception))
        self.assertEqual(self.files(), [])

    def test_resume_counts_existing_part_against_cap(self) -> None:
        body = MP4_PREFIX + b"\x00" * (1_200_000)

        def dispatch(handler, record):
            send_range_aware(handler, body, record["range"])

        server = self.serve(dispatch)
        url = server.base + "/resumed-big.mp4"
        self.out.mkdir(parents=True, exist_ok=True)
        self.part_for(url).write_bytes(body[:512_000])
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa.download_direct(url, self.out, max_mb=1, backoff=0)
        self.assertIn("max-mb", str(ctx.exception))
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.requests[0]["range"], f"bytes={512_000}-")
        self.assertEqual(self.files(), [])

    def test_max_duration_removes_direct_download(self) -> None:
        body = with_prefix(b"D" * 500)

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        url = server.base + "/long.mp4"
        with mock.patch.object(sa, "_probe_media", return_value={"duration": 120.0}):
            with self.assertRaises(sa.DurationLimitError) as ctx:
                sa.download_direct(url, self.out, max_duration=60, backoff=0)
        self.assertIn("max-duration 60", str(ctx.exception))
        self.assertEqual(self.files(), [])

    def test_max_duration_accepts_short_direct_download(self) -> None:
        body = with_prefix(b"d" * 500)

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        probe = {"duration": 12.5, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        with mock.patch.object(sa, "_probe_media", return_value=probe):
            record = sa.download_direct(server.base + "/short.mp4", self.out, max_duration=60, backoff=0)
        self.assertEqual(record["entry"]["duration"], 12.5)
        self.assertEqual(record["entry"]["editor_ready"], True)

    def test_download_any_enforces_direct_max_duration(self) -> None:
        body = with_prefix(b"A" * 500)

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        with mock.patch.object(sa, "_probe_media", return_value={"duration": 90.0}):
            with mock.patch.object(sa, "find_ytdlp") as finder:
                with self.assertRaises(sa.DurationLimitError):
                    sa.download_any(server.base + "/long.mp4", self.out, max_duration=30, allow_install=False)
                finder.assert_not_called()
        self.assertEqual(self.files(), [])

    def test_duration_unknown_without_ffprobe_is_not_rejected(self) -> None:
        body = with_prefix(b"U" * 500)

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        record = sa.download_direct(server.base + "/unknown.mp4", self.out, max_duration=1, backoff=0)
        self.assertTrue(Path(record["path"]).exists())


class DirectCodecManifestTests(DirectDownloadTestCase):
    def test_non_h264_direct_download_records_codecs_and_warns(self) -> None:
        body = with_prefix(b"W" * 500)
        probe = {
            "duration": 4.0,
            "video_codec": "vp9",
            "audio_codec": "opus",
            "container": "webm",
            "editor_ready": False,
            "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
        }

        def dispatch(handler, record):
            send_bytes(handler, 200, body, "video/webm")

        server = self.serve(dispatch)
        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", return_value=probe), contextlib.redirect_stderr(stderr):
            record = sa.download_direct(server.base + "/clip.webm", self.out, backoff=0)
        entry = record["entry"]
        self.assertEqual(entry["video_codec"], "vp9")
        self.assertEqual(entry["audio_codec"], "opus")
        self.assertEqual(entry["container"], "webm")
        self.assertIs(entry["editor_ready"], False)
        self.assertIn("vp9", entry["codec_note"])
        self.assertIn("warning", stderr.getvalue())
        self.assertIn("vp9", stderr.getvalue())
        manifest_path, credits_path = sa.write_manifest(self.out, [entry])
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        asset = data["assets"][0]
        self.assertEqual(asset["video_codec"], "vp9")
        self.assertEqual(asset["audio_codec"], "opus")
        self.assertEqual(asset["container"], "webm")
        self.assertIs(asset["editor_ready"], False)
        self.assertTrue(credits_path.exists())

    def test_h264_direct_download_has_no_warning(self) -> None:
        body = with_prefix(b"H" * 500)
        probe = {
            "duration": 3.0,
            "video_codec": "h264",
            "audio_codec": "aac",
            "container": "mp4",
            "editor_ready": True,
        }

        def dispatch(handler, record):
            send_bytes(handler, 200, body)

        server = self.serve(dispatch)
        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", return_value=probe), contextlib.redirect_stderr(stderr):
            record = sa.download_direct(server.base + "/clip.mp4", self.out, backoff=0)
        entry = record["entry"]
        self.assertEqual(entry["video_codec"], "h264")
        self.assertEqual(entry["audio_codec"], "aac")
        self.assertEqual(entry["container"], "mp4")
        self.assertIs(entry["editor_ready"], True)
        self.assertNotIn("codec_note", entry)
        self.assertNotIn("warning", stderr.getvalue())

    def test_render_download_markdown_surfaces_codecs_and_warning(self) -> None:
        payload = {
            "out_dir": "/tmp/out",
            "downloads": [
                {
                    "path": "/tmp/out/a.webm",
                    "entry": {
                        "title": "Clip A",
                        "license": "CC BY 4.0",
                        "video_codec": "vp9",
                        "audio_codec": "opus",
                        "container": "webm",
                        "editor_ready": False,
                        "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
                    },
                },
                {
                    "path": "/tmp/out/b.mp4",
                    "entry": {
                        "title": "Clip B",
                        "license": "CC BY 4.0",
                        "video_codec": "h264",
                        "audio_codec": "aac",
                        "container": "mp4",
                        "editor_ready": True,
                    },
                },
            ],
            "errors": [],
        }
        text = sa.render_download_markdown(payload)
        self.assertIn("codecs: vp9/opus/webm", text)
        self.assertIn("warning: not editor-ready H.264/AAC MP4", text)
        self.assertIn("codecs: h264/aac/mp4", text)
        self.assertNotIn("warning: not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm) — codecs: h264", text)


class ProbeTests(unittest.TestCase):
    def _run(self, payload, path="/tmp/clip.mp4", returncode=0, which="/usr/bin/ffprobe"):
        stdout = payload if isinstance(payload, str) else json.dumps(payload)
        completed = sa.subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
        with mock.patch.object(sa.shutil, "which", return_value=which), mock.patch.object(
            sa.subprocess, "run", return_value=completed
        ):
            return sa._probe_media(path)

    def test_probe_parses_h264_aac_mp4_editor_ready(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "disposition": {"attached_pic": 0}},
                {"codec_type": "audio", "codec_name": "aac", "disposition": {"attached_pic": 0}},
            ],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"},
        }
        info = self._run(payload)
        self.assertEqual(info["video_codec"], "h264")
        self.assertEqual(info["audio_codec"], "aac")
        self.assertEqual(info["container"], "mp4")
        self.assertEqual(info["duration"], 12.5)
        self.assertIs(info["editor_ready"], True)
        self.assertNotIn("codec_note", info)

    def test_probe_flags_vp9_opus_webm(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "video", "codec_name": "vp9", "disposition": {"attached_pic": 0}},
                {"codec_type": "audio", "codec_name": "opus", "disposition": {"attached_pic": 0}},
            ],
            "format": {"format_name": "matroska,webm", "duration": "3.25"},
        }
        info = self._run(payload, path="/tmp/clip.webm")
        self.assertEqual(info["video_codec"], "vp9")
        self.assertEqual(info["audio_codec"], "opus")
        self.assertEqual(info["container"], "webm")
        self.assertIs(info["editor_ready"], False)
        self.assertIn("vp9", info["codec_note"])
        self.assertIn("opus", info["codec_note"])
        self.assertIn("webm", info["codec_note"])

    def test_probe_ignores_attached_picture_for_audio_files(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
                {"codec_type": "audio", "codec_name": "aac", "disposition": {"attached_pic": 0}},
            ],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "30"},
        }
        info = self._run(payload, path="/tmp/song.m4a")
        self.assertNotIn("video_codec", info)
        self.assertEqual(info["audio_codec"], "aac")
        self.assertEqual(info["container"], "mp4")
        self.assertIs(info["editor_ready"], True)

    def test_probe_silent_h264_is_not_editor_ready(self) -> None:
        payload = {
            "streams": [{"codec_type": "video", "codec_name": "h264", "disposition": {"attached_pic": 0}}],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "2"},
        }
        info = self._run(payload)
        self.assertEqual(info["video_codec"], "h264")
        self.assertNotIn("audio_codec", info)
        self.assertIs(info["editor_ready"], False)
        self.assertIn("audio=none", info["codec_note"])

    def test_probe_without_ffprobe_or_on_error_returns_empty(self) -> None:
        self.assertEqual(self._run({}, which=None), {})
        self.assertEqual(self._run("{}", returncode=1), {})
        self.assertEqual(self._run("not json"), {})

    def test_probe_ignores_image_files(self) -> None:
        payload = {
            "streams": [{"codec_type": "video", "codec_name": "png", "disposition": {"attached_pic": 0}}],
            "format": {"format_name": "png_pipe", "duration": "0.04"},
        }
        info = self._run(payload, path="/tmp/photo.png")
        self.assertNotIn("container", info)

    def test_editor_ready_fields(self) -> None:
        self.assertEqual(sa._editor_ready_fields(None, None, None), {})
        self.assertTrue(sa._editor_ready_fields("h264", "aac", "mp4")["editor_ready"])
        self.assertNotIn("codec_note", sa._editor_ready_fields("h264", "aac", "mp4"))
        for video, audio, container in (
            ("vp9", "opus", "webm"),
            ("av1", "opus", "mp4"),
            ("h264", "mp3", "mp4"),
            ("h264", None, "mp4"),
            ("h264", "aac", "mov"),
            (None, "mp3", "mp4"),
        ):
            fields = sa._editor_ready_fields(video, audio, container)
            self.assertIs(fields["editor_ready"], False, msg=(video, audio, container))
            self.assertIn("codec_note", fields)
        self.assertTrue(sa._editor_ready_fields(None, "aac", "mp4")["editor_ready"])

    def test_normalize_container(self) -> None:
        self.assertEqual(sa._normalize_container("mov,mp4,m4a,3gp,3g2,mj2", ".mp4"), "mp4")
        self.assertEqual(sa._normalize_container("mov,mp4,m4a,3gp,3g2,mj2", ".mov"), "mov")
        self.assertEqual(sa._normalize_container("matroska,webm", ".webm"), "webm")
        self.assertEqual(sa._normalize_container("matroska,webm", ".mkv"), "matroska")
        self.assertEqual(sa._normalize_container("mpegts", ".ts"), "mpegts")
        self.assertIsNone(sa._normalize_container("", ".mp4"))


FAKE_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if "--version" in sys.argv:
    print("fake-yt-dlp 1.0"); sys.exit(0)
args_file = os.environ.get("FAKE_YTDLP_ARGS")
if args_file:
    Path(args_file).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
mode = os.environ.get("FAKE_YTDLP_MODE", "success")
tmpl = sys.argv[sys.argv.index("-o") + 1]
out = Path(tmpl.split("%(title", 1)[0])
out.mkdir(parents=True, exist_ok=True)
if mode == "duration-filter":
    limit = "?"
    if "--match-filter" in sys.argv:
        limit = sys.argv[sys.argv.index("--match-filter") + 1]
    if "--no-quiet" in sys.argv:
        print(f"[download] Fake Clip does not pass filter ({limit}), skipping ..")
    sys.exit(0)
if mode == "silent-skip":
    sys.exit(0)
if mode == "fail":
    print("[youtube] boom", file=sys.stderr); sys.exit(1)
duration = 120 if mode == "over-duration" else 12.5
info = {"title": "Fake Clip", "license": "Creative Commons Attribution license (reuse allowed)",
        "uploader": "Tester", "channel": "Tester Channel", "id": "abc123", "duration": duration,
        "extractor_key": "Youtube", "webpage_url": "https://example.test/watch?v=abc123"}
ext = "webm" if mode == "webm" else "mp4"
final = out / f"Fake Clip [abc123].{ext}"
final.write_bytes(b"\x00" * (1_500_000 if mode == "big" else 100))
final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
print(str(final))
'''


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class YtdlpExtraTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.fake = self.root / "fake-yt-dlp"
        self.fake.write_text(FAKE_YTDLP, encoding="utf-8")
        self.fake.chmod(0o755)
        self.args_file = self.root / "args.json"
        self._probe = mock.patch.object(sa, "_probe_media", return_value={})
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def _download(self, mode: str = "success", *, ffmpeg="/usr/bin/ffmpeg", **kwargs) -> dict:
        env = {"FAKE_YTDLP_MODE": mode, "FAKE_YTDLP_ARGS": str(self.args_file)}
        with mock.patch.dict(os.environ, env), mock.patch.object(sa, "find_ffmpeg", return_value=ffmpeg), \
                mock.patch.object(sa.shutil, "which", return_value="/usr/bin/ffprobe"):
            return sa.download_via_ytdlp(
                "https://example.test/watch?v=abc123",
                self.out,
                ytdlp=str(self.fake),
                allow_install=False,
                **kwargs,
            )

    def _args(self):
        return json.loads(self.args_file.read_text(encoding="utf-8"))

    def _arg_value(self, flag: str):
        args = self._args()
        return args[args.index(flag) + 1]

    def _files(self):
        return sorted(path.name for path in self.out.iterdir()) if self.out.exists() else []

    def test_format_selector_prefers_h264_aac_then_falls_back(self) -> None:
        selector = sa.ytdlp_format_selector(1080, True)
        self.assertTrue(
            selector.startswith("bv*[height<=1080][vcodec^=avc1][ext=mp4]+ba[acodec^=mp4a][ext=m4a]/")
        )
        parts = selector.split("/")
        self.assertIn("vcodec^=avc1", parts[0])
        self.assertIn("acodec^=mp4a", parts[0])
        self.assertIn("vcodec^=avc1", parts[1])
        self.assertIn("vcodec^=avc1", parts[2])
        self.assertEqual(parts[3], "bv*[height<=1080][ext=mp4]+ba[ext=m4a]")
        self.assertEqual(parts[4], "bv*[height<=1080]+ba")
        self.assertEqual(parts[5], "b[height<=1080]")
        self.assertEqual(parts[6], "b")

    def test_format_selector_without_ffmpeg_is_unchanged_single_file(self) -> None:
        self.assertEqual(
            sa.ytdlp_format_selector(720, False),
            "b[height<=720][ext=mp4]/b[height<=720]/b",
        )
        self.assertTrue(sa.ytdlp_format_selector(10, False).startswith("b[height<=144]"))
        self.assertIn("height<=4320", sa.ytdlp_format_selector(99999, True))

    def test_ffmpeg_download_uses_h264_selector_and_merge_mp4(self) -> None:
        probe = {"duration": 12.5, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        with mock.patch.object(sa, "_probe_media", return_value=probe):
            record = self._download("success", max_height=720)
        self.assertEqual(self._arg_value("-f"), sa.ytdlp_format_selector(720, True))
        self.assertEqual(self._arg_value("--merge-output-format"), "mp4")
        self.assertNotIn("--match-filter", self._args())
        entry = record["entry"]
        self.assertEqual(entry["video_codec"], "h264")
        self.assertEqual(entry["audio_codec"], "aac")
        self.assertEqual(entry["container"], "mp4")
        self.assertIs(entry["editor_ready"], True)
        self.assertEqual(entry["duration"], 12.5)

    def test_without_ffmpeg_keeps_single_file_selector_and_no_merge(self) -> None:
        record = self._download("success", ffmpeg=None, max_height=480)
        self.assertEqual(self._arg_value("-f"), "b[height<=480][ext=mp4]/b[height<=480]/b")
        self.assertNotIn("--merge-output-format", self._args())
        self.assertEqual(record["entry"]["duration"], 12.5)
        self.assertNotIn("video_codec", record["entry"])

    def test_max_duration_adds_match_filter(self) -> None:
        self._download("success", max_duration=30)
        self.assertEqual(self._arg_value("--match-filter"), "duration <=? 30")
        self.assertIn("--no-quiet", self._args())

    def test_silent_filter_skip_still_raises_duration_error(self) -> None:
        # --print implies quiet in yt-dlp; --no-quiet is passed so the skip is
        # visible, but even a silent zero-exit skip with no file is treated as
        # a duration rejection when no --max-mb is set.
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DurationLimitError) as ctx:
                self._download("silent-skip", max_duration=5, ffmpeg=None)
        self.assertIn("max-duration 5", str(ctx.exception))
        self.assertEqual(self._files(), [])

    def test_section_skips_source_duration_filter(self) -> None:
        # A long source can still yield a short --section clip; the clip length is checked instead.
        record = self._download("success", section="00:00:01-00:00:02", max_duration=5)
        args = self._args()
        self.assertNotIn("--match-filter", args)
        self.assertEqual(self._arg_value("--download-sections"), "*00:00:01-00:00:02")
        self.assertTrue(Path(record["path"]).exists())

    def test_match_filter_skip_raises_duration_error_and_cleans(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(sa.DurationLimitError) as ctx:
                self._download("duration-filter", max_duration=5, ffmpeg=None)
        self.assertIn("max-duration 5", str(ctx.exception))
        self.assertEqual(self._files(), [])

    def test_oversized_duration_from_metadata_is_removed(self) -> None:
        with self.assertRaises(sa.DurationLimitError) as ctx:
            self._download("over-duration", max_duration=60, ffmpeg=None)
        self.assertIn("120.0s", str(ctx.exception))
        self.assertIn("max-duration 60", str(ctx.exception))
        self.assertEqual(self._files(), [])

    def test_oversized_duration_from_ffprobe_is_removed(self) -> None:
        probe = {"duration": 90.0, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        with mock.patch.object(sa, "_probe_media", return_value=probe):
            with self.assertRaises(sa.DurationLimitError):
                self._download("success", max_duration=60)
        self.assertEqual(self._files(), [])

    def test_non_h264_download_records_codecs_warns_and_manifests(self) -> None:
        probe = {
            "duration": 12.5,
            "video_codec": "vp9",
            "audio_codec": "opus",
            "container": "webm",
            "editor_ready": False,
            "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
        }
        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", return_value=probe), contextlib.redirect_stderr(stderr):
            record = self._download("webm")
        entry = record["entry"]
        self.assertEqual(entry["file"], "Fake Clip [abc123].webm")
        self.assertEqual(entry["video_codec"], "vp9")
        self.assertEqual(entry["audio_codec"], "opus")
        self.assertEqual(entry["container"], "webm")
        self.assertIs(entry["editor_ready"], False)
        self.assertIn("codec_note", entry)
        self.assertIn("warning", stderr.getvalue())
        self.assertIn("vp9", stderr.getvalue())
        manifest_path, _ = sa.write_manifest(self.out, [entry])
        asset = json.loads(manifest_path.read_text(encoding="utf-8"))["assets"][0]
        self.assertEqual(asset["video_codec"], "vp9")
        self.assertEqual(asset["audio_codec"], "opus")
        self.assertEqual(asset["container"], "webm")
        self.assertIs(asset["editor_ready"], False)

    def test_oversized_ytdlp_file_is_removed_even_if_name_existed(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        existing = self.out / "Fake Clip [abc123].mp4"
        existing.write_bytes(b"old small file")
        with self.assertRaises(sa.DownloadLimitError):
            self._download("big", max_mb=1, ffmpeg=None)
        self.assertEqual(self._files(), [])

    def test_duration_filter_leaves_no_stray_files(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sa.DurationLimitError):
                self._download("duration-filter", max_duration=5, ffmpeg=None)
        self.assertEqual(self._files(), [])

    def test_transcode_flag_converts_non_h264_after_download(self) -> None:
        before = {
            "duration": 12.5,
            "video_codec": "vp9",
            "audio_codec": "opus",
            "container": "webm",
            "editor_ready": False,
            "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
        }
        after = {"duration": 12.5, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        calls = []

        def fake_transcode(path, ffmpeg, **kwargs):
            calls.append((Path(path).name, ffmpeg))
            target = Path(path).with_suffix(".mp4")
            target.write_bytes(b"h264 bytes")
            Path(path).unlink()
            return target

        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", side_effect=[before, after, after]), \
                mock.patch.object(sa, "_transcode_to_h264", side_effect=fake_transcode), \
                contextlib.redirect_stderr(stderr):
            record = self._download("webm", transcode="h264")
        self.assertEqual(calls, [("Fake Clip [abc123].webm", "/usr/bin/ffmpeg")])
        entry = record["entry"]
        self.assertEqual(entry["file"], "Fake Clip [abc123].mp4")
        self.assertEqual(entry["video_codec"], "h264")
        self.assertIs(entry["editor_ready"], True)
        self.assertEqual(entry["transcode"], "h264")
        self.assertEqual(entry["transcode_source"]["video_codec"], "vp9")
        self.assertNotIn("codec_note", entry)
        self.assertNotIn("warning", stderr.getvalue())
        self.assertEqual(self._files(), ["Fake Clip [abc123].mp4"])

    def test_transcode_failure_keeps_original_and_records_error(self) -> None:
        before = {
            "duration": 12.5,
            "video_codec": "vp9",
            "audio_codec": "opus",
            "container": "webm",
            "editor_ready": False,
            "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
        }
        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", return_value=before), \
                mock.patch.object(sa, "_transcode_to_h264", side_effect=RuntimeError("no libx264")), \
                contextlib.redirect_stderr(stderr):
            record = self._download("webm", transcode="h264")
        entry = record["entry"]
        self.assertEqual(entry["file"], "Fake Clip [abc123].webm")
        self.assertEqual(entry["video_codec"], "vp9")
        self.assertIn("transcode_failed", entry)
        self.assertIn("no libx264", entry["transcode_failed"])
        self.assertIn("warning", stderr.getvalue())
        self.assertEqual(self._files(), ["Fake Clip [abc123].webm"])

    def test_transcode_skipped_when_already_editor_ready(self) -> None:
        probe = {"duration": 12.5, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        with mock.patch.object(sa, "_probe_media", return_value=probe), mock.patch.object(
            sa, "_transcode_to_h264"
        ) as transcode:
            record = self._download("success", transcode="h264")
        transcode.assert_not_called()
        self.assertNotIn("transcode", record["entry"])
        self.assertNotIn("transcode_failed", record["entry"])

    def test_transcode_without_ffmpeg_or_ffprobe_fails_before_download(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            self._download("success", ffmpeg=None, transcode="h264")
        self.assertIn("ffmpeg and ffprobe", str(ctx.exception))
        self.assertFalse(self.args_file.exists())
        self.assertEqual(self._files(), [])

    def test_codec_fields_present_for_ffprobe_ready_file(self) -> None:
        probe = {"duration": 12.5, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}
        stderr = io.StringIO()
        with mock.patch.object(sa, "_probe_media", return_value=probe), contextlib.redirect_stderr(stderr):
            record = self._download("success")
        entry = record["entry"]
        self.assertEqual(entry["video_codec"], "h264")
        self.assertEqual(entry["audio_codec"], "aac")
        self.assertEqual(entry["container"], "mp4")
        self.assertIs(entry["editor_ready"], True)
        self.assertNotIn("codec_note", entry)
        self.assertNotIn("warning", stderr.getvalue())


class DirectTranscodeTests(DirectDownloadTestCase):
    def test_direct_download_transcodes_non_h264_webm(self) -> None:
        body = with_prefix(b"T" * 500)
        before = {
            "duration": 4.0,
            "video_codec": "vp9",
            "audio_codec": "opus",
            "container": "webm",
            "editor_ready": False,
            "codec_note": "not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)",
        }
        after = {"duration": 4.0, "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}

        def dispatch(handler, record):
            send_bytes(handler, 200, body, "video/webm")

        def fake_transcode(path, ffmpeg, **kwargs):
            target = Path(path).with_suffix(".mp4")
            target.write_bytes(b"transcoded h264")
            Path(path).unlink()
            return target

        server = self.serve(dispatch)
        stderr = io.StringIO()
        with mock.patch.object(sa.shutil, "which", return_value="/usr/bin/ffprobe"), mock.patch.object(
            sa, "find_ffmpeg", return_value="/usr/bin/ffmpeg"
        ), mock.patch.object(sa, "_probe_media", side_effect=[before, after]), mock.patch.object(
            sa, "_transcode_to_h264", side_effect=fake_transcode
        ), contextlib.redirect_stderr(stderr):
            record = sa.download_direct(server.base + "/clip.webm", self.out, backoff=0, transcode="h264")
        entry = record["entry"]
        self.assertEqual(entry["file"], Path(record["path"]).name)
        self.assertTrue(entry["file"].endswith(".mp4"))
        self.assertEqual(entry["video_codec"], "h264")
        self.assertEqual(entry["audio_codec"], "aac")
        self.assertIs(entry["editor_ready"], True)
        self.assertEqual(entry["transcode"], "h264")
        self.assertEqual(entry["transcode_source"]["video_codec"], "vp9")
        self.assertEqual(entry["bytes"], len(b"transcoded h264"))
        self.assertNotIn("warning", stderr.getvalue())
        self.assertEqual(self.files(), [entry["file"]])

    def test_direct_transcode_without_tools_fails_before_request(self) -> None:
        def dispatch(handler, record):
            send_bytes(handler, 200, b"unused")

        server = self.serve(dispatch)
        with mock.patch.object(sa, "find_ffmpeg", return_value=None):
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(server.base + "/clip.webm", self.out, transcode="h264")
        self.assertIn("ffmpeg and ffprobe", str(ctx.exception))
        self.assertEqual(len(server.requests), 0)
        self.assertEqual(self.files(), [])


FAKE_FFMPEG = r'''#!/usr/bin/env python3
import os, sys
from pathlib import Path
out = Path(sys.argv[-1])
if os.environ.get("FAKE_FFMPEG_FAIL") == "1":
    print("boom", file=sys.stderr)
    sys.exit(3)
out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"transcoded" * 10)
'''


@unittest.skipIf(os.name == "nt", "fake ffmpeg script uses a POSIX shebang")
class TranscodeHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fake = self.root / "fake-ffmpeg"
        self.fake.write_text(FAKE_FFMPEG, encoding="utf-8")
        self.fake.chmod(0o755)
        self.ready = {"video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": True}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_transcode_webm_to_mp4_replaces_original(self) -> None:
        src = self.root / "clip.webm"
        src.write_bytes(b"vp9 opus")
        with mock.patch.object(sa, "_probe_media", return_value=self.ready), mock.patch.object(
            sa.subprocess, "run", wraps=sa.subprocess.run
        ) as runner:
            out = sa._transcode_to_h264(src, str(self.fake))
        self.assertEqual(out, self.root / "clip.mp4")
        self.assertTrue(out.exists())
        self.assertFalse(src.exists())
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["clip.mp4", "fake-ffmpeg"])
        command = runner.call_args.args[0]
        for token in ("-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart"):
            self.assertIn(token, command)
        self.assertEqual(command[command.index("-c:v") + 1], "libx264")
        self.assertEqual(command[command.index("-c:a") + 1], "aac")

    def test_transcode_mp4_replaces_in_place(self) -> None:
        src = self.root / "clip.mp4"
        src.write_bytes(b"vp9 in mp4")
        with mock.patch.object(sa, "_probe_media", return_value=self.ready):
            out = sa._transcode_to_h264(src, str(self.fake))
        self.assertEqual(out, src)
        self.assertTrue(src.exists())
        self.assertTrue(src.read_bytes().startswith(b"\x00\x00\x00\x18ftypmp42"))
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["clip.mp4", "fake-ffmpeg"])

    def test_transcode_ffmpeg_failure_keeps_original_and_cleans_tmp(self) -> None:
        src = self.root / "clip.webm"
        src.write_bytes(b"vp9 opus")
        with mock.patch.dict(os.environ, {"FAKE_FFMPEG_FAIL": "1"}):
            with self.assertRaises(RuntimeError) as ctx:
                sa._transcode_to_h264(src, str(self.fake))
        self.assertIn("ffmpeg transcode failed", str(ctx.exception))
        self.assertEqual(src.read_bytes(), b"vp9 opus")
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["clip.webm", "fake-ffmpeg"])

    def test_transcode_output_verification_failure_keeps_original(self) -> None:
        src = self.root / "clip.webm"
        src.write_bytes(b"vp9 opus")
        bad = {"video_codec": "vp9", "audio_codec": "opus", "container": "mp4", "editor_ready": False,
               "codec_note": "not editor-ready"}
        with mock.patch.object(sa, "_probe_media", return_value=bad):
            with self.assertRaises(RuntimeError) as ctx:
                sa._transcode_to_h264(src, str(self.fake))
        self.assertIn("did not verify", str(ctx.exception))
        self.assertEqual(src.read_bytes(), b"vp9 opus")
        self.assertFalse((self.root / "clip.mp4").exists())
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["clip.webm", "fake-ffmpeg"])

    def test_transcode_accepts_silent_h264_output(self) -> None:
        src = self.root / "silent.webm"
        src.write_bytes(b"vp9 only")
        silent = {"video_codec": "h264", "container": "mp4", "editor_ready": False,
                  "codec_note": "not editor-ready H.264/AAC MP4 (video=h264, audio=none, container=mp4)"}
        with mock.patch.object(sa, "_probe_media", return_value=silent):
            out = sa._transcode_to_h264(src, str(self.fake))
        self.assertEqual(out, self.root / "silent.mp4")
        self.assertTrue(out.exists())


class CliAndPlumbingTests(unittest.TestCase):
    def test_parser_download_flags(self) -> None:
        parser = sa.build_parser()
        args = parser.parse_args(
            [
                "download",
                "https://example.test/a.mp4",
                "--max-duration",
                "45",
                "--max-mb",
                "7",
                "--max-height",
                "720",
                "--transcode",
                "h264",
            ]
        )
        self.assertEqual(args.max_duration, 45)
        self.assertEqual(args.max_mb, 7)
        self.assertEqual(args.max_height, 720)
        self.assertEqual(args.transcode, "h264")
        defaults = parser.parse_args(["download", "https://example.test/a.mp4"])
        self.assertEqual(defaults.max_duration, 0)
        self.assertEqual(defaults.max_mb, 0)
        self.assertIsNone(defaults.transcode)

    def test_parser_find_accepts_transcode(self) -> None:
        parser = sa.build_parser()
        args = parser.parse_args(["find", "Apollo 11", "--transcode", "h264"])
        self.assertEqual(args.transcode, "h264")
        self.assertEqual(args.max_duration, 1800)
        self.assertIsNone(parser.parse_args(["find", "Apollo 11"]).transcode)

    def test_cmd_download_forwards_new_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out"
            fake_record = {
                "entry": {
                    "file": "x.mp4",
                    "title": "X",
                    "license": sa.NO_LICENSE,
                    "method": "direct",
                    "source_url": "https://example.test/x.mp4",
                    "downloaded_at": "now",
                },
                "path": str(target / "x.mp4"),
            }
            args = argparse.Namespace(
                out=str(target),
                urls=["https://example.test/x.mp4"],
                embedded=False,
                section=None,
                max_height=1080,
                max_mb=0,
                max_duration=42,
                limit=1,
                no_install=True,
                json=True,
                transcode="h264",
            )
            with mock.patch.object(sa, "download_any", return_value=[fake_record]) as downloader, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sa.cmd_download(args)
            self.assertEqual(code, 0)
            kwargs = downloader.call_args.kwargs
            self.assertEqual(kwargs["max_duration"], 42)
            self.assertEqual(kwargs["transcode"], "h264")

    def test_cmd_download_tolerates_legacy_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out"
            fake_record = {
                "entry": {
                    "file": "x.mp4",
                    "title": "X",
                    "license": sa.NO_LICENSE,
                    "method": "direct",
                    "source_url": "https://example.test/x.mp4",
                    "downloaded_at": "now",
                },
                "path": str(target / "x.mp4"),
            }
            args = argparse.Namespace(
                out=str(target),
                urls=["https://example.test/x.mp4"],
                embedded=False,
                section=None,
                max_height=360,
                max_mb=0,
                limit=1,
                no_install=True,
                json=True,
            )
            with mock.patch.object(sa, "download_any", return_value=[fake_record]) as downloader, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = sa.cmd_download(args)
            self.assertEqual(code, 0)
            kwargs = downloader.call_args.kwargs
            self.assertEqual(kwargs["max_duration"], 0)
            self.assertIsNone(kwargs["transcode"])

    def test_download_any_forwards_duration_and_transcode_to_direct(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sa, "download_direct", return_value={"entry": {}, "path": "/x"}) as direct:
                sa.download_any(
                    "https://example.test/a.mp4",
                    tmp,
                    max_mb=5,
                    max_duration=11,
                    transcode="h264",
                    allow_install=False,
                )
            kwargs = direct.call_args.kwargs
            self.assertEqual(kwargs["max_mb"], 5)
            self.assertEqual(kwargs["max_duration"], 11)
            self.assertEqual(kwargs["transcode"], "h264")

    def test_download_any_propagates_duration_limit_without_ytdlp_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                sa, "download_direct", side_effect=sa.DurationLimitError("too long")
            ), mock.patch.object(sa, "find_ytdlp") as finder:
                with self.assertRaises(sa.DurationLimitError):
                    sa.download_any("https://example.test/a.mp4", tmp, max_duration=5, allow_install=True)
                finder.assert_not_called()


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for hardened embed extraction and optional browser render backends.

Standard library only. Playwright and Obscura are never required and never
invoked for real here: adapter behaviour is exercised with mocks.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import browser_fetch  # noqa: E402
import embed  # noqa: E402
import sa  # noqa: E402

CANDIDATE_KEYS = {"url", "kind", "source", "priority", "extension"}


@contextlib.contextmanager
def clean_backend_env(**updates: str):
    env = dict(os.environ)
    for key in (
        browser_fetch.RENDER_BACKEND_ENV,
        browser_fetch.BROWSER_PATH_ENV,
        browser_fetch.OBSCURA_BIN_ENV,
        browser_fetch.OBSCURA_PATH_ENV,
    ):
        env.pop(key, None)
    env.update(updates)
    with mock.patch.dict(os.environ, env, clear=True):
        yield


def extract(html: str, base: str = "https://example.org/watch/page") -> dict:
    return embed.extract_embedded(html, base)


def urls(result: dict, kind: Optional[str] = None) -> list[str]:
    return [
        item["url"]
        for item in result["candidates"]
        if kind is None or item["kind"] == kind
    ]


class StaticPlayerFixtureTests(unittest.TestCase):
    """Static extraction of common player configs without a browser."""

    def test_jwplayer_setup_nested_playlist_sources(self) -> None:
        html = """
        <script>
          jwplayer("player").setup({
            playlist: [{
              title: "Launch keynote",
              image: "https://cdn.example.org/thumbs/poster.jpg",
              sources: [
                { file: "https://cdn.example.org/videos/launch-720.mp4", label: "720p", type: "video/mp4" },
                { file: "\\/media\\/launch-1080.mp4", label: "1080p", type: "video/mp4" },
                { file: "/stream/master.m3u8", type: "application/x-mpegURL" },
                { file: "/audio/only.mp4", type: "audio/mp4" }
              ]
            }]
          });
        </script>
        """
        result = extract(html)
        self.assertFalse(result["needs_render"])
        direct = urls(result, "direct")
        self.assertEqual(
            direct,
            [
                "https://cdn.example.org/videos/launch-720.mp4",
                "https://example.org/media/launch-1080.mp4",
            ],
        )
        streams = urls(result, "stream")
        self.assertEqual(streams, ["https://example.org/stream/master.m3u8"])
        self.assertNotIn("https://example.org/audio/only.mp4", urls(result))
        by_url = {item["url"]: item for item in result["candidates"]}
        self.assertEqual(by_url["https://cdn.example.org/videos/launch-720.mp4"]["source"], "jwplayer:file")

    def test_videojs_data_setup_and_script_call(self) -> None:
        html = """
        <video-js id="vid" data-setup='{"controls": true, "sources": [
          {"src": "https://cdn.example.org/vjs/clip.mp4", "type": "video/mp4"},
          {"src": "vjs/relative.webm", "type": "video/webm"}
        ]}'>
          <source src="https://cdn.example.org/vjs/fallback.webm" type="video/webm">
        </video-js>
        <script>
          videojs("vid2", {sources: [{src: "/vjs/from-call.mp4", type: "video/mp4"}]});
          videojs("vid3").src("https://cdn.example.org/vjs/src-method.mp4");
        </script>
        """
        result = extract(html)
        direct = urls(result, "direct")
        self.assertIn("https://cdn.example.org/vjs/clip.mp4", direct)
        self.assertIn("https://example.org/watch/vjs/relative.webm", direct)
        self.assertIn("https://cdn.example.org/vjs/fallback.webm", direct)
        self.assertIn("https://example.org/vjs/from-call.mp4", direct)
        self.assertIn("https://cdn.example.org/vjs/src-method.mp4", direct)
        by_url = {item["url"]: item for item in result["candidates"]}
        self.assertEqual(by_url["https://cdn.example.org/vjs/clip.mp4"]["source"], "data-setup:src")
        self.assertEqual(by_url["https://example.org/vjs/from-call.mp4"]["source"], "video.js:src")
        self.assertEqual(by_url["https://cdn.example.org/vjs/src-method.mp4"]["source"], "video.js:src")

    def test_videojs_html_escaped_data_setup(self) -> None:
        html = (
            '<video-js data-setup="{&quot;sources&quot;:[{&quot;src&quot;:&quot;/v/escaped.mp4&quot;,'
            '&quot;type&quot;:&quot;video/mp4&quot;}]}"></video-js>'
        )
        self.assertEqual(urls(extract(html), "direct"), ["https://example.org/v/escaped.mp4"])

    def test_brightcove_metadata_builds_known_player_iframe(self) -> None:
        html = """
        <video-js data-video-id="6123456789001" data-account="1752604059001"
                  data-player="default" data-embed="default" class="video-js"></video-js>
        <script src="https://players.brightcove.net/1752604059001/default_default/index.min.js"
                data-video-id="6123456789001" data-account="1752604059001"
                data-player="default" data-embed="default"></script>
        """
        result = extract(html)
        iframes = urls(result, "iframe")
        expected = (
            "https://players.brightcove.net/1752604059001/default_default/"
            "index.html?videoId=6123456789001"
        )
        self.assertEqual(iframes, [expected])
        candidate = result["candidates"][0]
        self.assertEqual(candidate["source"], "brightcove metadata")
        self.assertTrue(embed.is_known_player(candidate["url"]))
        self.assertFalse(result["needs_render"])
        self.assertEqual(set(candidate), CANDIDATE_KEYS)

    def test_lazy_data_src_and_data_video_attributes(self) -> None:
        html = """
        <video data-src="/lazy/clip.mp4" data-video-src="https://cdn.example.org/lazy/clip2.mp4"></video>
        <div class="player" data-video="https://cdn.example.org/lazy/embed.mp4"></div>
        <div class="player" data-video='{"file": "/lazy/json-clip.mp4"}'></div>
        <source data-src="https://cdn.example.org/v/clip-720.mp4">
        """
        result = extract(html)
        direct = urls(result, "direct")
        self.assertEqual(
            direct,
            [
                "https://example.org/lazy/clip.mp4",
                "https://cdn.example.org/lazy/clip2.mp4",
                "https://cdn.example.org/v/clip-720.mp4",
                "https://example.org/lazy/json-clip.mp4",
                "https://cdn.example.org/lazy/embed.mp4",
            ],
        )
        self.assertIn("<video data-src>", [c["source"] for c in result["candidates"]])
        self.assertIn("<div data-video>", [c["source"] for c in result["candidates"]])

    def test_source_srcset_resolution_and_audio_picture_filtering(self) -> None:
        html = """
        <video>
          <source srcset="/v/clip-720.mp4 720w, /v/clip-1080.mp4 1080w" type="video/mp4">
          <source src="/v/audio.mp4" type="audio/mp4">
          <source src="/v/movie.ogg" type="video/ogg">
        </video>
        <audio><source src="/v/sound.mp4" type="video/mp4"></audio>
        <picture><source srcset="/img/picture.mp4 1x"></picture>
        """
        result = extract(html)
        self.assertEqual(
            urls(result, "direct"),
            ["https://example.org/v/clip-1080.mp4", "https://example.org/v/clip-720.mp4"],
        )

    def test_nested_json_config_with_escaped_urls(self) -> None:
        html = r"""
        <script id="__NEXT_DATA__" type="application/json">
        {"props":{"pageProps":{"player":{"title":"Feature film","sources":[
          {"src":"https:\/\/cdn.example.org\/nested\/main.mp4?t=1\u0026u=2","type":"video/mp4"}
        ],"thumbnail":{"src":"https://cdn.example.org/thumbs/x.mp4"}},"tracking":{"beacon":"https://www.google-analytics.com/collect.mp4"}}}}
        </script>
        <script>
          window.__INITIAL_STATE__ = {"video": {"url": "https://cdn.example.org/state/main.webm",
            "poster": "https://cdn.example.org/state/poster.mp4"},
            "other": [{"hls": "//cdn.example.org/state/master.m3u8"}]};
        </script>
        """
        result = extract(html)
        self.assertEqual(
            urls(result, "direct"),
            [
                "https://cdn.example.org/nested/main.mp4?t=1&u=2",
                "https://cdn.example.org/state/main.webm",
            ],
        )
        self.assertEqual(urls(result, "stream"), ["https://cdn.example.org/state/master.m3u8"])
        all_urls = urls(result)
        self.assertNotIn("https://cdn.example.org/thumbs/x.mp4", all_urls)
        self.assertNotIn("https://cdn.example.org/state/poster.mp4", all_urls)
        self.assertFalse(any("google-analytics" in item for item in all_urls))

    def test_trackers_favicons_thumbnails_and_audio_are_filtered(self) -> None:
        html = """
        <video src="https://cdn.example.org/thumbs/clip.mp4"></video>
        <video src="https://cdn.example.org/media/poster-frame.mp4"></video>
        <video src="https://cdn.example.org/tracking/pixel.mp4"></video>
        <meta property="og:video" content="https://ads.example.net/vast/ad.mp4">
        <script src="https://www.google-analytics.com/collect?v=1&u=/x.mp4"></script>
        <link rel="icon" href="/favicon.webm">
        <video src="/favicon.webm"></video>
        <video src="/audio-track.mp4" type="audio/mp4"></video>
        <a href="https://cdn.example.org/v/real.mp4">real</a>
        """
        result = extract(html)
        self.assertEqual(urls(result), ["https://cdn.example.org/v/real.mp4"])

    def test_escaped_relative_and_protocol_relative_urls(self) -> None:
        html = r"""
        <div data-video="https:\/\/cdn.example.org\/v\/lazy.mp4?x=1\u0026y=2"></div>
        <script>var cfg = {"file":"..\/media\/rel.mp4?a=1&amp;b=2"};</script>
        <video src="//cdn.example.org/proto.webm"></video>
        <a href="relative/path/clip.mov">x</a>
        """
        result = extract(html)
        self.assertEqual(
            urls(result, "direct"),
            [
                "https://cdn.example.org/proto.webm",
                "https://cdn.example.org/v/lazy.mp4?x=1&y=2",
                "https://example.org/media/rel.mp4?a=1&b=2",
                "https://example.org/watch/relative/path/clip.mov",
            ],
        )

    def test_blob_media_marks_page_as_needing_render(self) -> None:
        html = '<video src="blob:https://example.org/abc-123"></video>'
        result = extract(html)
        self.assertTrue(result["needs_render"])
        self.assertTrue(result["render_reasons"])
        self.assertEqual([item["kind"] for item in result["candidates"]], ["render"])
        candidate = result["candidates"][0]
        self.assertEqual(candidate["url"], "https://example.org/watch/page")
        self.assertEqual(set(candidate), CANDIDATE_KEYS)
        self.assertIn("blob:", candidate["source"])
        self.assertFalse(any(item["url"].startswith("blob:") for item in result["candidates"]))

    def test_mse_script_with_empty_video_marks_render(self) -> None:
        html = """
        <video id="player" controls></video>
        <script>
          const ms = new MediaSource();
          const url = URL.createObjectURL(ms);
          document.getElementById("player").src = url;
        </script>
        """
        result = extract(html)
        self.assertTrue(result["needs_render"])
        self.assertTrue(any("MediaSource" in reason for reason in result["render_reasons"]))
        self.assertEqual([item["kind"] for item in result["candidates"]], ["render"])
        self.assertEqual(result["candidates"][0]["url"], "https://example.org/watch/page")

    def test_blob_in_player_config_marks_render(self) -> None:
        html = '<script>jwplayer("v").setup({"sources":[{"file":"blob:https://example.org/xyz"}]});</script>'
        result = extract(html)
        self.assertTrue(result["needs_render"])
        self.assertEqual([item["kind"] for item in result["candidates"]], ["render"])

    def test_page_with_static_media_keeps_static_candidates_and_flag(self) -> None:
        html = """
        <video src="https://cdn.example.org/main.mp4"></video>
        <script>const ms = new MediaSource();</script>
        """
        result = extract(html)
        self.assertTrue(result["needs_render"])  # signals a JS player is present
        directs = urls(result, "direct")
        self.assertEqual(directs, ["https://cdn.example.org/main.mp4"])
        self.assertFalse(any(item["kind"] == "render" for item in result["candidates"]))

    def test_trailer_deprioritized_when_better_candidate_exists(self) -> None:
        html = """
        <meta property="og:video" content="https://cdn.example.org/media/official-trailer.mp4">
        <video src="https://cdn.example.org/media/full-keynote.mp4" title="Full keynote"></video>
        <a href="https://cdn.example.org/downloads/b-roll.mp4">b-roll</a>
        """
        result = extract(html)
        directs = urls(result, "direct")
        self.assertEqual(directs[0], "https://cdn.example.org/media/full-keynote.mp4")
        self.assertIn("https://cdn.example.org/media/official-trailer.mp4", directs)
        by_url = {item["url"]: item for item in result["candidates"]}
        self.assertLess(
            by_url["https://cdn.example.org/media/full-keynote.mp4"]["priority"],
            by_url["https://cdn.example.org/media/official-trailer.mp4"]["priority"],
        )

    def test_trailer_title_attribute_is_deprioritized(self) -> None:
        html = """
        <video src="https://cdn.example.org/v/teaser.mp4" title="Official Teaser"></video>
        <video src="https://cdn.example.org/v/feature.mp4" title="Feature presentation"></video>
        """
        result = extract(html)
        self.assertEqual(urls(result, "direct")[0], "https://cdn.example.org/v/feature.mp4")

    def test_only_trailer_candidates_keep_original_order(self) -> None:
        html = """
        <meta property="og:video" content="https://cdn.example.org/media/official-trailer.mp4">
        <a href="https://cdn.example.org/downloads/teaser-clip.mp4">teaser</a>
        """
        result = extract(html)
        directs = urls(result, "direct")
        self.assertEqual(directs[0], "https://cdn.example.org/media/official-trailer.mp4")

    def test_explicit_media_outranks_weak_inline_matches(self) -> None:
        html = """
        <meta property="og:video" content="https://cdn.example.org/og.mp4">
        <script type="application/ld+json">
        {"@type":"VideoObject","name":"Main","contentUrl":"https://cdn.example.org/ld.mp4"}
        </script>
        <video src="https://cdn.example.org/tag.mp4"></video>
        <script>var weak = "https://cdn.example.org/inline.mp4";</script>
        <a href="https://cdn.example.org/link.mp4">download</a>
        """
        result = extract(html)
        self.assertEqual(
            urls(result, "direct"),
            [
                "https://cdn.example.org/og.mp4",
                "https://cdn.example.org/ld.mp4",
                "https://cdn.example.org/tag.mp4",
                "https://cdn.example.org/inline.mp4",
                "https://cdn.example.org/link.mp4",
            ],
        )

    def test_all_static_candidates_keep_stable_shape(self) -> None:
        html = """
        <meta property="og:video" content="https://cdn.example.org/og.mp4">
        <iframe src="https://www.youtube.com/embed/abc"></iframe>
        <a href="/v/link.mp4">x</a>
        """
        result = extract(html)
        self.assertIn("needs_render", result)
        self.assertIn("render_reasons", result)
        for candidate in result["candidates"]:
            self.assertEqual(set(candidate), CANDIDATE_KEYS)
            self.assertIn(candidate["kind"], ("direct", "stream", "iframe", "render"))


class NetworkCandidateTests(unittest.TestCase):
    """Classification of mocked network response metadata captured by Playwright."""

    def test_accepts_video_manifests_and_extensionless_media(self) -> None:
        records = [
            {
                "url": "https://cdn.example.org/play?id=1",
                "status": 206,
                "content_type": "video/mp4",
                "content_length": "65536",
                "content_range": "bytes 0-65535/5000000",
                "resource_type": "media",
            },
            {
                "url": "https://cdn.example.org/live/master.m3u8",
                "status": 200,
                "content_type": "application/vnd.apple.mpegurl",
                "content_length": "320",
                "content_range": "",
                "resource_type": "xhr",
            },
            {
                "url": "https://cdn.example.org/dash/manifest.mpd",
                "status": 200,
                "content_type": "application/dash+xml",
                "content_length": "1200",
                "resource_type": "xhr",
            },
            {
                "url": "https://cdn.example.org/v/clip.webm",
                "status": 200,
                "content_type": "video/webm",
                "content_length": "2500000",
                "resource_type": "media",
            },
            {
                "url": "https://cdn.example.org/live/index.m3u8",
                "status": 200,
                "content_type": "text/plain",
                "content_length": "300",
                "resource_type": "xhr",
            },
        ]
        candidates = browser_fetch.build_network_candidates(records, "https://example.org/watch")
        by_url = {item["url"]: item for item in candidates}
        self.assertEqual(set(by_url["https://cdn.example.org/play?id=1"]), CANDIDATE_KEYS)
        self.assertEqual(by_url["https://cdn.example.org/play?id=1"]["kind"], "direct")
        self.assertEqual(by_url["https://cdn.example.org/play?id=1"]["extension"], ".mp4")
        self.assertEqual(by_url["https://cdn.example.org/live/master.m3u8"]["kind"], "stream")
        self.assertEqual(by_url["https://cdn.example.org/dash/manifest.mpd"]["kind"], "stream")
        self.assertEqual(by_url["https://cdn.example.org/v/clip.webm"]["kind"], "direct")
        self.assertEqual(by_url["https://cdn.example.org/live/index.m3u8"]["kind"], "stream")
        self.assertTrue(by_url["https://cdn.example.org/play?id=1"]["source"].startswith("network:"))
        self.assertLessEqual(len(candidates), browser_fetch.MAX_NETWORK_CANDIDATES)

    def test_skips_tiny_trackers_thumbnails_audio_images_segments_and_errors(self) -> None:
        records = [
            {   # tiny progressive file -> tracker/pixel-sized
                "url": "https://cdn.example.org/v/tiny.mp4",
                "status": 200,
                "content_type": "video/mp4",
                "content_length": "1500",
            },
            {   # tiny partial init segment (total size is known and huge) is fine
                "url": "https://cdn.example.org/v/play?id=2",
                "status": 206,
                "content_type": "video/mp4",
                "content_length": "1500",
                "content_range": "bytes 0-1499/2500000",
            },
            {
                "url": "https://www.google-analytics.com/collect.mp4",
                "status": 200,
                "content_type": "video/mp4",
                "content_length": "500000",
            },
            {
                "url": "https://cdn.example.org/thumbs/clip.mp4",
                "status": 200,
                "content_type": "video/mp4",
                "content_length": "500000",
            },
            {
                "url": "https://cdn.example.org/audio/movie.mp4",
                "status": 200,
                "content_type": "audio/mp4",
                "content_length": "500000",
            },
            {
                "url": "https://cdn.example.org/img/poster.mp4",
                "status": 200,
                "content_type": "image/jpeg",
                "content_length": "500000",
            },
            {
                "url": "https://cdn.example.org/fake.mp4",
                "status": 200,
                "content_type": "text/html",
                "content_length": "500000",
            },
            {   # error status
                "url": "https://cdn.example.org/missing.mp4",
                "status": 404,
                "content_type": "video/mp4",
                "content_length": "500000",
            },
            {   # HLS segment, not a candidate itself
                "url": "https://cdn.example.org/live/seg-1.ts",
                "status": 200,
                "content_type": "video/mp2t",
                "content_length": "500000",
            },
            {
                "url": "https://cdn.example.org/live/seg-2.m4s",
                "status": 200,
                "content_type": "video/iso.segment",
                "content_length": "500000",
            },
            {   # ads segment path
                "url": "https://cdn.example.org/ads/preroll.mp4",
                "status": 200,
                "content_type": "video/mp4",
                "content_length": "500000",
            },
            {   # valid HLS manifest is tiny but must be kept
                "url": "https://cdn.example.org/live/prog_index.m3u8",
                "status": 200,
                "content_type": "application/x-mpegURL",
                "content_length": "180",
            },
        ]
        candidates = browser_fetch.build_network_candidates(records, "https://example.org/watch")
        self.assertEqual(
            [item["url"] for item in candidates],
            [
                "https://cdn.example.org/v/play?id=2",
                "https://cdn.example.org/live/prog_index.m3u8",
            ],
        )


class _FakeResponse:
    def __init__(self, url: str, status: int = 200, headers: Optional[dict] = None, resource_type: str = "media"):
        self.url = url
        self.status = status
        self.headers = headers or {}
        self.request = types.SimpleNamespace(resource_type=resource_type)


class _FakePage:
    def __init__(
        self,
        *,
        content: str = "",
        dom: Optional[dict] = None,
        final_url: str = "https://example.test/final",
        responses: Optional[list] = None,
        goto_error: Optional[Exception] = None,
        content_error: Optional[Exception] = None,
        evaluate_error: Optional[Exception] = None,
    ):
        self._content = content
        self._dom = dom if dom is not None else {}
        self._final_url = final_url
        self._responses = responses or []
        self._goto_error = goto_error
        self._content_error = content_error
        self._evaluate_error = evaluate_error
        self.url = "about:blank"
        self.handlers: dict[str, list] = {}
        self.goto_calls: list[tuple] = []
        self.evaluated: list[str] = []

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append((url, wait_until, timeout))
        if self._goto_error is not None:
            raise self._goto_error
        self.url = self._final_url
        for response in self._responses:
            for handler in self.handlers.get("response", []):
                handler(response)

    def wait_for_load_state(self, *args, **kwargs) -> None:
        return None

    def wait_for_selector(self, *args, **kwargs) -> None:
        return None

    def wait_for_timeout(self, ms: int) -> None:
        return None

    def content(self) -> str:
        if self._content_error is not None:
            raise self._content_error
        return self._content

    def evaluate(self, script: str):
        self.evaluated.append(script)
        if self._evaluate_error is not None:
            raise self._evaluate_error
        return self._dom


class _FakeContext:
    def __init__(self, page: _FakePage):
        self.page = page
        self.closed = False

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, page: _FakePage):
        self.page = page
        self.context: Optional[_FakeContext] = None
        self.closed = False

    def new_context(self) -> _FakeContext:
        self.context = _FakeContext(self.page)
        return self.context

    def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    def __init__(self, page: _FakePage, launch_error: Optional[Exception] = None):
        self.page = page
        self.launch_error = launch_error
        self.launch_kwargs: dict = {}
        self.browser: Optional[_FakeBrowser] = None
        self.chromium = types.SimpleNamespace(launch=self._launch)

    def _launch(self, **kwargs):
        self.launch_kwargs = kwargs
        if self.launch_error is not None:
            raise self.launch_error
        self.browser = _FakeBrowser(self.page)
        return self.browser


class _FakePlaywrightCM:
    """Mimics sync_playwright() returning a context manager."""

    def __init__(self, page: _FakePage, launch_error: Optional[Exception] = None):
        self.pw = _FakePlaywright(page, launch_error)
        self.entered = False
        self.exited = False

    def __call__(self):
        return self

    def __enter__(self):
        self.entered = True
        return self.pw

    def __exit__(self, *exc_info):
        self.exited = True
        return False


class BrowserFetchMockTests(unittest.TestCase):
    """Mocked Playwright and Obscura adapter behaviour (no real browsers)."""

    def test_missing_playwright_import_raises_actionable_error(self) -> None:
        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "playwright" or name.startswith("playwright."):
                raise ImportError("No module named 'playwright'")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(browser_fetch.BrowserUnavailableError) as ctx:
                browser_fetch._load_playwright()
        message = str(ctx.exception)
        self.assertIn("pip install playwright && playwright install chromium", message)
        self.assertIn("never installed automatically", message)

    def test_auto_backend_without_any_backend_fails_with_both_hints(self) -> None:
        with clean_backend_env():
            with mock.patch.object(browser_fetch, "_playwright_installed", return_value=False), mock.patch.object(
                browser_fetch, "_find_obscura", return_value=None
            ):
                with self.assertRaises(browser_fetch.BrowserUnavailableError) as ctx:
                    browser_fetch.render_page("https://example.test/watch")
                self.assertEqual(browser_fetch.available_backends(), [])
        message = str(ctx.exception)
        self.assertIn("pip install playwright && playwright install chromium", message)
        self.assertIn("OBSCURA_BIN", message)
        self.assertIn("github.com/h4ckf0r0day/obscura", message)
        self.assertIn("never", message.lower())

    def test_playwright_backend_missing_package_fails_before_network(self) -> None:
        with clean_backend_env():
            with mock.patch.object(browser_fetch, "_playwright_installed", return_value=False):
                with self.assertRaises(browser_fetch.BrowserUnavailableError) as ctx:
                    browser_fetch.render_page("https://example.test/watch", backend="playwright")
        self.assertIn("pip install playwright && playwright install chromium", str(ctx.exception))

    def test_non_http_urls_rejected(self) -> None:
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.test/x", ""):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    browser_fetch.render_page(bad)
        with clean_backend_env():
            with self.assertRaises(ValueError):
                browser_fetch.render_page("https://example.test/watch", backend="bogus")

    def test_playwright_render_collects_dom_and_network_candidates_and_cleans_up(self) -> None:
        rendered_html = """
        <html><head><title>Rendered title</title>
        <meta property="og:video" content="https://cdn.example.org/og-main.mp4">
        <link rel="license" href="https://creativecommons.org/licenses/by/4.0/">
        </head><body>
        <video src="https://cdn.example.org/static.mp4"></video>
        <iframe src="https://www.youtube.com/embed/abc123"></iframe>
        </body></html>
        """
        dom = {
            "title": "Rendered title",
            "url": "https://example.test/final",
            "videos": [
                {
                    "currentSrc": "https://cdn.example.org/current.mp4",
                    "src": "https://cdn.example.org/static.mp4",
                    "title": "Full keynote",
                }
            ],
            "sources": [
                {"src": "/v/dom-source.webm", "srcset": "", "type": "video/webm", "parent": "video"}
            ],
            "iframes": [{"src": "https://player.vimeo.com/video/42", "title": ""}],
            "metas": [{"key": "og:video", "content": "https://cdn.example.org/og-main.mp4"}],
            "jsonld": [
                json.dumps({"@type": "VideoObject", "name": "Main", "contentUrl": "https://cdn.example.org/ld.mp4"})
            ],
            "licenses": ["https://creativecommons.org/licenses/by/4.0/"],
            "scripts": "",
        }
        responses = [
            _FakeResponse(
                "https://cdn.example.org/network/main.mp4",
                headers={"Content-Type": "video/mp4", "Content-Length": "4000000"},
            ),
            _FakeResponse(
                "https://cdn.example.org/live/master.m3u8",
                headers={"Content-Type": "application/vnd.apple.mpegurl", "Content-Length": "280"},
                resource_type="xhr",
            ),
            _FakeResponse(
                "https://cdn.example.org/pixel/tiny.mp4",
                headers={"Content-Type": "video/mp4", "Content-Length": "900"},
            ),
            _FakeResponse(
                "https://www.google-analytics.com/collect.mp4",
                headers={"Content-Type": "video/mp4", "Content-Length": "500000"},
            ),
            _FakeResponse(
                "https://cdn.example.org/network/sound.mp4",
                headers={"Content-Type": "audio/mp4", "Content-Length": "500000"},
            ),
        ]
        page = _FakePage(content=rendered_html, dom=dom, final_url="https://example.test/final", responses=responses)
        cm = _FakePlaywrightCM(page)

        with clean_backend_env():
            result = browser_fetch.render_page(
                "https://example.test/watch",
                playwright_api=cm,
                settle_ms=0,
                media_wait_ms=0,
            )

        self.assertTrue(result["rendered"])
        self.assertEqual(result["render_backend"], "playwright")
        self.assertEqual(result["final_url"], "https://example.test/final")
        self.assertEqual(result["title"], "Rendered title")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertFalse(result["needs_render"])
        all_urls = [item["url"] for item in result["candidates"]]
        self.assertIn("https://cdn.example.org/current.mp4", all_urls)
        self.assertIn("https://cdn.example.org/og-main.mp4", all_urls)
        self.assertIn("https://cdn.example.org/static.mp4", all_urls)
        self.assertIn("https://cdn.example.org/ld.mp4", all_urls)
        self.assertIn("https://cdn.example.org/network/main.mp4", all_urls)
        self.assertIn("https://cdn.example.org/live/master.m3u8", all_urls)
        self.assertIn("https://example.test/v/dom-source.webm", all_urls)
        self.assertNotIn("https://cdn.example.org/pixel/tiny.mp4", all_urls)
        self.assertNotIn("https://www.google-analytics.com/collect.mp4", all_urls)
        self.assertNotIn("https://cdn.example.org/network/sound.mp4", all_urls)
        for candidate in result["candidates"]:
            self.assertEqual(set(candidate), CANDIDATE_KEYS)
        by_url = {item["url"]: item for item in result["candidates"]}
        self.assertEqual(by_url["https://cdn.example.org/network/main.mp4"]["kind"], "direct")
        self.assertEqual(by_url["https://cdn.example.org/live/master.m3u8"]["kind"], "stream")
        # Cleanup happened and no stealth/executable flags were passed.
        self.assertTrue(cm.entered)
        self.assertTrue(cm.exited)
        self.assertTrue(cm.pw.browser.closed)
        self.assertTrue(cm.pw.browser.context.closed)
        self.assertEqual(cm.pw.launch_kwargs, {"headless": True})
        self.assertEqual(page.goto_calls[0][0], "https://example.test/watch")
        self.assertTrue(page.evaluated)

    def test_playwright_browser_path_env_is_used_and_missing_path_is_clear(self) -> None:
        page = _FakePage(content="<html><body></body></html>", dom={"videos": [], "sources": [], "iframes": []})
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "chromium"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            cm = _FakePlaywrightCM(page)
            with clean_backend_env(**{browser_fetch.BROWSER_PATH_ENV: str(fake_bin)}):
                browser_fetch.render_page(
                    "https://example.test/watch", playwright_api=cm, settle_ms=0, media_wait_ms=0
                )
            self.assertEqual(cm.pw.launch_kwargs.get("executable_path"), str(fake_bin))
            self.assertTrue(cm.pw.launch_kwargs.get("headless"))

            cm2 = _FakePlaywrightCM(page)
            missing = str(Path(tmp) / "no-such-browser")
            with clean_backend_env(**{browser_fetch.BROWSER_PATH_ENV: missing}):
                with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                    browser_fetch.render_page(
                        "https://example.test/watch", playwright_api=cm2, settle_ms=0, media_wait_ms=0
                    )
            self.assertIn(browser_fetch.BROWSER_PATH_ENV, str(ctx.exception))

    def test_playwright_launch_failure_gives_install_guidance_and_cleans_up(self) -> None:
        page = _FakePage(content="")
        cm = _FakePlaywrightCM(page, launch_error=RuntimeError("Executable doesn't exist at /browsers/chromium"))
        with clean_backend_env():
            with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                browser_fetch.render_page(
                    "https://example.test/watch", playwright_api=cm, settle_ms=0, media_wait_ms=0
                )
        message = str(ctx.exception)
        self.assertIn("playwright install chromium", message)
        self.assertIn("never downloads browsers automatically", message)
        self.assertTrue(cm.exited)

    def test_playwright_timeout_and_cleanup(self) -> None:
        page = _FakePage(content="", goto_error=TimeoutError("Timeout 25000ms exceeded"))
        cm = _FakePlaywrightCM(page)
        with clean_backend_env():
            with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                browser_fetch.render_page(
                    "https://example.test/watch", playwright_api=cm, timeout=3, settle_ms=0, media_wait_ms=0
                )
        self.assertIn("timed out", str(ctx.exception))
        self.assertTrue(cm.exited)
        self.assertTrue(cm.pw.browser.closed)
        self.assertTrue(cm.pw.browser.context.closed)

    def test_rendered_blob_without_network_media_still_needs_render(self) -> None:
        dom = {
            "title": "DRM player",
            "url": "https://example.test/final",
            "videos": [{"currentSrc": "blob:https://example.test/abc", "src": "", "title": ""}],
            "sources": [],
            "iframes": [],
            "metas": [],
            "jsonld": [],
            "licenses": [],
            "scripts": "const ms = new MediaSource();",
        }
        page = _FakePage(content="<html><body><video></video></body></html>", dom=dom, final_url="https://example.test/final")
        cm = _FakePlaywrightCM(page)
        with clean_backend_env():
            result = browser_fetch.render_page(
                "https://example.test/watch", playwright_api=cm, settle_ms=0, media_wait_ms=0
            )
        self.assertTrue(result["needs_render"])
        self.assertEqual(result["candidates"][0]["kind"], "render")
        self.assertEqual(result["candidates"][0]["url"], "https://example.test/final")
        self.assertTrue(any("blob:" in reason for reason in result["render_reasons"]))

    def test_rendered_blob_with_captured_network_media_is_playable(self) -> None:
        dom = {
            "title": "MSE player",
            "url": "https://example.test/final",
            "videos": [{"currentSrc": "blob:https://example.test/abc", "src": "", "title": ""}],
            "sources": [],
            "iframes": [],
            "metas": [],
            "jsonld": [],
            "licenses": [],
            "scripts": "const ms = new MediaSource();",
        }
        responses = [
            _FakeResponse(
                "https://cdn.example.org/real/clip.mp4",
                headers={"Content-Type": "video/mp4", "Content-Length": "3000000"},
            )
        ]
        page = _FakePage(content="", dom=dom, final_url="https://example.test/final", responses=responses)
        cm = _FakePlaywrightCM(page)
        with clean_backend_env():
            result = browser_fetch.render_page(
                "https://example.test/watch", playwright_api=cm, settle_ms=0, media_wait_ms=0
            )
        self.assertFalse(result["needs_render"])
        self.assertEqual([item["url"] for item in result["candidates"]], ["https://cdn.example.org/real/clip.mp4"])

    def test_obscura_explicit_path_missing_fails_cleanly_without_running(self) -> None:
        calls: list = []

        def runner(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("runner must not be called when the binary is missing")

        with clean_backend_env(**{browser_fetch.OBSCURA_BIN_ENV: "/no/such/obscura"}):
            with self.assertRaises(browser_fetch.BrowserUnavailableError) as ctx:
                browser_fetch.render_page("https://example.test/watch", backend="obscura", obscura_runner=runner)
        message = str(ctx.exception)
        self.assertIn("OBSCURA_BIN", message)
        self.assertIn("non-stealth", message)
        self.assertEqual(calls, [])

    def test_obscura_backend_runs_cli_without_stealth_and_parses_result(self) -> None:
        dom = {
            "title": "Obscura page",
            "url": "https://example.test/final",
            "videos": [{"currentSrc": "https://cdn.example.org/current.mp4", "src": "", "title": ""}],
            "sources": [],
            "iframes": [{"src": "https://player.vimeo.com/video/7", "title": ""}],
            "metas": [{"key": "og:video", "content": "https://cdn.example.org/og.mp4"}],
            "jsonld": [],
            "licenses": ["https://creativecommons.org/licenses/by-sa/4.0/"],
            "scripts": "const x = new MediaSource();",
            "resources": [
                "https://cdn.example.org/net/clip.mp4",
                "https://cdn.example.org/live/master.m3u8",
                "https://www.google-analytics.com/collect.mp4",
                "https://cdn.example.org/thumbs/thumb.mp4",
                "https://cdn.example.org/app.js",
            ],
        }
        calls: list = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            # Obscura prints the eval result; JSON.stringify gives a JSON string.
            return types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps(json.dumps(dom)),
                stderr="",
            )

        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "obscura"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with clean_backend_env():
                result = browser_fetch.render_page(
                    "https://example.test/watch",
                    backend="obscura",
                    obscura_bin=str(fake_bin),
                    obscura_runner=runner,
                    timeout=7,
                )

        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertEqual(command[0], str(fake_bin))
        self.assertEqual(command[1], "fetch")
        self.assertEqual(command[2], "https://example.test/watch")
        self.assertIn("--eval", command)
        self.assertIn("--quiet", command)
        self.assertIn("--timeout", command)
        self.assertNotIn("--stealth", command)
        self.assertFalse(any("stealth" in str(part).lower() for part in command))
        self.assertGreaterEqual(kwargs.get("timeout", 0), 7)
        self.assertLessEqual(kwargs.get("timeout", 0), 30)

        self.assertTrue(result["rendered"])
        self.assertEqual(result["render_backend"], "obscura")
        self.assertEqual(result["final_url"], "https://example.test/final")
        self.assertEqual(result["title"], "Obscura page")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        all_urls = [item["url"] for item in result["candidates"]]
        self.assertIn("https://cdn.example.org/current.mp4", all_urls)
        self.assertIn("https://cdn.example.org/og.mp4", all_urls)
        self.assertIn("https://cdn.example.org/net/clip.mp4", all_urls)
        self.assertIn("https://cdn.example.org/live/master.m3u8", all_urls)
        self.assertIn("https://player.vimeo.com/video/7", all_urls)
        self.assertNotIn("https://www.google-analytics.com/collect.mp4", all_urls)
        self.assertNotIn("https://cdn.example.org/thumbs/thumb.mp4", all_urls)
        self.assertNotIn("https://cdn.example.org/app.js", all_urls)
        for candidate in result["candidates"]:
            self.assertEqual(set(candidate), CANDIDATE_KEYS)

    def test_obscura_backend_accepts_plain_json_stdout(self) -> None:
        dom = {
            "title": "Plain",
            "url": "https://example.test/final",
            "videos": [],
            "sources": [],
            "iframes": [],
            "metas": [{"key": "og:video", "content": "https://cdn.example.org/og.mp4"}],
            "jsonld": [],
            "licenses": [],
            "scripts": "",
            "resources": [],
        }
        runner = lambda command, **kwargs: types.SimpleNamespace(returncode=0, stdout=json.dumps(dom), stderr="")
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "obscura"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with clean_backend_env():
                result = browser_fetch.render_page(
                    "https://example.test/watch", backend="obscura", obscura_bin=str(fake_bin), obscura_runner=runner
                )
        self.assertEqual([item["url"] for item in result["candidates"]], ["https://cdn.example.org/og.mp4"])

    def test_obscura_backend_failure_timeout_and_bad_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "obscura"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with clean_backend_env():
                with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                    browser_fetch.render_page(
                        "https://example.test/watch",
                        backend="obscura",
                        obscura_bin=str(fake_bin),
                        obscura_runner=lambda command, **kwargs: types.SimpleNamespace(
                            returncode=1, stdout="", stderr="navigation refused"
                        ),
                    )
                self.assertIn("navigation refused", str(ctx.exception))

                def timeout_runner(command, **kwargs):
                    raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 0))

                with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                    browser_fetch.render_page(
                        "https://example.test/watch",
                        backend="obscura",
                        obscura_bin=str(fake_bin),
                        obscura_runner=timeout_runner,
                    )
                self.assertIn("timed out", str(ctx.exception))

                with self.assertRaises(browser_fetch.BrowserRenderError) as ctx:
                    browser_fetch.render_page(
                        "https://example.test/watch",
                        backend="obscura",
                        obscura_bin=str(fake_bin),
                        obscura_runner=lambda command, **kwargs: types.SimpleNamespace(
                            returncode=0, stdout="not json", stderr=""
                        ),
                    )
                self.assertIn("no usable page data", str(ctx.exception))

    def test_obscura_backend_is_discovered_from_env_in_auto_mode(self) -> None:
        dom = {
            "title": "Env Obscura",
            "url": "https://example.test/final",
            "videos": [{"currentSrc": "https://cdn.example.org/env.mp4", "src": "", "title": ""}],
            "sources": [],
            "iframes": [],
            "metas": [],
            "jsonld": [],
            "licenses": [],
            "scripts": "",
            "resources": [],
        }
        calls: list = []

        def runner(command, **kwargs):
            calls.append(command)
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(dom), stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "obscura"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with clean_backend_env(**{browser_fetch.OBSCURA_BIN_ENV: str(fake_bin)}):
                with mock.patch.object(browser_fetch, "_playwright_installed", return_value=False):
                    result = browser_fetch.render_page(
                        "https://example.test/watch", backend="auto", obscura_runner=runner
                    )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], str(fake_bin))
        self.assertEqual(result["render_backend"], "obscura")
        self.assertEqual([item["url"] for item in result["candidates"]], ["https://cdn.example.org/env.mp4"])

    def test_backend_selection_auto_prefers_playwright_then_obscura(self) -> None:
        with clean_backend_env():
            with mock.patch.object(browser_fetch, "_playwright_installed", return_value=False), mock.patch.object(
                browser_fetch, "_find_obscura", return_value=None
            ):
                with self.assertRaises(browser_fetch.BrowserUnavailableError):
                    browser_fetch._resolve_backend("auto")
            with mock.patch.object(browser_fetch, "_playwright_installed", return_value=False), mock.patch.object(
                browser_fetch, "_find_obscura", return_value="/usr/bin/obscura"
            ):
                self.assertEqual(browser_fetch._resolve_backend("auto"), "obscura")
            with mock.patch.object(browser_fetch, "_playwright_installed", return_value=True), mock.patch.object(
                browser_fetch, "_find_obscura", return_value="/usr/bin/obscura"
            ):
                self.assertEqual(browser_fetch._resolve_backend("auto"), "playwright")
            with clean_backend_env(**{browser_fetch.RENDER_BACKEND_ENV: "obscura"}):
                with mock.patch.object(browser_fetch, "_find_obscura", return_value="/usr/bin/obscura"):
                    self.assertEqual(browser_fetch._resolve_backend(None), "obscura")


class SaRenderIntegrationTests(unittest.TestCase):
    """CLI flags and sa.py integration with the optional renderer."""

    def _capture_help(self, argv: list[str]) -> str:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as ctx:
                sa.main(argv)
        self.assertEqual(ctx.exception.code, 0)
        return stdout.getvalue()

    def test_help_lists_render_flags_for_inspect_and_download(self) -> None:
        inspect_help = self._capture_help(["inspect", "--help"])
        download_help = self._capture_help(["download", "--help"])
        for text in (inspect_help, download_help):
            flat = " ".join(text.split())
            self.assertIn("--render", flat)
            self.assertIn("--render-backend", flat)
            self.assertIn("never required for normal use", flat)
        self.assertNotIn("--render", self._capture_help(["find", "--help"]))

    def test_parser_defaults_preserve_static_behaviour(self) -> None:
        parser = sa.build_parser()
        inspect_args = parser.parse_args(["inspect", "https://example.test/page"])
        self.assertFalse(inspect_args.render)
        self.assertIsNone(inspect_args.render_backend)
        download_args = parser.parse_args(["download", "https://example.test/page"])
        self.assertFalse(download_args.render)
        self.assertIsNone(download_args.render_backend)
        explicit = parser.parse_args(
            ["download", "https://example.test/page", "--render", "--render-backend", "obscura"]
        )
        self.assertTrue(explicit.render)
        self.assertEqual(explicit.render_backend, "obscura")
        inspect_explicit = parser.parse_args(
            ["inspect", "https://example.test/page", "--render", "--render-backend", "playwright"]
        )
        self.assertTrue(inspect_explicit.render)
        self.assertEqual(inspect_explicit.render_backend, "playwright")

    def test_inspect_without_render_never_calls_browser(self) -> None:
        html = """
        <html><head><title>Static</title></head><body>
        <video src="https://cdn.example.org/static.mp4"></video>
        </body></html>
        """
        with mock.patch.object(sa.embed, "fetch_html", return_value=("https://example.test/page", html)), mock.patch.object(
            sa.browser_fetch, "render_page"
        ) as renderer:
            reports = sa.inspect_urls(["https://example.test/page"], probe_ytdlp=False)
        renderer.assert_not_called()
        report = reports[0]
        self.assertIsNone(report.get("rendered"))
        self.assertEqual([c["url"] for c in report["candidates"]], ["https://cdn.example.org/static.mp4"])
        self.assertEqual(report["title"], "Static")

    def test_inspect_static_blob_page_notes_render_hint(self) -> None:
        html = '<html><body><video src="blob:https://example.test/abc"></video></body></html>'
        with mock.patch.object(sa.embed, "fetch_html", return_value=("https://example.test/page", html)):
            reports = sa.inspect_urls(["https://example.test/page"], probe_ytdlp=False)
        report = reports[0]
        self.assertTrue(report.get("needs_render"))
        self.assertIn("--render", report.get("note", ""))
        self.assertEqual([c["kind"] for c in report["candidates"]], ["render"])

    def test_inspect_render_delegates_to_browser_fetch(self) -> None:
        rendered = {
            "title": "Rendered Player",
            "final_url": "https://example.test/final",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "needs_render": False,
            "render_reasons": [],
            "candidates": [
                {
                    "url": "https://cdn.example.org/main.mp4",
                    "kind": "direct",
                    "source": "network:video/mp4",
                    "priority": 22,
                    "extension": ".mp4",
                }
            ],
            "rendered": True,
            "render_backend": "obscura",
        }
        with mock.patch.object(sa.browser_fetch, "render_page", return_value=rendered) as renderer, mock.patch.object(
            sa.embed, "fetch_html"
        ) as static_fetch:
            reports = sa.inspect_urls(
                ["https://example.test/page"], probe_ytdlp=False, render=True, render_backend="obscura"
            )
        renderer.assert_called_once_with("https://example.test/page", backend="obscura")
        static_fetch.assert_not_called()
        report = reports[0]
        self.assertTrue(report["rendered"])
        self.assertEqual(report["render_backend"], "obscura")
        self.assertEqual(report["title"], "Rendered Player")
        self.assertEqual(report["final_url"], "https://example.test/final")
        self.assertEqual(report["candidates"], rendered["candidates"])
        markdown = sa.render_inspect_markdown(reports)
        self.assertIn("Rendered: yes (obscura)", markdown)

    def test_inspect_render_missing_backend_is_clean_error(self) -> None:
        error = browser_fetch.BrowserUnavailableError(
            "Playwright is not installed. Install with: pip install playwright && playwright install chromium"
        )
        args = argparse.Namespace(urls=["https://example.test/page"], render=True, render_backend=None, json=True)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(sa.browser_fetch, "render_page", side_effect=error), mock.patch.object(
            sa, "find_ytdlp", return_value=None
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = sa.cmd_inspect(args)
        self.assertEqual(code, 1)
        payload = json.loads(stdout.getvalue())
        self.assertIn("pip install playwright && playwright install chromium", payload["pages"][0]["error"])

    def test_extract_embedded_parses_wikimedia_pd_template_as_page_rights(self) -> None:
        html = """
        <html><head><title>File:San Francisco Earthquake 1906.webm</title></head><body>
        <div class="licensetpl"><span class="licensetpl_short">Public domain</span>
        <span class="licensetpl_long">This work is in the public domain in the United States.</span></div>
        <video controls src="/w/video/SF1906.webm"></video>
        </body></html>
        """
        result = embed.extract_embedded(
            html, "https://commons.wikimedia.org/wiki/File:San_Francisco_Earthquake_1906.webm"
        )
        signal = result["license"]
        self.assertIsNone(signal["spdx"])
        self.assertIn("Public domain", signal["label"])
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "high")
        self.assertEqual(signal["source"], "wikimedia:license-template")
        self.assertEqual(signal["rights_basis"], "underlying-work")
        self.assertIsNone(result["license_url"])
        self.assertEqual([c["kind"] for c in result["candidates"]], ["direct"])

    def test_extract_embedded_loc_rights_with_youtube_iframe_keeps_page_caution(self) -> None:
        html = """
        <html><head><title>San Francisco earthquake, 1906</title></head><body>
        <iframe src="https://www.youtube.com/embed/abc123"></iframe>
        <div class="item-rights"><h3>Rights &amp; Access</h3>
        <p>No known restrictions on publication.</p></div>
        </body></html>
        """
        result = embed.extract_embedded(html, "https://www.loc.gov/item/00694369/")
        signal = result["license"]
        self.assertIn("No known restrictions on publication", signal["label"])
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "high")
        self.assertEqual(signal["source"], "loc:rights-statement")
        self.assertEqual(signal["rights_basis"], "underlying-work")
        self.assertIn("embedded player", signal["reason"])
        self.assertNotIn("cleared", signal["reason"].lower())
        self.assertEqual([c["kind"] for c in result["candidates"]], ["iframe"])

    def test_download_embedded_page_render_uses_browser_then_existing_download_logic(self) -> None:
        rendered = {
            "title": "Rendered Launch",
            "final_url": "https://cdn.example/page",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "needs_render": False,
            "render_reasons": [],
            "candidates": [
                {
                    "url": "https://cdn.example.org/main.mp4",
                    "kind": "direct",
                    "source": "network:video/mp4",
                    "priority": 22,
                    "extension": ".mp4",
                },
                {
                    "url": "https://cdn.example.org/other.mp4",
                    "kind": "direct",
                    "source": "network:video/mp4",
                    "priority": 30,
                    "extension": ".mp4",
                },
            ],
            "rendered": True,
            "render_backend": "playwright",
        }
        fake_record = {
            "entry": {
                "file": "rendered-launch.mp4",
                "title": "Rendered Launch",
                "license": sa.NO_LICENSE,
                "method": "embedded-direct",
                "source_url": "https://cdn.example/page",
                "downloaded_at": "now",
            },
            "path": "/tmp/rendered-launch.mp4",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.browser_fetch, "render_page", return_value=rendered
        ) as renderer, mock.patch.object(
            sa, "download_direct", return_value=fake_record
        ) as direct, mock.patch.object(
            sa.embed, "fetch_html"
        ) as static_fetch:
            records = sa.download_embedded_page(
                "https://example.test/page",
                Path(tmp) / "out",
                limit=1,
                render=True,
                render_backend="playwright",
                allow_install=False,
            )
        renderer.assert_called_once_with("https://example.test/page", backend="playwright")
        static_fetch.assert_not_called()
        self.assertEqual(records, [fake_record])
        direct.assert_called_once()
        kwargs = direct.call_args.kwargs
        self.assertEqual(direct.call_args.args[0], "https://cdn.example.org/main.mp4")
        self.assertEqual(kwargs["referer"], "https://cdn.example/page")
        self.assertEqual(kwargs["source_page"], "https://cdn.example/page")
        self.assertEqual(kwargs["title"], "Rendered Launch")
        self.assertEqual(kwargs["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(kwargs["method"], "embedded-direct")
        self.assertFalse(kwargs["require_extension"])
        self.assertTrue(kwargs["extra"]["rendered"])
        self.assertEqual(kwargs["extra"]["embedded_source"], "network:video/mp4")

    def test_download_embedded_page_blob_static_guides_to_render(self) -> None:
        html = '<html><body><video src="blob:https://example.test/abc"></video></body></html>'
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.embed, "fetch_html", return_value=("https://example.test/page", html)
        ), mock.patch.object(sa.browser_fetch, "render_page") as renderer:
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_embedded_page("https://example.test/page", Path(tmp) / "out", allow_install=False)
        renderer.assert_not_called()
        message = str(ctx.exception)
        self.assertIn("--render", message)
        self.assertIn("pip install playwright && playwright install chromium", message)

    def test_download_embedded_page_render_missing_backend_raises_cleanly(self) -> None:
        error = browser_fetch.BrowserUnavailableError(
            "Playwright is not installed. Install with: pip install playwright && playwright install chromium"
        )
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.browser_fetch, "render_page", side_effect=error
        ):
            with self.assertRaises(browser_fetch.BrowserUnavailableError) as ctx:
                sa.download_embedded_page(
                    "https://example.test/page", Path(tmp) / "out", render=True, allow_install=False
                )
        self.assertIn("pip install playwright && playwright install chromium", str(ctx.exception))

    def test_download_embedded_page_render_with_only_render_candidate_reports_drm_limit(self) -> None:
        rendered = {
            "title": "Protected player",
            "final_url": "https://example.test/page",
            "license_url": None,
            "needs_render": True,
            "render_reasons": ["blob: video.currentSrc (MSE)"],
            "candidates": [
                {
                    "url": "https://example.test/page",
                    "kind": "render",
                    "source": "render-needed: blob: video.currentSrc (MSE)",
                    "priority": 5,
                    "extension": None,
                }
            ],
            "rendered": True,
            "render_backend": "playwright",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sa.browser_fetch, "render_page", return_value=rendered):
            with self.assertRaises(RuntimeError) as ctx:
                sa.download_embedded_page(
                    "https://example.test/page", Path(tmp) / "out", render=True, allow_install=False
                )
        message = str(ctx.exception)
        self.assertIn("DRM", message)
        self.assertIn("does not bypass", message)

    def test_download_any_render_goes_to_renderer_for_pages_but_not_media_urls(self) -> None:
        fake_record = {"entry": {"file": "x.mp4"}, "path": "/tmp/x.mp4"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa, "download_embedded_page", return_value=[fake_record]
        ) as embedded_download, mock.patch.object(sa, "find_ytdlp") as ytdlp:
            records = sa.download_any(
                "https://example.test/page",
                Path(tmp) / "out",
                render=True,
                render_backend="obscura",
                allow_install=False,
            )
        self.assertEqual(records, [fake_record])
        ytdlp.assert_not_called()
        embedded_download.assert_called_once()
        kwargs = embedded_download.call_args.kwargs
        self.assertTrue(kwargs["render"])
        self.assertEqual(kwargs["render_backend"], "obscura")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa, "download_embedded_page"
        ) as embedded_download, mock.patch.object(
            sa, "download_direct", return_value=fake_record
        ) as direct:
            records = sa.download_any(
                "https://cdn.example.org/clip.mp4", Path(tmp) / "out", render=True, allow_install=False
            )
        self.assertEqual(records, [fake_record])
        embedded_download.assert_not_called()
        direct.assert_called_once()

    def test_cmd_download_with_render_missing_backend_reports_clean_json_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            args = argparse.Namespace(
                out=str(out_dir),
                urls=["https://example.test/page"],
                embedded=False,
                render=True,
                render_backend="playwright",
                section=None,
                max_height=1080,
                max_mb=0,
                limit=1,
                no_install=True,
                json=True,
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            error = browser_fetch.BrowserUnavailableError(
                "Playwright is not installed. Install it with: pip install playwright && playwright install chromium"
            )
            with mock.patch.object(sa.browser_fetch, "render_page", side_effect=error), contextlib.redirect_stdout(
                stdout
            ), contextlib.redirect_stderr(stderr):
                code = sa.cmd_download(args)
            self.assertEqual(code, 1)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["downloads"], [])
            self.assertEqual(len(payload["errors"]), 1)
            self.assertIn("pip install playwright && playwright install chromium", payload["errors"][0]["message"])
            self.assertIn("pip install playwright && playwright install chromium", stderr.getvalue())
            self.assertFalse(out_dir.exists())


if __name__ == "__main__":
    unittest.main()

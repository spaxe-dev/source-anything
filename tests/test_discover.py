#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Offline tests for open-web discovery (provider fan-out, crawl, extraction, CLI)."""
from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import discover  # noqa: E402
import research  # noqa: E402
import sa  # noqa: E402


def response(url, text="", content_type="text/html; charset=utf-8", status=200, final_url=None, **extra):
    data = {"status": status, "final_url": final_url or url, "content_type": content_type, "text": text, "bytes": len(text.encode("utf-8")), "truncated": False}
    data.update(extra)
    return data


def not_found(url, status=404):
    return research.FetchError(f"HTTP {status} test error ({url})", status=status)


class FakeTransport:
    """Route table with an in-memory call log; raises FetchError(404) by default.

    Direct/stream candidates are validated with bounded HEAD (or tiny Range GET)
    requests. When no explicit route matches a probe of a media-looking URL, the
    fake behaves like a healthy CDN and returns a matching media Content-Type so
    unrelated crawl tests do not need to register every synthetic media URL.
    """

    MEDIA_TYPES = {
        ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
        ".m4v": "video/mp4", ".ogv": "video/ogg", ".mkv": "video/x-matroska",
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".m3u8": "application/vnd.apple.mpegurl",
        ".mpd": "application/dash+xml",
    }

    def __init__(self, routes=None):
        self.routes = list(routes or [])
        self.calls = []

    def __call__(self, url, *, accept=None, timeout=15, max_bytes=3_000_000, method="GET", range_bytes=False):
        self.calls.append({
            "url": url, "accept": accept, "timeout": timeout, "max_bytes": max_bytes,
            "method": method, "range_bytes": bool(range_bytes),
        })
        for matcher, value in self.routes:
            if callable(matcher):
                matched = matcher(url)
            elif matcher.endswith("*"):
                matched = url.startswith(matcher[:-1])
            else:
                matched = url == matcher
            if not matched:
                continue
            if callable(value):
                value = value(url)
            if isinstance(value, Exception):
                raise value
            return dict(value)
        if method == "HEAD" or (method == "GET" and range_bytes):
            suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
            ctype = self.MEDIA_TYPES.get(suffix)
            if ctype:
                return response(url, "", ctype, bytes=0)
        raise not_found(url)

    def urls(self):
        return [call["url"] for call in self.calls]


class QueryAndInputTests(unittest.TestCase):
    def test_expand_queries_variants_and_limits(self) -> None:
        queries = discover.expand_queries("rare 1906 film", 3)
        self.assertEqual(len(queries), 3)
        self.assertEqual(queries[0], "rare 1906 film")
        self.assertIn('"rare 1906 film"', queries[1])
        self.assertIn("video", queries[1])
        self.assertIn("mp4", queries[2])
        self.assertEqual(discover.expand_queries("one", 10)[0], "one")
        self.assertEqual(len(discover.expand_queries("one", 10)), 4)
        self.assertEqual(discover.expand_queries("   ", 3), [])

    def test_load_urls_from_text_plain_markdown_json_and_dedupe(self) -> None:
        text = (
            "Results:\n"
            "- https://example.org/a#frag\n"
            "See [clip page](https://example.org/b?utm_source=news&x=1), and (https://example.org/c.mp4).\n"
            "Dup: https://www.example.org/a/ again\n"
        )
        urls = discover.load_urls_from_text(text)
        self.assertEqual(urls, ["https://example.org/a", "https://example.org/b?x=1", "https://example.org/c.mp4"])
        json_text = json.dumps(
            {
                "results": [
                    {"url": "https://example.org/page", "thumbnail": "https://img.example/t.jpg"},
                    {"link": "https://example.org/video.mp4", "title": "Video"},
                ]
            }
        )
        self.assertEqual(
            discover.load_urls_from_text(json_text),
            ["https://example.org/page", "https://example.org/video.mp4"],
        )
        self.assertEqual(discover.load_urls_from_text("not a url at all"), [])
        self.assertEqual(discover.load_urls_from_text("ftp://example.org/file.mp4"), [])

    def test_expand_queries_operator_recipes(self) -> None:
        default = discover.expand_queries("rare train footage", 4)
        self.assertEqual(len(default), 4)
        self.assertTrue(all("site:" not in q and "filetype:" not in q for q in default))
        recipes = discover.expand_queries(
            "rare train footage", 4,
            sites=["archive.org", "vimeo.com"], filetypes=["mp4", "webm"],
            after="2020-01-01", before="2026-12-31", lang="fr",
        )
        self.assertEqual(len(recipes), 4)
        self.assertIn("site:archive.org", recipes[0])
        self.assertIn("site:vimeo.com", recipes[1])
        self.assertIn("site:archive.org", recipes[2])
        self.assertIn("site:vimeo.com", recipes[3])
        for query in recipes:
            self.assertIn("filetype:mp4 OR filetype:webm", query)
            self.assertIn("after:2020-01-01", query)
            self.assertIn("before:2026-12-31", query)
            self.assertIn("lang:fr", query)
        self.assertEqual(discover.expand_queries("  ", 3), [])

    def test_search_open_web_aggressive_opt_in_fallback_and_provider_envs(self) -> None:
        with mock.patch.object(discover.research, "run_search_provider", side_effect=AssertionError("must not call")):
            none = discover.search_open_web("rare film", provider=None, env={})
        self.assertFalse(none["provider"]["configured"])
        calls = []

        def fake_provider(config, query, limit, timeout):
            calls.append((config, query, limit))
            return {"name": config["name"], "enabled": True, "query": query, "results": [{"title": "Agg", "url": "https://example.org/a", "snippet": "x", "engine": config["name"]}], "error": None}

        with mock.patch.object(discover.research, "run_search_provider", side_effect=fake_provider):
            result = discover.search_open_web("rare film", provider=None, env={"SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL": "https://search.example.test/html"}, queries=1, aggressive=True)
        self.assertTrue(result["provider"]["enabled"])
        self.assertEqual(result["provider"]["name"], "aggressive_html")
        self.assertIn("Aggressive opt-in", result["provider"]["note"])
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(calls[0][0]["name"], "aggressive_html")
        self.assertEqual(calls[0][0]["base_url"], "https://search.example.test/html")

        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                Path(tmp, ".env").write_text(
                    "SOURCE_ANYTHING_GOOGLE_CSE_KEY=gk-dotenv\n"
                    "SOURCE_ANYTHING_GOOGLE_CSE_CX=cx-dotenv\n"
                    "SOURCE_ANYTHING_BING_API_KEY=bk-dotenv\n"
                    "UNRELATED_SECRET=no\n",
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {}, clear=True):
                    cfg = discover.provider_config()
                    self.assertEqual(cfg["name"], "google_cse")
                    self.assertEqual(cfg["api_key"], "gk-dotenv")
                    self.assertEqual(cfg["cx"], "cx-dotenv")
                    env_map = discover.load_provider_env()
                    self.assertEqual(env_map["SOURCE_ANYTHING_BING_API_KEY"], "bk-dotenv")
                    self.assertNotIn("UNRELATED_SECRET", env_map)
            finally:
                os.chdir(cwd)

    def test_load_urls_from_files_handles_stdin_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "results.txt"
            path.write_text("https://example.org/one\nhttps://example.org/two\n", encoding="utf-8")
            entries, errors = discover.load_urls_from_files(
                [str(path), str(Path(tmp) / "missing.txt"), "-"], stdin=io.StringIO("https://example.org/three\n")
            )
            self.assertEqual(
                [entry["url"] for entry in entries],
                ["https://example.org/one", "https://example.org/two", "https://example.org/three"],
            )
            self.assertEqual(len(errors), 1)
            self.assertIn("not found", errors[0]["message"])
            self.assertTrue(all(entry["source"] == "url_file" for entry in entries))

    def test_provider_env_and_project_dotenv_without_leaking_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                Path(tmp, ".env").write_text(
                    "SOURCE_ANYTHING_SEARXNG_URL=https://searx.example.org\n"
                    "SOURCE_ANYTHING_BRAVE_API_KEY=brave-secret-dotenv\n"
                    "OTHER_SECRET=do-not-load\n",
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {}, clear=True):
                    cfg = discover.provider_config()
                    self.assertEqual(cfg["name"], "searxng")
                    self.assertEqual(cfg["base_url"], "https://searx.example.org")
                    self.assertNotIn("brave-secret-dotenv", json.dumps(cfg))
                    with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_SEARXNG_URL": "https://env.example.org"}):
                        env_cfg = discover.provider_config()
                        self.assertEqual(env_cfg["base_url"], "https://env.example.org")
            finally:
                os.chdir(cwd)
        explicit = discover.load_provider_env({"SOURCE_ANYTHING_SEARXNG_URL": "https://x.example.org"})
        self.assertEqual(explicit["SOURCE_ANYTHING_SEARXNG_URL"], "https://x.example.org")


class SearchOpenWebTests(unittest.TestCase):
    def test_search_provider_fans_out_queries_dedupes_and_merges_errors(self) -> None:
        calls = []

        def fake_provider(config, query, limit, timeout):
            calls.append((query, limit, timeout))
            if "footage" in query:
                return {
                    "name": "searxng", "enabled": True, "query": query,
                    "results": [
                        {"title": "Same page", "url": "https://example.org/page?utm_source=x", "snippet": "Clip", "engine": "demo"},
                        {"title": "Second page", "url": "https://example.org/other", "snippet": "Other", "engine": "demo"},
                    ],
                    "error": None,
                }
            if "mp4" in query:
                return {"name": "searxng", "enabled": True, "query": query, "results": [], "error": "HTTP 429"}
            return {"name": "searxng", "enabled": True, "query": query, "results": [], "error": "HTTP 500"}

        config = {"name": "searxng", "base_url": "https://searx.example.org"}
        with mock.patch.object(discover.research, "run_search_provider", side_effect=fake_provider):
            result = discover.search_open_web("rare silent film", provider=config, limit=6, queries=3, timeout=7)
        self.assertTrue(result["provider"]["enabled"])
        self.assertEqual(result["provider"]["name"], "searxng")
        self.assertEqual(len(result["queries"]), 3)
        self.assertEqual(result["provider"]["results_count"], 2)
        self.assertEqual([item["url"] for item in result["results"]], [
            "https://example.org/page", "https://example.org/other",
        ])
        self.assertEqual(result["results"][0]["query"], result["queries"][1])
        self.assertEqual(result["results"][0]["rank"], 1)
        self.assertEqual(result["provider"]["queries"][0]["count"], 0)
        self.assertIn("500", result["provider"]["queries"][0]["error"])
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(call[1] == 2 for call in calls))
        self.assertTrue(all(call[2] == 7 for call in calls))
        self.assertTrue(result["provider"]["errors"])
        self.assertEqual(result["errors"][0]["source"], "provider:searxng")
        joined_errors = " ".join(item["message"] for item in result["errors"])
        self.assertIn("429", joined_errors)
        self.assertIn("500", joined_errors)

    def test_search_open_web_without_provider_or_with_config_error(self) -> None:
        with mock.patch.object(discover.research, "run_search_provider", side_effect=AssertionError("must not call")):
            result = discover.search_open_web("q", provider=None, env={})
        self.assertFalse(result["provider"]["configured"])
        self.assertIn("No optional search provider", result["provider"]["note"])
        self.assertEqual(result["errors"], [])
        bad = discover.search_open_web("q", provider={"name": "brave", "error": "SOURCE_ANYTHING_BRAVE_API_KEY is not set"})
        self.assertTrue(bad["provider"]["configured"])
        self.assertFalse(bad["provider"]["enabled"])
        self.assertIn("BRAVE", bad["provider"]["note"])
        self.assertEqual(bad["errors"][0]["source"], "provider:brave")


class CrawlDiscoveryTests(unittest.TestCase):
    def _run(self, routes, *, query="rare restored obscure film footage", seeds=None, **kwargs):
        transport = FakeTransport(routes)
        params = dict(
            seed_urls=seeds or ["https://example.org/post"],
            use_provider=False,
            max_pages=6,
            depth=1,
            delay=0,
            transport=transport,
        )
        params.update(kwargs)
        payload = discover.discover_web(query, **params)
        return payload, transport

    def test_page_extraction_candidates_depth_metadata_and_dedupe(self) -> None:
        html_page = """<!doctype html><html><head>
        <title>Obscure Film Restoration</title>
        <meta name="description" content="restored rare footage from the archive">
        <meta property="og:site_name" content="Film Vault">
        <meta property="og:video" content="https://cdn.example.org/og.mp4">
        </head><body>
        <video><source src="/media/footage.mp4" type="video/mp4"></video>
        <iframe src="https://www.instagram.com/someprofile/"></iframe>
        <img src="/images/hero-restored.jpg" alt="restored film still">
        <img src="/icons/logo.png" alt="site logo">
        <img src="https://athena.archive.org/0.gif?kind=track_js" alt="tracking">
        <a href="/more-footage">more rare restored obscure footage download</a>
        <a href="https://www.youtube.com/watch?v=abc123">rare film clip</a>
        <a href="https://www.instagram.com/someprofile/">Instagram profile</a>
        <a href="/about">About</a>
        <a href="/accounts/login">Login</a>
        </body></html>"""
        more_page = """<html><head><title>More rare restored obscure footage</title></head><body>
        Rare restored obscure film footage.
        <video src="https://media.example.net/second.mp4"></video>
        </body></html>"""
        routes = [
            ("https://example.org/post", response("https://example.org/post", html_page)),
            ("https://example.org/more-footage", response("https://example.org/more-footage", more_page)),
        ]
        payload, transport = self._run(routes, max_pages=5, depth=1)
        pages = {page["url"]: page for page in payload["pages"]}
        self.assertEqual(set(pages), {"https://example.org/post", "https://example.org/more-footage"})
        post = pages["https://example.org/post"]
        self.assertEqual(post["title"], "Obscure Film Restoration")
        self.assertEqual(post["description"], "restored rare footage from the archive")
        self.assertEqual(post["site_name"], "Film Vault")
        self.assertEqual(post["embedded_candidates"], 3)  # og + source + hero image
        self.assertEqual(post["links_found"], 5)
        self.assertGreaterEqual(post["links_queued"], 1)
        urls = {item["url"]: item for item in payload["candidates"]}
        self.assertIn("https://cdn.example.org/og.mp4", urls)
        self.assertIn("https://example.org/media/footage.mp4", urls)
        self.assertIn("https://example.org/images/hero-restored.jpg", urls)
        self.assertIn("https://media.example.net/second.mp4", urls)
        self.assertIn("https://www.youtube.com/watch?v=abc123", urls)
        self.assertNotIn("https://example.org/icons/logo.png", urls)
        self.assertNotIn("https://athena.archive.org/0.gif?kind=track_js", urls)
        self.assertFalse(any("instagram.com" in url for url in urls))
        self.assertNotIn("https://example.org/about", urls)
        shot = urls["https://example.org/media/footage.mp4"]
        self.assertEqual((shot["kind"], shot["media_kind"], shot["discovered_via"]), ("direct", "video", "embedded"))
        self.assertIn("matched_terms", shot)
        self.assertGreaterEqual(shot["score"], urls["https://example.org/images/hero-restored.jpg"]["score"])
        self.assertEqual(urls["https://example.org/images/hero-restored.jpg"]["media_kind"], "image")
        self.assertEqual(urls["https://www.youtube.com/watch?v=abc123"]["kind"], "embed")
        second = urls["https://media.example.net/second.mp4"]
        self.assertEqual(second["page_url"], "https://example.org/more-footage")
        ranks = [item["rank"] for item in payload["candidates"]]
        self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
        self.assertTrue(any(url.endswith("example.org/robots.txt") for url in transport.urls()))
        self.assertEqual(payload["provider"]["configured"], False)
        self.assertIn("using supplied URLs only", payload["provider"]["note"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["stats"]["pages_fetched"], 2)

    def test_cross_site_following_and_same_site_flag(self) -> None:
        page = '<html><head><title>Obscure film</title></head><body>Rare restored obscure footage. <a href="https://other.example.net/archive-footage">rare restored obscure archive footage</a></body></html>'
        other = '<html><head><title>Rare restored obscure archive</title></head><body>Rare restored obscure footage.<video src="https://cdn.example.org/x.mp4"></video></body></html>'
        routes = [
            ("https://example.org/post", response("https://example.org/post", page)),
            ("https://other.example.net/archive-footage", response("https://other.example.net/archive-footage", other)),
        ]
        payload, _transport = self._run(routes, depth=1, max_pages=4, same_site_only=True)
        self.assertEqual({p["url"] for p in payload["pages"]}, {"https://example.org/post"})
        self.assertNotIn("https://cdn.example.org/x.mp4", {c["url"] for c in payload["candidates"]})
        payload, _transport = self._run(routes, depth=1, max_pages=4, same_site_only=False)
        self.assertIn("https://other.example.net/archive-footage", {p["url"] for p in payload["pages"]})
        self.assertIn("https://cdn.example.org/x.mp4", {c["url"] for c in payload["candidates"]})

    def test_page_budget_depth_zero_and_seed_media_classification(self) -> None:
        page = '<html><head><title>Rare archive</title></head><body><a href="/deeper">more archive footage</a></body></html>'
        deeper = '<html><head><title>Deeper</title></head><body><video src="/x.mp4"></video></body></html>'
        routes = [
            ("https://example.org/post", response("https://example.org/post", page)),
            ("https://example.org/deeper", response("https://example.org/deeper", deeper)),
        ]
        payload, _ = self._run(routes, depth=0, max_pages=5)
        self.assertEqual([p["url"] for p in payload["pages"]], ["https://example.org/post"])
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["stats"]["pages_queued_left"], 0)
        payload, transport = self._run(routes + [], seeds=["https://cdn.example.org/direct.mp4"], depth=0, max_pages=2)
        self.assertEqual(len(payload["pages"]), 0)
        self.assertEqual(payload["candidates"][0]["url"], "https://cdn.example.org/direct.mp4")
        self.assertEqual(payload["candidates"][0]["discovered_via"], "seed")
        self.assertEqual(payload["candidates"][0]["validation"]["status"], "valid")
        # direct media seed is validated with a bounded probe, not downloaded as a page
        self.assertTrue(transport.calls)
        self.assertTrue(all(call["method"] == "HEAD" or call["range_bytes"] for call in transport.calls))
        self.assertTrue(all(call["url"] == "https://cdn.example.org/direct.mp4" for call in transport.calls))

    def test_media_content_type_endpoint_recognised_without_body(self) -> None:
        routes = [
            ("https://example.org/download-stream", response("https://example.org/download-stream", "", content_type="video/mp4")),
        ]
        payload, _ = self._run(routes, seeds=["https://example.org/download-stream"], depth=0, max_pages=2)
        self.assertEqual(len(payload["pages"]), 1)
        self.assertEqual(payload["pages"][0]["kind"], "media")
        item = payload["candidates"][0]
        self.assertEqual((item["kind"], item["media_kind"], item["extension"]), ("direct", "video", ".mp4"))
        self.assertIn("video/mp4", item["evidence"])

    def test_robots_disallow_and_unavailable_block_origin(self) -> None:
        allowed_page = response("https://ok.example.org/page", "<html><head><title>Rare restored obscure footage</title></head><body>Rare restored obscure film.<video src='/a.mp4'></video></body></html>")
        routes = [
            ("https://ok.example.org/robots.txt", not_found("https://ok.example.org/robots.txt")),
            ("https://ok.example.org/page", allowed_page),
            ("https://blocked.example.org/robots.txt", response("https://blocked.example.org/robots.txt", "User-agent: *\nDisallow: /private\n", "text/plain")),
            ("https://blocked.example.org/private/page", allowed_page),
            ("https://rate.example.org/robots.txt", not_found("https://rate.example.org/robots.txt", 429)),
            ("https://rate.example.org/page", allowed_page),
        ]
        payload, transport = self._run(
            routes,
            seeds=["https://blocked.example.org/private/page", "https://rate.example.org/page", "https://ok.example.org/page"],
            depth=0,
            max_pages=5,
        )
        self.assertEqual([page["url"] for page in payload["pages"]], ["https://ok.example.org/page"])
        self.assertNotIn("https://blocked.example.org/private/page", transport.urls())
        self.assertNotIn("https://rate.example.org/page", transport.urls())
        reasons = " ".join(item["reason"] for item in payload["skipped"])
        self.assertIn("robots.txt", reasons)
        self.assertIn("429", reasons)
        self.assertIn("https://ok.example.org/a.mp4", {c["url"] for c in payload["candidates"]})

    def test_robots_cache_avoids_refetching(self) -> None:
        routes = [
            ("https://example.org/robots.txt", response("https://example.org/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            ("https://example.org/a", response("https://example.org/a", "<html><body><video src='/a.mp4'></video></body></html>")),
            ("https://example.org/b", response("https://example.org/b", "<html><body><video src='/b.mp4'></video></body></html>")),
        ]
        payload, transport = self._run(routes, seeds=["https://example.org/a", "https://example.org/b"], depth=0, max_pages=4)
        self.assertEqual(payload["stats"]["pages_fetched"], 2)
        self.assertEqual(transport.urls().count("https://example.org/robots.txt"), 1)

    def test_fetch_errors_non_html_and_invalid_xml_are_surfaced(self) -> None:
        routes = [
            ("https://example.org/missing", not_found("https://example.org/missing")),
            ("https://example.org/text", response("https://example.org/text", "plain text", content_type="text/plain")),
            ("https://example.org/feed.xml", response("https://example.org/feed.xml", "<not-a-feed/>", content_type="application/xml")),
            ("https://example.org/login", response("https://example.org/login", "login", content_type="text/html")),
            ("https://example.org/challenge", response("https://example.org/challenge", "<html><title>Just a moment...</title><body>checking your browser before accessing</body></html>")),
        ]
        payload, transport = self._run(
            routes,
            seeds=["https://example.org/missing", "https://example.org/text", "https://example.org/feed.xml", "https://example.org/login", "https://example.org/challenge"],
            depth=0,
            max_pages=6,
        )
        self.assertEqual(payload["pages"], [])
        self.assertEqual(payload["candidates"], [])
        messages = " ".join(item["message"] for item in payload["errors"])
        self.assertIn("404", messages)
        self.assertIn("neither a supported feed nor a sitemap", messages)
        self.assertIn("bot challenge", messages)
        self.assertTrue(any("non-HTML" in item["reason"] for item in payload["skipped"]))
        self.assertTrue(any("login" in item["reason"] for item in payload["skipped"]))
        self.assertNotIn("https://example.org/login", transport.urls())
        self.assertTrue(payload["stats"]["fetch_errors"] >= 1)

    def test_feed_and_sitemap_discovery(self) -> None:
        page = """<html><head><title>Robotic arm archive footage home</title>
        <link rel="alternate" type="application/rss+xml" href="/feed.xml">
        <link rel="sitemap" href="/sitemap.xml">
        </head><body>Robotic arm archive footage notes; no direct media here.</body></html>"""
        feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>Rare archive feed</title>
        <item><title>Robotic arm archive clip</title><link>https://example.org/episode</link>
        <enclosure url="https://cdn.example.org/robot.mp4" type="video/mp4"/></item>
        </channel></rss>"""
        episode = response("https://example.org/episode", "<html><head><title>Robotic arm archive episode</title></head><body>Robotic arm archive footage.<video src='https://cdn.example.org/episode.mp4'></video></body></html>")
        sitemap = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://cdn.example.org/sitemap-clip.mp4</loc></url>
        <url><loc>https://example.org/robotic-arm-footage</loc><title>Robotic arm footage</title></url>
        </urlset>"""
        sitemap_page = response("https://example.org/robotic-arm-footage", "<html><body><video src='https://cdn.example.org/robotic-arm.mp4'></video></body></html>")
        routes = [
            ("https://example.org/home", response("https://example.org/home", page)),
            ("https://example.org/feed.xml", response("https://example.org/feed.xml", feed, "application/rss+xml")),
            ("https://example.org/sitemap.xml", response("https://example.org/sitemap.xml", sitemap, "application/xml")),
            ("https://example.org/episode", episode),
            ("https://example.org/robotic-arm-footage", sitemap_page),
        ]
        payload, _transport = self._run(
            routes,
            query="robotic arm archive footage",
            seeds=["https://example.org/home"],
            depth=1,
            max_pages=8,
        )
        kinds = {page["kind"] for page in payload["pages"]}
        self.assertIn("feed", kinds)
        self.assertIn("sitemap", kinds)
        urls = {c["url"] for c in payload["candidates"]}
        self.assertIn("https://cdn.example.org/robot.mp4", urls)
        self.assertIn("https://cdn.example.org/sitemap-clip.mp4", urls)
        self.assertIn("https://cdn.example.org/episode.mp4", urls)
        self.assertIn("https://cdn.example.org/robotic-arm.mp4", urls)
        feed_page = next(page for page in payload["pages"] if page["kind"] == "feed")
        self.assertEqual(feed_page["published_items"], 1)
        self.assertEqual(feed_page["title"], "Rare archive feed")
        sitemap_candidate = next(c for c in payload["candidates"] if c["url"] == "https://cdn.example.org/sitemap-clip.mp4")
        self.assertEqual(sitemap_candidate["discovered_via"], "sitemap_media")

    def test_seed_feed_and_sitemap_index_same_depth(self) -> None:
        feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>Direct feed</title>
        <item><title>Rare train footage</title><link>https://example.org/train-page</link>
        <enclosure url="https://cdn.example.org/train.mp4" type="video/mp4"/></item></channel></rss>"""
        index = """<?xml version="1.0"?><sitemapindex><sitemap><loc>https://example.org/child.xml</loc></sitemap></sitemapindex>"""
        child = """<?xml version="1.0"?><urlset><url><loc>https://example.org/rare-train-footage</loc></url></urlset>"""
        train = response("https://example.org/train-page", "<html><head><title>Rare train footage</title></head><body>Rare train archive footage.<video src='https://cdn.example.org/train-page.mp4'></video></body></html>")
        train2 = response("https://example.org/rare-train-footage", "<html><head><title>Rare train footage</title></head><body>Rare train archive footage.<video src='https://cdn.example.org/train2.mp4'></video></body></html>")
        routes = [
            ("https://example.org/feed.xml", response("https://example.org/feed.xml", feed, "application/rss+xml")),
            ("https://example.org/sitemap-index.xml", response("https://example.org/sitemap-index.xml", index, "application/xml")),
            ("https://example.org/child.xml", response("https://example.org/child.xml", child, "application/xml")),
            ("https://example.org/train-page", train),
            ("https://example.org/rare-train-footage", train2),
        ]
        payload, _ = self._run(
            routes,
            query="rare train footage",
            seeds=["https://example.org/feed.xml", "https://example.org/sitemap-index.xml"],
            depth=1,
            max_pages=6,
        )
        urls = {c["url"] for c in payload["candidates"]}
        self.assertIn("https://cdn.example.org/train.mp4", urls)
        self.assertIn("https://cdn.example.org/train-page.mp4", urls)
        self.assertIn("https://cdn.example.org/train2.mp4", urls)
        self.assertEqual(payload["stats"]["pages_fetched"], 5)

    def test_extraction_breadth_jsonld_video_streams_players_oembed_and_video_sitemap(self) -> None:
        page = """<html><head><title>Rare restored obscure launch footage</title>
        <meta property="og:video" content="https://cdn.example.org/og.mp4">
        <script type="application/ld+json">{"@context":"https://schema.org","@type":"VideoObject","name":"Launch film","contentUrl":"https://cdn.example.org/ld.mp4","embedUrl":"https://player.vimeo.com/video/777"}</script>
        </head><body>
        <p>Rare restored obscure launch footage page.</p>
        <video controls src="/media/simple.mp4">
          <source src="/stream/master.m3u8" type="application/vnd.apple.mpegurl">
          <source src="/stream/manifest.mpd" type="application/dash+xml">
        </video>
        <iframe src="https://www.youtube.com/embed/yt123"></iframe>
        <video-js data-video-id="vid123" data-account="1752604059001" data-player="default" data-embed="default"></video-js>
        <script>jwplayer("player").setup({file:"https://cdn.example.org/jw.mp4"}); videojs("v").src("https://cdn.example.org/vjs.mp4");</script>
        </body></html>"""
        routes = [("https://example.org/post", response("https://example.org/post", page))]
        payload, _ = self._run(routes, seeds=["https://example.org/post"], depth=0, max_pages=2)
        by_url = {c["url"]: c for c in payload["candidates"]}
        expected = {
            "https://cdn.example.org/ld.mp4": ("direct", "video"),
            "https://player.vimeo.com/video/777": ("iframe", "video"),
            "https://cdn.example.org/og.mp4": ("direct", "video"),
            "https://example.org/media/simple.mp4": ("direct", "video"),
            "https://example.org/stream/master.m3u8": ("stream", "video"),
            "https://example.org/stream/manifest.mpd": ("stream", "video"),
            "https://www.youtube.com/embed/yt123": ("iframe", "video"),
            "https://cdn.example.org/jw.mp4": ("direct", "video"),
            "https://cdn.example.org/vjs.mp4": ("direct", "video"),
        }
        for url, (kind, media_kind) in expected.items():
            self.assertIn(url, by_url)
            self.assertEqual((by_url[url]["kind"], by_url[url]["media_kind"]), (kind, media_kind), url)
        self.assertTrue(any("brightcove" in url for url in by_url))

        oembed_page = """<html><head><title>Rare restored obscure oEmbed film</title>
        <link rel="alternate" type="application/json+oembed" href="/oembed.json">
        </head><body><p>Rare restored obscure oEmbed film page.</p></body></html>"""
        oembed_routes = [
            ("https://example.org/oembed-page", response("https://example.org/oembed-page", oembed_page)),
            ("https://example.org/oembed.json", response(
                "https://example.org/oembed.json",
                json.dumps({
                    "title": "Rare restored obscure oEmbed film",
                    "type": "video",
                    "html": '<iframe src="https://player.vimeo.com/video/888"></iframe>',
                    "url": "https://cdn.example.org/oembed-direct.mp4",
                }),
                "application/json",
            )),
        ]
        oembed_payload, _ = self._run(oembed_routes, seeds=["https://example.org/oembed-page"], depth=0, max_pages=2)
        oembed_by_url = {c["url"]: c for c in oembed_payload["candidates"]}
        self.assertIn("https://player.vimeo.com/video/888", oembed_by_url)
        self.assertEqual(oembed_by_url["https://player.vimeo.com/video/888"]["discovered_via"], "oembed")
        self.assertIn("https://cdn.example.org/oembed-direct.mp4", oembed_by_url)
        self.assertEqual(oembed_by_url["https://cdn.example.org/oembed-direct.mp4"]["discovered_via"], "oembed")
        self.assertEqual(oembed_payload["stats"]["oembed_endpoints_fetched"], 1)
        self.assertIn("https://example.org/oembed.json", oembed_payload["pages"][0]["oembed_urls"])

        sitemap = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
                xmlns:video="http://www.google.com/schemas/sitemap-video/1.1">
          <url>
            <loc>https://example.org/films/quake</loc>
            <video:video>
              <video:title>San Francisco earthquake 1906 restored footage</video:title>
              <video:content_loc>https://cdn.example.org/quake.mp4</video:content_loc>
              <video:player_loc>https://player.vimeo.com/video/999</video:player_loc>
              <video:description>Restored San Francisco earthquake 1906 film</video:description>
            </video:video>
          </url>
        </urlset>"""
        sitemap_routes = [
            ("https://example.org/video-sitemap.xml", response("https://example.org/video-sitemap.xml", sitemap, "application/xml")),
        ]
        sitemap_payload, _ = self._run(
            sitemap_routes,
            query="san francisco earthquake 1906",
            seeds=["https://example.org/video-sitemap.xml"],
            depth=0,
            max_pages=2,
        )
        sitemap_by_url = {c["url"]: c for c in sitemap_payload["candidates"]}
        self.assertIn("https://cdn.example.org/quake.mp4", sitemap_by_url)
        self.assertEqual(sitemap_by_url["https://cdn.example.org/quake.mp4"]["discovered_via"], "sitemap_video")
        self.assertEqual(sitemap_by_url["https://cdn.example.org/quake.mp4"]["kind"], "direct")
        self.assertIn("content_loc", sitemap_by_url["https://cdn.example.org/quake.mp4"]["evidence"])
        self.assertIn("https://player.vimeo.com/video/999", sitemap_by_url)
        self.assertEqual(sitemap_by_url["https://player.vimeo.com/video/999"]["discovered_via"], "sitemap_video")
        self.assertIn("player_loc", sitemap_by_url["https://player.vimeo.com/video/999"]["evidence"])
        self.assertEqual(sitemap_by_url["https://player.vimeo.com/video/999"]["media_kind"], "video")

    def test_render_fallback_and_render_error(self) -> None:
        page = "<html><head><title>Rare restored obscure JS player</title></head><body>Rare restored obscure footage player; no static media.</body></html>"
        routes = [("https://example.org/js", response("https://example.org/js", page))]
        rendered = {
            "title": "Rendered title", "final_url": "https://example.org/js", "rendered": True,
            "candidates": [{"url": "https://cdn.example.org/rendered.mp4", "kind": "direct", "source": "network", "priority": 1, "extension": ".mp4"}],
        }
        with mock.patch.object(discover.browser_fetch, "render_page", return_value=rendered) as renderer:
            payload, _ = self._run(routes, seeds=["https://example.org/js"], depth=0, max_pages=2, render=True)
        self.assertEqual(renderer.call_count, 1)
        self.assertEqual(renderer.call_args.kwargs["backend"], None)
        self.assertTrue(payload["pages"][0]["rendered"])
        self.assertEqual(payload["pages"][0]["title"], "Rendered title")
        self.assertIn("https://cdn.example.org/rendered.mp4", {c["url"] for c in payload["candidates"]})
        self.assertEqual(payload["candidates"][0]["evidence"], "rendered page: network")

        with mock.patch.object(discover.browser_fetch, "render_page", side_effect=RuntimeError("no backend")):
            payload, _ = self._run(routes, seeds=["https://example.org/js"], depth=0, max_pages=2, render=True)
        self.assertEqual(payload["candidates"], [])
        self.assertFalse(payload["pages"][0]["rendered"])
        self.assertEqual(payload["stats"]["render_errors"], 1)
        self.assertIn("no backend", payload["errors"][0]["message"])

    def test_provider_seed_metadata_direct_result_and_errors(self) -> None:
        def fake_provider(config, query, limit, timeout):
            return {
                "name": "brave", "enabled": True, "query": query, "error": None,
                "results": [
                    {"title": "Direct player result", "url": "https://www.youtube.com/watch?v=vid12345", "snippet": "rare clip", "engine": "brave"},
                    {"title": "Page result", "url": "https://example.org/page", "snippet": "archive footage", "engine": "brave"},
                ],
            }

        html_page = "<html><head><title>Page result — rare archive footage</title></head><body>Rare archive footage.<video src='https://cdn.example.org/from-page.mp4'></video></body></html>"
        routes = [("https://example.org/page", response("https://example.org/page", html_page))]
        transport = FakeTransport(routes)
        with mock.patch.object(discover.research, "run_search_provider", side_effect=fake_provider):
            payload = discover.discover_web(
                "rare archive footage",
                provider={"name": "brave", "api_key": "secret-key"},
                search_limit=6,
                queries=1,
                max_pages=4,
                depth=0,
                delay=0,
                transport=transport,
            )
        self.assertEqual(payload["provider"]["name"], "brave")
        self.assertTrue(payload["provider"]["enabled"])
        self.assertEqual(payload["provider"]["results_count"], 2)
        self.assertNotIn("secret-key", json.dumps(payload))
        by_url = {item["url"]: item for item in payload["candidates"]}
        yt = by_url["https://www.youtube.com/watch?v=vid12345"]
        self.assertEqual(yt["discovered_via"], "provider_result")
        self.assertEqual(yt["provider_query"], "rare archive footage")
        self.assertEqual(yt["provider_rank"], 1)
        self.assertEqual(yt["provider_engine"], "brave")
        self.assertEqual(yt["snippet"], "rare clip")
        self.assertEqual(yt["kind"], "embed")
        self.assertIn("https://cdn.example.org/from-page.mp4", by_url)
        page = payload["pages"][0]
        self.assertEqual(page["provider"]["query"], "rare archive footage")
        self.assertEqual(page["seed_title"], "Page result")

    def test_direct_archive_org_page_is_crawled_not_treated_as_player(self) -> None:
        routes = [
            ("https://archive.org/details/demo", response("https://archive.org/details/demo", "<html><head><title>Rare restored obscure archive film</title></head><body>Rare restored obscure footage.<video src='https://archive.org/download/demo/file.mp4'></video></body></html>")),
        ]
        payload, _ = self._run(routes, seeds=["https://archive.org/details/demo"], depth=0, max_pages=2)
        self.assertEqual(len(payload["pages"]), 1)
        self.assertIn("https://archive.org/download/demo/file.mp4", {c["url"] for c in payload["candidates"]})

    def test_topic_gating_rejects_noise_ranks_video_first_and_filters_kind(self) -> None:
        home = """<html><head><title>Home - San Francisco Silent Film Festival</title>
        <meta name="description" content="Film festival home"></head><body>
        <p>San Francisco festival news and tickets.</p>
        <video src="/media/general.mp4"></video>
        <img src="/images/GiantTypewriterAlternate.webp" alt="featured">
        </body></html>"""
        restoration = """<html><head><title>San Francisco Earthquake 1906 restoration</title>
        <meta name="description" content="Restored San Francisco earthquake 1906 films">
        </head><body>
        <a href="/the-general-2/">The General - San Francisco Silent Film Festival</a>
        <a href="/">Home</a>
        <a href="/archive/san-francisco-earthquake-1906">More San Francisco earthquake 1906 footage</a>
        <a href="/category/film-video/">Film/Video category</a>
        <video src="/media/quake-1906.mp4"></video>
        <img src="/images/san-francisco-earthquake-1906.jpg" alt="Ruins after the 1906 San Francisco earthquake">
        <img src="/images/site-banner.jpg" alt="Welcome to our website">
        </body></html>"""
        general = """<html><head><title>The General - San Francisco Silent Film Festival</title></head>
        <body><p>Silent comedy screening in San Francisco.</p>
        <video src="/media/the-general.mp4"></video>
        <img src="/images/General.HERO1_.jpg" alt="The General hero">
        </body></html>"""
        archive_page = """<html><head><title>San Francisco Earthquake 1906 archive footage</title></head>
        <body><p>Rare San Francisco earthquake 1906 footage.</p>
        <iframe src="https://player.vimeo.com/video/424242"></iframe>
        <video src="/media/restored-quake.mp4"></video>
        <img src="/images/San-Francisco-1906-photo.jpg" alt="San Francisco 1906">
        <img src="/images/Harbor-Drift.jpg" alt="Harbor at sunset">
        <a href="/">Return home</a>
        </body></html>"""
        routes = [
            ("https://example.org/home", response("https://example.org/home", home)),
            ("https://example.org/restoration", response("https://example.org/restoration", restoration)),
            ("https://example.org/the-general-2/", response("https://example.org/the-general-2/", general)),
            ("https://example.org/archive/san-francisco-earthquake-1906", response("https://example.org/archive/san-francisco-earthquake-1906", archive_page)),
            ("https://example.org/", response("https://example.org/", home)),
        ]
        payload, transport = self._run(
            routes,
            query="san francisco earthquake 1906",
            seeds=["https://example.org/home", "https://example.org/restoration"],
            depth=1,
            max_pages=6,
        )
        pages = {page["url"]: page for page in payload["pages"]}
        self.assertIn("https://example.org/restoration", pages)
        self.assertIn("https://example.org/archive/san-francisco-earthquake-1906", pages)
        # Irrelevant seed homepage is gated (title/description/body miss 2 of 4 subject terms).
        self.assertFalse(pages["https://example.org/home"]["topic_relevant"])
        self.assertIn("https://example.org/home", {item["url"] for item in payload["skipped"] if item.get("source") == "relevance"})
        # Nav/unrelated links and root homepage are not followed.
        self.assertNotIn("https://example.org/the-general-2/", pages)
        self.assertNotIn("https://example.org/", transport.urls()[2:])
        self.assertFalse(any("category/film-video" in url for url in transport.urls()))
        by_url = {c["url"]: c for c in payload["candidates"]}
        self.assertIn("https://example.org/media/quake-1906.mp4", by_url)
        self.assertIn("https://example.org/media/restored-quake.mp4", by_url)
        self.assertIn("https://player.vimeo.com/video/424242", by_url)
        self.assertIn("https://example.org/images/san-francisco-earthquake-1906.jpg", by_url)
        self.assertIn("https://example.org/images/San-Francisco-1906-photo.jpg", by_url)
        for noisy in (
            "https://example.org/media/general.mp4",
            "https://example.org/media/the-general.mp4",
            "https://example.org/images/GiantTypewriterAlternate.webp",
            "https://example.org/images/General.HERO1_.jpg",
            "https://example.org/images/Harbor-Drift.jpg",
            "https://example.org/images/site-banner.jpg",
        ):
            self.assertNotIn(noisy, by_url)
        # Video/player candidates outrank images even when an image has a strong score.
        ordered = payload["candidates"]
        first_image = next(i for i, item in enumerate(ordered) if item.get("media_kind") == "image")
        last_video = max(i for i, item in enumerate(ordered) if item.get("media_kind") == "video")
        self.assertLess(last_video, first_image)
        self.assertEqual(payload["stats"]["pages_irrelevant"], 1)

        video_payload, _ = self._run(
            routes,
            query="san francisco earthquake 1906",
            seeds=["https://example.org/restoration"],
            depth=1,
            max_pages=4,
            kind="video",
        )
        self.assertEqual(video_payload["limits"]["kind"], "video")
        self.assertTrue(video_payload["candidates"])
        self.assertTrue(all(c.get("media_kind") == "video" for c in video_payload["candidates"]))
        self.assertFalse(any("/images/" in c["url"] for c in video_payload["candidates"]))

        image_payload, _ = self._run(
            routes,
            query="san francisco earthquake 1906",
            seeds=["https://example.org/restoration"],
            depth=0,
            max_pages=2,
            kind="image",
        )
        self.assertTrue(image_payload["candidates"])
        self.assertTrue(all(c.get("media_kind") == "image" for c in image_payload["candidates"]))

    def test_direct_candidate_validation_rejects_404_and_html_and_keeps_media(self) -> None:
        page = """<html><head><title>Rare archive footage</title></head><body>
        <video src="/media/good.mp4"></video>
        <video src="/media/fake.mp4"></video>
        <a href="https://example.org/missing.mp4">missing rare archive footage download</a>
        </body></html>"""
        routes = [
            ("https://example.org/post", response("https://example.org/post", page)),
            ("https://example.org/media/good.mp4", response("https://example.org/media/good.mp4", "", "video/mp4")),
            ("https://example.org/media/fake.mp4", response("https://example.org/media/fake.mp4", "<html>challenge</html>", "text/html")),
            ("https://example.org/missing.mp4", not_found("https://example.org/missing.mp4", 404)),
        ]
        payload, transport = self._run(
            routes,
            query="rare archive footage",
            seeds=["https://example.org/post", "https://example.org/missing.mp4"],
            depth=0,
            max_pages=3,
        )
        by_url = {item["url"]: item for item in payload["candidates"]}
        self.assertIn("https://example.org/media/good.mp4", by_url)
        self.assertEqual(by_url["https://example.org/media/good.mp4"]["validation"]["status"], "valid")
        self.assertNotIn("https://example.org/media/fake.mp4", by_url)
        self.assertNotIn("https://example.org/missing.mp4", by_url)
        invalid = [item for item in payload["skipped"] if item.get("source") == "validation"]
        invalid_urls = {item["url"] for item in invalid}
        self.assertEqual(invalid_urls, {"https://example.org/media/fake.mp4", "https://example.org/missing.mp4"})
        self.assertTrue(any("404" in str(item.get("reason")) for item in invalid if item["url"].endswith("missing.mp4")))
        self.assertTrue(any("not media" in str(item.get("reason")) for item in invalid if item["url"].endswith("fake.mp4")))
        self.assertEqual(payload["stats"]["validation_invalid"], 2)
        # HEAD validation was used; no page body was fetched for the direct media URLs.
        head_urls = {call["url"] for call in transport.calls if call["method"] == "HEAD"}
        self.assertIn("https://example.org/media/good.mp4", head_urls)
        self.assertIn("https://example.org/media/fake.mp4", head_urls)
        self.assertIn("https://example.org/missing.mp4", head_urls)

    def test_validation_falls_back_to_range_get_when_head_is_rejected(self) -> None:
        def reject_head(url):
            # Simulate a CDN that rejects HEAD with 405, then serves a valid Range GET.
            raise research.FetchError("HTTP 405 Method Not Allowed", status=405)

        class MethodAwareTransport(FakeTransport):
            def __call__(self, url, *, accept=None, timeout=15, max_bytes=3_000_000, method="GET", range_bytes=False):
                if method == "HEAD" and url.endswith("clip.mp4"):
                    self.calls.append({"url": url, "method": method, "range_bytes": False})
                    return reject_head(url)
                return super().__call__(url, accept=accept, timeout=timeout, max_bytes=max_bytes, method=method, range_bytes=range_bytes)

        transport = MethodAwareTransport([
            ("https://cdn.example.org/clip.mp4", lambda url, **kw: response(url, "", "video/mp4", bytes=0)),
        ])
        payload = discover.discover_web(
            "rare clip", seed_urls=["https://cdn.example.org/clip.mp4"], use_provider=False,
            max_pages=1, depth=0, delay=0, transport=transport,
        )
        candidate = payload["candidates"][0]
        self.assertEqual(candidate["validation"]["status"], "valid")
        self.assertEqual(candidate["validation"]["method"], "GET range")
        self.assertTrue(any(call.get("range_bytes") for call in transport.calls))

    def test_archive_details_embed_ui_badge_and_variant_dedupe(self) -> None:
        page = """<html><head><title>After the San Francisco Earthquake 1906</title></head><body>
        <a href="/details/MyFilm/earthquake.mp4">earthquake details mp4</a>
        <a href="/embed/MyFilm/earthquake.mp4">earthquake embed player</a>
        <a href="/download/MyFilm/earthquake.mp4">earthquake download mp4</a>
        <a href="/download/MyFilm/earthquake_512kb.mp4">earthquake 512kb mp4</a>
        <a href="/download/MyFilm/earthquake.ogv">earthquake ogv</a>
        <img src="https://archive.org/images/cc/by.png" alt="CC BY badge">
        <img src="https://archive.org/images/cc/by-sa.png" alt="CC BY-SA badge">
        </body></html>"""
        routes = [
            ("https://archive.org/details/MyFilm", response("https://archive.org/details/MyFilm", page)),
        ]
        payload, _transport = self._run(
            routes,
            query="san francisco earthquake 1906",
            seeds=["https://archive.org/details/MyFilm", "https://archive.org/embed/MyFilm/earthquake.mp4"],
            depth=0,
            max_pages=2,
        )
        urls = {item["url"]: item for item in payload["candidates"]}
        # Archive /details/<file>.mp4 is never promoted to a direct media candidate.
        self.assertFalse(any("/details/" in url for url in urls))
        # /embed/ URLs become iframe/player leads instead of direct downloads.
        embed = urls["https://archive.org/embed/MyFilm/earthquake.mp4"]
        self.assertEqual(embed["kind"], "iframe")
        self.assertEqual(embed["media_kind"], "video")
        archive_downloads = [item for url, item in urls.items() if "/download/" in url]
        self.assertEqual(len(archive_downloads), 1)
        merged = archive_downloads[0]
        self.assertEqual(merged["archive_identifier"], "MyFilm")
        self.assertEqual(merged["archive_file"], "earthquake")
        variant_urls = {item["url"] for item in merged.get("variants") or []}
        all_download_urls = {
            "https://archive.org/download/MyFilm/earthquake.mp4",
            "https://archive.org/download/MyFilm/earthquake_512kb.mp4",
            "https://archive.org/download/MyFilm/earthquake.ogv",
        }
        self.assertEqual({merged["url"]} | variant_urls, all_download_urls)
        self.assertEqual(len(variant_urls), 2)
        # License/CC badge UI images are not media candidates.
        self.assertFalse(any("/images/cc/" in url for url in urls))

    def test_feed_and_sitemap_endpoints_have_separate_budget_and_filter_boilerplate(self) -> None:
        page = """<html><head><title>Rare rocket archive</title>
        <link rel="alternate" type="application/rss+xml" href="/feed/">
        <link rel="sitemap" href="/sitemap.xml">
        </head><body>
        <a href="/hello-world/">Hello world rocket test post</a>
        <a href="/lorem-ipsum-dolor/">Lorem ipsum rocket placeholder</a>
        <a href="/rocket-footage">more rare rocket footage</a>
        </body></html>"""
        feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>Rare rocket feed</title>
        <item><title>Hello world!</title><link>https://example.org/hello-world/</link></item>
        <item><title>Lorem ipsum dolor sit amet</title><link>https://example.org/lorem-ipsum/</link></item>
        <item><title>Rare rocket launch footage</title><link>https://example.org/rocket-launch</link>
        <enclosure url="https://cdn.example.org/rocket-launch.mp4" type="video/mp4"/></item>
        </channel></rss>"""
        sitemap = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://example.org/hello-world/</loc></url>
        <url><loc>https://example.org/rocket-pad-footage</loc><title>Rare rocket pad footage</title></url>
        </urlset>"""
        routes = [
            ("https://example.org/home", response("https://example.org/home", page)),
            ("https://example.org/feed/", response("https://example.org/feed/", feed, "application/rss+xml")),
            ("https://example.org/sitemap.xml", response("https://example.org/sitemap.xml", sitemap, "application/xml")),
            ("https://example.org/rocket-launch", response("https://example.org/rocket-launch", "<html><body><video src='/launch.mp4'></video></body></html>")),
            ("https://example.org/rocket-pad-footage", response("https://example.org/rocket-pad-footage", "<html><body><video src='/pad.mp4'></video></body></html>")),
            ("https://example.org/rocket-footage", response("https://example.org/rocket-footage", "<html><body><video src='/more.mp4'></video></body></html>")),
        ]
        # One HTML page budget: seed + feed + sitemap endpoints still all fetch.
        payload, _transport = self._run(
            routes,
            query="rare rocket footage",
            seeds=["https://example.org/home", "https://example.org/feed/", "https://example.org/sitemap.xml"],
            depth=0,
            max_pages=1,
        )
        stats = payload["stats"]
        self.assertEqual(stats["html_pages_fetched"], 1)
        self.assertEqual(stats["feed_endpoints_fetched"], 1)
        self.assertEqual(stats["sitemap_endpoints_fetched"], 1)
        self.assertEqual(stats["pages_fetched"], 3)
        fetched = {page["url"] for page in payload["pages"]}
        self.assertEqual(fetched, {"https://example.org/home", "https://example.org/feed/", "https://example.org/sitemap.xml"})
        candidates = {item["url"] for item in payload["candidates"]}
        self.assertIn("https://cdn.example.org/rocket-launch.mp4", candidates)
        # Boilerplate pages are never queued even when query terms appear in their anchor text.
        skipped_urls = {item.get("url") for item in payload["skipped"]}
        self.assertFalse(any("hello-world" in str(url) or "lorem-ipsum" in str(url) for url in fetched | skipped_urls))

        # Depth 1: boilerplate links/feed items are filtered; relevant feed item + sitemap URL queue.
        payload2, transport2 = self._run(
            routes,
            query="rare rocket footage",
            seeds=["https://example.org/home", "https://example.org/feed/", "https://example.org/sitemap.xml"],
            depth=1,
            max_pages=4,
        )
        urls_requested = transport2.urls()
        self.assertFalse(any("hello-world" in url or "lorem-ipsum" in url for url in urls_requested))
        candidates2 = {item["url"] for item in payload2["candidates"]}
        self.assertIn("https://cdn.example.org/rocket-launch.mp4", candidates2)
        self.assertIn("https://example.org/pad.mp4", candidates2)
        self.assertIn("https://example.org/more.mp4", candidates2)
        self.assertEqual(payload2["stats"]["html_pages_fetched"], 4)

    def test_render_markdown_includes_provider_candidates_pages_and_errors(self) -> None:
        payload = {
            "query": "rare film",
            "provider": {"name": "searxng", "configured": True, "enabled": True, "results_count": 2, "queries": [{"query": "q"}], "errors": [], "note": None},
            "seeds": [{"url": "https://example.org/a"}],
            "pages": [{"url": "https://example.org/a", "final_url": "https://example.org/a", "title": "A page", "depth": 0, "kind": "page", "embedded_candidates": 1, "links_queued": 0, "description": "A desc"}],
            "candidates": [{"rank": 1, "url": "https://cdn.example.org/a.mp4", "kind": "direct", "media_kind": "video", "title": "A clip", "score": 4.2, "confidence": 0.71, "discovered_via": "embedded", "evidence": "og:video", "page_url": "https://example.org/a", "page_title": "A page", "reason": "embedded; matched", "provider_query": "q", "provider_rank": 1, "engine": "searxng"}],
            "errors": [{"source": "fetch", "url": "https://bad.example/", "message": "HTTP 403"}],
            "skipped": [{"url": "https://skip.example/", "reason": "robots.txt"}],
            "stats": {"seed_urls": 1, "pages_fetched": 1},
        }
        markdown = discover.render_markdown(payload)
        for needle in ("Open-web discovery — rare film", "searxng", "A clip", "https://cdn.example.org/a.mp4", "A page", "HTTP 403", "robots.txt", "Discovery is evidence"):
            self.assertIn(needle, markdown)
        empty = discover.render_markdown({"query": None, "provider": {}, "pages": [], "candidates": [], "errors": [], "skipped": [], "stats": {}, "seeds": []})
        self.assertIn("_No media candidates found._", empty)


    def test_player_iframe_validation_nested_embed_and_video_ranking(self) -> None:
        page = """<html><head><title>Rare rocket launch 1968 footage</title></head><body>
        <p>Rare rocket launch 1968 restored footage with direct media and players.</p>
        <video src="/media/direct.mp4"></video>
        <iframe src="https://player.vimeo.com/video/555"></iframe>
        <iframe src="https://example.org/embed/blocked/"></iframe>
        <iframe src="https://example.org/embed/private/"></iframe>
        <iframe src="https://example.org/embed/good/"></iframe>
        </body></html>"""
        blocked = """<html><head><title>Just a moment...</title></head><body>Checking your browser before accessing</body></html>"""
        good = """<html><head><title>Rocket launch embed</title></head><body>
        <video src="/media/nested.mp4"></video></body></html>"""
        routes = [
            ("https://example.org/rocket", response("https://example.org/rocket", page)),
            (
                "https://player.vimeo.com/video/555",
                research.FetchError("HTTP 401 Unauthorized: login required", status=401),
            ),
            ("https://example.org/embed/blocked/", response("https://example.org/embed/blocked/", blocked)),
            (
                "https://example.org/embed/private/",
                research.FetchError("HTTP 401 Unauthorized: login required", status=401),
            ),
            ("https://example.org/embed/good/", response("https://example.org/embed/good/", good)),
        ]
        payload, _transport = self._run(
            routes,
            query="rare rocket launch 1968",
            seeds=["https://example.org/rocket"],
            depth=0,
            max_pages=2,
        )
        by_url = {item["url"]: item for item in payload["candidates"]}
        direct = by_url["https://example.org/media/direct.mp4"]
        self.assertTrue(direct["validation"]["ok"])
        self.assertEqual(direct["kind"], "direct")
        nested = by_url["https://example.org/media/nested.mp4"]
        self.assertEqual(nested["discovered_via"], "embed_page")
        self.assertEqual(nested["resolved_from_embed_page"], "https://example.org/embed/good/")
        self.assertTrue(nested["validation"]["ok"])
        for url, expected in (
            ("https://player.vimeo.com/video/555", "login_gated"),
            ("https://example.org/embed/blocked/", "blocked"),
            ("https://example.org/embed/private/", "login_gated"),
        ):
            item = by_url[url]
            self.assertEqual(item["availability"], expected)
            self.assertEqual(item["validation"]["status"], expected)
            self.assertFalse(item["validation"]["ok"])
            self.assertFalse(item["downloadable"])
            self.assertIn("kept as lead", item["note"])
        good_iframe = by_url["https://example.org/embed/good/"]
        self.assertEqual(good_iframe["availability"], "available")
        self.assertTrue(good_iframe["validation"]["ok"])
        self.assertTrue(by_url["https://example.org/embed/good/"]["downloadable"])
        # Validated direct/stream media (including nested embed media) rank above iframes.
        ordered_urls = [item["url"] for item in payload["candidates"]]
        iframe_positions = [
            i for i, url in enumerate(ordered_urls)
            if by_url[url]["kind"] in ("iframe", "embed")
        ]
        validated_positions = [
            i for i, url in enumerate(ordered_urls)
            if by_url[url]["kind"] in ("direct", "stream") and (by_url[url].get("validation") or {}).get("ok")
        ]
        self.assertTrue(validated_positions and iframe_positions)
        self.assertLess(max(validated_positions), min(iframe_positions), ordered_urls)
        stats = payload["stats"]
        self.assertEqual(stats["validated_player_candidates"], 4)
        self.assertEqual(stats["player_validation_blocked"], 3)
        self.assertEqual(stats["embed_pages_inspected"], 1)
        self.assertEqual(stats["embed_page_candidates"], 1)

    def test_explicit_feed_link_is_fetched_at_depth_zero(self) -> None:
        page = """<html><head><title>Rare rocket launch 1968 footage</title>
        <link rel="alternate" type="application/rss+xml" href="/feed.xml">
        </head><body><p>Rare rocket launch 1968 restored footage.</p></body></html>"""
        feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>Rare rocket launch feed</title>
        <item><title>Rare rocket launch 1968 film</title><link>https://example.org/rocket-item</link>
        <enclosure url="https://cdn.example.org/rocket1968.mp4" type="video/mp4"/></item>
        </channel></rss>"""
        routes = [
            ("https://example.org/home", response("https://example.org/home", page)),
            ("https://example.org/feed.xml", response("https://example.org/feed.xml", feed, "application/rss+xml")),
        ]
        payload, _transport = self._run(
            routes,
            query="rare rocket launch 1968",
            seeds=["https://example.org/home"],
            depth=0,
            max_pages=1,
        )
        self.assertEqual(payload["stats"]["feed_endpoints_fetched"], 1)
        self.assertEqual(payload["stats"]["html_pages_fetched"], 1)
        pages = {item["url"]: item for item in payload["pages"]}
        self.assertIn("https://example.org/feed.xml", pages)
        candidates = {item["url"] for item in payload["candidates"]}
        self.assertIn("https://cdn.example.org/rocket1968.mp4", candidates)

class DefaultTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        body_html = gzip.compress(b"<html><head><title>Rare clip</title></head><body>Rare clip.<video src='/clip.mp4'></video></body></html>")
        routes = {
            "/robots.txt": (404, "text/plain", b"not found", {}),
            "/page": (200, "text/html; charset=utf-8", body_html, {"Content-Encoding": "gzip"}),
            "/clip.mp4": (200, "video/mp4", b"x" * 200000, {}),
            "/media": (200, "video/mp4", b"x" * 200000, {}),
            "/media-size": (200, "video/mp4", b"x" * 200000, {}),
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _headers(self, send_body=True):
                status, ctype, body, extra = routes.get(self.path, (404, "text/plain", b"no", {}))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                if send_body:
                    self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                self._headers(send_body=True)

            def do_HEAD(self):  # noqa: N802
                self._headers(send_body=False)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_default_transport_media_and_gzip_and_discover_loopback(self) -> None:
        page = discover.default_http_transport(self.base + "/page")
        self.assertEqual(page["content_type"], "text/html")
        self.assertFalse(page["truncated"])
        self.assertIn("clip.mp4", page["text"])
        media = discover.default_http_transport(self.base + "/media", max_bytes=1024)
        self.assertEqual(media["content_type"], "video/mp4")
        self.assertEqual(media["text"], "")
        self.assertEqual(media["bytes"], 0)
        with self.assertRaises(research.FetchError) as ctx:
            discover.default_http_transport(self.base + "/missing")
        self.assertEqual(ctx.exception.status, 404)

        payload = discover.discover_web(
            "rare clip", seed_urls=[self.base + "/page"], use_provider=False,
            max_pages=2, depth=0, delay=0,
        )
        self.assertEqual(payload["errors"], [])
        self.assertIn(self.base + "/clip.mp4", {c["url"] for c in payload["candidates"]})
        # 404 robots.txt is treated as allow-all, not as an error.
        self.assertFalse(any(error.get("source") == "fetch" for error in payload["errors"]))

    def test_default_transport_rejects_403_and_timeout_cleanly(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):  # noqa: N802
                self.send_response(403)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"forbidden")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}/blocked"
        try:
            with self.assertRaises(research.FetchError) as ctx:
                discover.default_http_transport(url, timeout=5)
            self.assertEqual(ctx.exception.status, 403)
            self.assertIn("not bypassed", str(ctx.exception))
        finally:
            server.shutdown()
            server.server_close()


class DiscoverCliTests(unittest.TestCase):
    def _run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = sa.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_search_provider_status_lists_env_names_without_secrets(self) -> None:
        status = discover.search_provider_status({
            "SOURCE_ANYTHING_GOOGLE_CSE_KEY": "secret-google",
            "SOURCE_ANYTHING_GOOGLE_CSE_CX": "cx-value",
            "SOURCE_ANYTHING_GDELT": "1",
        })
        self.assertEqual(status["active"], "google_cse")
        self.assertIn("google_cse", status["configured"])
        self.assertIn("gdelt", status["configured"])
        self.assertIn("brave", status["unconfigured"])
        self.assertNotIn("secret-google", json.dumps(status))
        self.assertIn("SOURCE_ANYTHING_GOOGLE_CSE_CX", status["providers"]["google_cse"]["env"][1])
        self.assertIn("SOURCE_ANYTHING_GDELT", status["providers"]["gdelt"]["env"][0])
        aggressive = discover.search_provider_status({})
        self.assertFalse(aggressive["providers"]["aggressive"]["configured"])
        self.assertTrue(any("--aggressive" in item for item in aggressive["providers"]["aggressive"]["env"]))

    def test_handoff_selection_and_mocked_preview_download(self) -> None:
        payload = {
            "query": "rare rocket launch",
            "candidates": [
                {"url": "https://example.org/blocked", "kind": "iframe", "media_kind": "video", "downloadable": False, "availability": "blocked", "validation": {"ok": False, "status": "blocked"}},
                {"url": "https://example.org/vimeo", "kind": "iframe", "media_kind": "video", "downloadable": False, "availability": "login_gated", "validation": {"ok": False, "status": "login_gated"}},
                {"url": "https://example.org/hls/index.m3u8", "kind": "stream", "media_kind": "video", "downloadable": True, "validation": {"ok": True, "status": "valid"}},
                {"url": "https://example.org/clip.mp4", "kind": "direct", "media_kind": "video", "downloadable": True, "validation": {"ok": True, "status": "valid"}},
                {"url": "https://example.org/still.jpg", "kind": "direct", "media_kind": "image", "downloadable": True, "validation": {"ok": True, "status": "valid"}},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            calls = {"preview": [], "download": []}
            def fake_preview(target, out_dir, **kwargs):
                calls["preview"].append((target, Path(out_dir), kwargs))
                return {"target": target, "kind": "direct_url", "visual": {"frame_count": 2}, "error": None, "contact_sheet": "sheet.jpg"}
            def fake_download(url, out_dir, **kwargs):
                calls["download"].append((url, Path(out_dir), kwargs))
                path = Path(out_dir) / "clip.mp4"
                path.write_bytes(b"media")
                return [{"entry": {"file": "clip.mp4", "title": "Clip"}, "path": str(path)}]
            with mock.patch.object(sa, "_preview_target", side_effect=fake_preview), mock.patch.object(
                sa, "download_any", side_effect=fake_download
            ), mock.patch.object(sa, "_attach_visual_evidence") as attach, mock.patch.object(
                sa, "write_manifest", return_value=(Path(tmp) / "sources.json", Path(tmp) / "CREDITS.md")
            ) as manifest, contextlib.redirect_stderr(io.StringIO()):
                handoff = sa._run_discover_handoff(
                    payload, preview_n=2, download_n=1, out_dir=tmp, query="rare rocket launch"
                )
            self.assertEqual([x[0] for x in calls["preview"]], [
                "https://example.org/hls/index.m3u8", "https://example.org/clip.mp4",
            ])
            self.assertEqual([x[0] for x in calls["download"]], ["https://example.org/hls/index.m3u8"])
            self.assertEqual([item["url"] for item in handoff["selected"]], [
                "https://example.org/hls/index.m3u8", "https://example.org/clip.mp4",
            ])
            self.assertEqual(len(handoff["previews"]), 2)
            self.assertEqual(len(handoff["downloads"]), 1)
            self.assertEqual(handoff["errors"], [])
            self.assertTrue(handoff["download_dir"].endswith("downloads"))
            self.assertTrue(handoff["preview_dir"].endswith("previews"))
            self.assertFalse(calls["download"][0][2]["embedded"])
            attach.assert_called_once()
            manifest.assert_called_once()

    def test_cli_handoff_passthrough_and_validation(self) -> None:
        fake_payload = {
            "query": "q", "provider": {"name": None, "configured": False, "enabled": False, "errors": [], "queries": []},
            "seeds": [{"url": "https://example.org"}], "pages": [{"url": "https://example.org", "title": "Q"}],
            "candidates": [{"url": "https://example.org/clip.mp4", "kind": "direct", "media_kind": "video", "downloadable": True, "validation": {"ok": True, "status": "valid"}}],
            "errors": [], "skipped": [], "stats": {},
        }
        with mock.patch.object(sa.discover, "provider_config", return_value={"name": "searxng", "base_url": "https://searx.example.org"}), mock.patch.object(
            sa.discover, "discover_web", return_value=fake_payload
        ) as run, mock.patch.object(sa, "_run_discover_handoff", return_value={"selected": [], "previews": [], "downloads": [], "errors": []}) as handoff:
            code, stdout, _stderr = self._run_main([
                "discover", "q", "--preview", "1", "--download", "1", "--out", "/tmp/handoff-test", "--json",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(json.loads(stdout)["handoff"]["selected"], [])
        self.assertEqual((handoff.call_args.kwargs["preview_n"], handoff.call_args.kwargs["download_n"]), (1, 1))
        self.assertEqual(handoff.call_args.kwargs["out_dir"], "/tmp/handoff-test")
        with mock.patch.object(sa.discover, "discover_web") as not_run, contextlib.redirect_stderr(io.StringIO()):
            code, _stdout, _stderr = self._run_main(["discover", "q", "--preview", "11"])
        self.assertEqual(code, 2)
        not_run.assert_not_called()

    def test_discover_help_and_parser_defaults(self) -> None:
        parser = sa.build_parser()
        args = parser.parse_args(["discover", "rare", "footage"])
        self.assertEqual(args.func, sa.cmd_discover)
        self.assertEqual(args.query, ["rare", "footage"])
        self.assertEqual(args.limit, discover.DEFAULT_SEARCH_LIMIT)
        self.assertEqual(args.queries, discover.DEFAULT_QUERIES)
        self.assertEqual(args.max_pages, discover.DEFAULT_MAX_PAGES)
        self.assertEqual(args.depth, discover.DEFAULT_DEPTH)
        self.assertFalse(args.same_site)
        self.assertFalse(args.render)
        self.assertFalse(args.no_provider)
        self.assertEqual(args.kind, "all")
        self.assertEqual(args.preview, 0)
        self.assertEqual(args.download, 0)
        self.assertIsNone(args.out)
        self.assertEqual(parser.parse_args(["discover", "x", "--kind", "video"]).kind, "video")
        self.assertEqual(parser.parse_args(["discover", "x", "--media", "image"]).kind, "image")
        custom = parser.parse_args([
            "discover", "--url", "https://example.org/a", "--url-file", "urls.txt", "--limit", "20",
            "--queries", "4", "--max-pages", "30", "--depth", "2", "--same-site", "--render",
            "--render-backend", "playwright", "--no-provider", "--timeout", "8", "--delay", "0",
            "--kind", "video", "--site", "archive.org", "--filetype", "mp4,webm",
            "--after", "2020-01-01", "--before", "2026-12-31", "--lang", "fr", "--aggressive",
            "--preview", "2", "--download", "3", "--out", "handoff-out", "--json",
        ])
        self.assertEqual(custom.url, ["https://example.org/a"])
        self.assertEqual(custom.url_file, ["urls.txt"])
        self.assertEqual((custom.limit, custom.queries, custom.max_pages, custom.depth), (20, 4, 30, 2))
        self.assertTrue(custom.same_site and custom.render and custom.no_provider and custom.json)
        self.assertEqual(custom.render_backend, "playwright")
        self.assertEqual(custom.kind, "video")
        self.assertEqual(custom.site, ["archive.org"])
        self.assertEqual(custom.filetype, ["mp4,webm"])
        self.assertEqual((custom.after, custom.before, custom.lang), ("2020-01-01", "2026-12-31", "fr"))
        self.assertTrue(custom.aggressive)
        self.assertEqual((custom.preview, custom.download, custom.out), (2, 3, "handoff-out"))

    def test_cli_no_query_or_provider_exits_two_with_guidance(self) -> None:
        code, _stdout, stderr = self._run_main(["discover"])
        self.assertEqual(code, 2)
        self.assertIn("--url/--url-file", stderr)
        with mock.patch.object(sa.discover, "provider_config", return_value=None):
            code, _stdout, stderr = self._run_main(["discover", "rare", "film", "--json"])
        self.assertEqual(code, 2)
        self.assertIn("No search provider configured", stderr)
        for hint in (
            "SOURCE_ANYTHING_SEARXNG_URL", "SOURCE_ANYTHING_GOOGLE_CSE_KEY",
            "SOURCE_ANYTHING_GOOGLE_CSE_CX", "SOURCE_ANYTHING_COMMONCRAWL_INDEX",
            "SOURCE_ANYTHING_GDELT=1", "SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL",
            "doctor --check-search",
        ):
            self.assertIn(hint, stderr)

    def test_cli_file_urls_and_payload_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            url_file = Path(tmp) / "hits.txt"
            url_file.write_text("https://example.org/page\nhttps://example.org/clip.mp4\n", encoding="utf-8")
            fake_payload = {
                "query": "rare film", "provider": {"name": None, "configured": False, "enabled": False, "queries": [], "results_count": 0, "errors": [], "note": "No provider"},
                "seeds": [], "pages": [{"url": "https://example.org/page", "title": "Page"}],
                "candidates": [], "errors": [], "skipped": [], "stats": {"seed_urls": 2},
            }
            with mock.patch.object(sa.discover, "discover_web", return_value=dict(fake_payload)) as run, mock.patch.object(
                sa.discover, "provider_config", return_value=None
            ):
                code, stdout, stderr = self._run_main([
                    "discover", "rare", "film", "--url-file", str(url_file), "--no-provider", "--json",
                    "--limit", "12", "--queries", "2", "--max-pages", "8", "--depth", "2", "--same-site",
                    "--timeout", "6", "--delay", "0", "--render", "--render-backend", "obscura",
                ])
            self.assertEqual(code, 0, stderr)
            payload = json.loads(stdout)
            self.assertEqual(payload["query"], "rare film")
            args, kwargs = run.call_args
            self.assertEqual(args[0], "rare film")
            self.assertFalse(kwargs["use_provider"])
            self.assertEqual(kwargs["provider"], None)
            self.assertEqual(kwargs["search_limit"], 12)
            self.assertEqual(kwargs["queries"], 2)
            self.assertEqual(kwargs["max_pages"], 8)
            self.assertEqual(kwargs["depth"], 2)
            self.assertTrue(kwargs["same_site_only"])
            self.assertTrue(kwargs["render"])
            self.assertEqual(kwargs["render_backend"], "obscura")
            self.assertEqual(kwargs["kind"], "all")
            self.assertEqual(kwargs["sites"], [])
            self.assertEqual(kwargs["filetypes"], [])
            self.assertEqual(kwargs["aggressive"], False)
            self.assertEqual([seed["url"] for seed in kwargs["seed_entries"]], ["https://example.org/page", "https://example.org/clip.mp4"])
            self.assertEqual(kwargs["seed_entries"][0]["source"], "url_file")

    def test_cli_validation_and_bad_url_and_render_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "ok.txt"
            good.write_text("https://example.org/a\n", encoding="utf-8")
            code, _stdout, stderr = self._run_main(["discover", "--url-file", str(good), "--no-provider", "--limit", "0"])
            self.assertEqual(code, 2)
            self.assertIn("--limit", stderr)
            code, _stdout, stderr = self._run_main(["discover", "--url-file", str(good), "--no-provider", "--depth", "3"])
            self.assertEqual(code, 2)
            self.assertIn("--depth", stderr)
            code, _stdout, stderr = self._run_main(["discover", "--url-file", str(good), "--no-provider", "--timeout", "0"])
            self.assertEqual(code, 2)
            self.assertIn("--timeout", stderr)
            fake_payload = {"query": "rare film", "provider": {}, "seeds": [], "pages": [], "candidates": [], "errors": [], "skipped": [], "stats": {}}
            with mock.patch.object(sa.discover, "discover_web", return_value=dict(fake_payload)):
                code, stdout, stderr = self._run_main([
                    "discover", "rare film", "--url", "ftp://bad.example/x", "--url", "https://example.org/a",
                    "--no-provider", "--json",
                ])
            self.assertEqual(code, 1)
            payload = json.loads(stdout)
            self.assertTrue(any("must start with http" in error["message"] for error in payload["errors"]))
            code, _stdout, stderr = self._run_main(["discover", "rare film", "--no-provider"])
            self.assertEqual(code, 2)
            self.assertIn("--no-provider requires seed URLs", stderr)
            with mock.patch.object(sa.discover, "discover_web", return_value=dict(fake_payload, pages=[{"url": "https://example.org/a", "title": "A"}])):
                code, stdout, stderr = self._run_main(["discover", "--url-file", str(good), "--no-provider"])
            self.assertEqual(code, 0, stderr)
            self.assertIn("Open-web discovery", stdout)
            with mock.patch.object(sa.discover, "discover_web", return_value=dict(fake_payload, pages=[{"url": "https://example.org/a", "title": "A"}])) as run_recipe, mock.patch.object(
                sa.discover, "provider_config", return_value=None
            ):
                code, _stdout, stderr = self._run_main([
                    "discover", "rare film", "--site", "archive.org", "--filetype", "mp4",
                    "--after", "2020-01-01", "--lang", "fr", "--aggressive", "--json",
                ])
            self.assertEqual(code, 0, stderr)
            kwargs = run_recipe.call_args.kwargs
            self.assertEqual(kwargs["sites"], ["archive.org"])
            self.assertEqual(kwargs["filetypes"], ["mp4"])
            self.assertEqual((kwargs["after"], kwargs["lang"], kwargs["aggressive"]), ("2020-01-01", "fr", True))
            self.assertIsNone(kwargs["provider"])

    def test_cli_provider_payload_and_error_exit(self) -> None:
        with mock.patch.object(sa.discover, "provider_config", return_value={"name": "searxng", "base_url": "https://searx.example.org"}), mock.patch.object(
            sa.discover, "discover_web", return_value={"query": "q", "provider": {"name": "searxng", "configured": True, "enabled": True, "errors": [], "queries": []}, "seeds": [{"url": "https://example.org"}], "pages": [], "candidates": [], "errors": [], "skipped": [], "stats": {}}
        ) as run:
            code, stdout, _stderr = self._run_main(["discover", "q", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.kwargs["provider"]["name"], "searxng")
        self.assertEqual(json.loads(stdout)["query"], "q")


if __name__ == "__main__":
    unittest.main()

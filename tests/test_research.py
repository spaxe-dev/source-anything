#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for research.py and its sa.py integration (stdlib only, no network)."""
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
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import research  # noqa: E402
import sa  # noqa: E402


# --------------------------------------------------------------------------
# Mock HTTP fixtures
# --------------------------------------------------------------------------

def make_response(url, body="", content_type="text/html", status=200, final_url=None):
    """Build a response dict in the shape Fetcher / _http_request returns."""
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
        content_type = "application/json"
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace")
    else:
        text = str(body)
    return {
        "status": status,
        "final_url": final_url or url,
        "content_type": content_type,
        "text": text,
        "bytes": len(text.encode("utf-8")),
        "truncated": False,
    }


def http_error(status, url="https://example.test/"):
    detail = f"HTTP {status} test error ({url})"
    if status in (401, 403, 407, 429, 451):
        detail += ": access blocked, rate-limited or behind a challenge; not bypassed"
    return research.FetchError(detail, status=status)


class FakeWeb:
    """In-memory transport patched over research._http_request."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls = []

    def __call__(self, url, *, method="GET", data=None, headers=None, timeout=10.0, max_bytes=2_500_000, truncate=False):
        self.calls.append({"url": url, "method": method, "data": data, "headers": dict(headers or {})})
        for matcher, handler in self.routes:
            if callable(matcher):
                matched = matcher(url, method)
            elif matcher.endswith("*"):
                matched = url.startswith(matcher[:-1])
            else:
                matched = url == matcher
            if not matched:
                continue
            value = handler(url, method=method, data=data, headers=dict(headers or {})) if callable(handler) else handler
            if isinstance(value, Exception):
                raise value
            return value
        raise http_error(404, url)

    def urls(self):
        return [call["url"] for call in self.calls]


def is_wiki_search(url, method="GET"):
    return "en.wikipedia.org/w/api.php" in url and "list=search" in url


def is_wiki_page(url, method="GET"):
    return "en.wikipedia.org/w/api.php" in url and "list=search" not in url


def is_wikidata(url, method="GET"):
    return "www.wikidata.org/w/api.php" in url


def wiki_page_payload(
    title="Demo Person",
    qid="Q1",
    description="Demo short description",
    extract="Demo Person is a fictional subject used in tests.",
    extlinks=(),
    missing=False,
    disambiguation=False,
    fullurl=None,
):
    if missing:
        return {"batchcomplete": True, "query": {"pages": [{"title": title, "missing": True}]}}
    pageprops = {}
    if qid:
        pageprops["wikibase_item"] = qid
    if description:
        pageprops["wikibase-shortdesc"] = description
    if disambiguation:
        pageprops["disambiguation"] = ""
    return {
        "batchcomplete": True,
        "query": {
            "pages": [{
                "pageid": 4242, "ns": 0, "title": title, "pageprops": pageprops,
                "fullurl": fullurl or ("https://en.wikipedia.org/wiki/" + title.replace(" ", "_")),
                "extract": extract,
                "extlinks": [{"*": url} for url in extlinks],
            }]
        },
    }


def wiki_search_payload(results):
    rows = []
    for index, row in enumerate(results):
        if isinstance(row, str):
            row = {"title": row}
        rows.append({
            "ns": 0, "title": row["title"], "pageid": 1000 + index,
            "snippet": row.get("snippet", f"<span class=\"searchmatch\">{row['title']}</span> snippet"),
            "wordcount": row.get("wordcount", 100),
        })
    return {"batchcomplete": True, "query": {"search": rows}}


def _claim(value, rank="normal"):
    return {"rank": rank, "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}


def wikidata_payload(
    qid="Q1",
    label="Demo Person",
    description="Demo entity description",
    aliases=(),
    websites=(),
    youtube=(),
    x=None,
    instagram=None,
    facebook=None,
    tiktok=None,
    label_lang="en",
    missing=False,
):
    if missing:
        return {"entities": {qid: {"id": qid, "missing": ""}}}
    claims = {}
    if websites:
        claims["P856"] = [_claim(url) for url in websites]
    if youtube:
        claims["P2397"] = [_claim(value) for value in youtube]
    if x:
        claims["P2002"] = [_claim(x)]
    if instagram:
        claims["P2003"] = [_claim(instagram)]
    if facebook:
        claims["P2013"] = [_claim(facebook)]
    if tiktok:
        claims["P7085"] = [_claim(tiktok)]
    return {
        "entities": {
            qid: {
                "id": qid,
                "labels": {label_lang: {"language": label_lang, "value": label}},
                "descriptions": {"en": {"language": "en", "value": description}},
                "aliases": {"en": [{"language": "en", "value": value} for value in aliases]},
                "claims": claims,
            }
        }
    }


SITE = "https://official.demo.example"

DEMO_ROBOTS = """# demo robots
User-agent: *
Disallow: /private
Sitemap: https://official.demo.example/sitemap.xml
"""

DEMO_HOME_HTML = """<!doctype html>
<html><head>
<title>Demo Official Site</title>
<link rel="alternate" type="application/rss+xml" title="Demo Newsroom" href="/feed/">
<link rel="sitemap" href="/sitemap.xml">
</head><body>
<nav>
  <a href="/press-kit">Press Kit</a>
  <a href="/news/">News</a>
  <a href="/media/photos">Media Gallery</a>
  <a href="/about">About us</a>
  <a href="/cart">Cart</a>
  <a href="/privacypolicy">Privacy Policy</a>
  <a href="/login">Log in</a>
  <a href="/press-contact">Press contact</a>
</nav>
<main>
  <a href="/assets/b-roll.mp4">Download B-roll</a>
  <a href="/press-kit.pdf">Press kit PDF</a>
  <a href="/media/logo.png">logo</a>
  <a href="https://www.youtube.com/watch?v=abc123">Watch launch film</a>
  <a href="https://www.youtube.com/@demoofficial">YouTube channel</a>
  <a href="https://www.instagram.com/demoofficial/">Instagram</a>
  <a href="https://www.tiktok.com/@demoofficial">TikTok</a>
  <a href="https://vimeo.com/channels/staff">Vimeo channel</a>
  <a href="https://external.example.org/story">External story</a>
</main>
<video src="/media/home-hero.mp4"></video>
</body></html>
"""

DEMO_SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://official.demo.example/sitemap-posts.xml</loc></sitemap>
  <sitemap><loc>https://official.demo.example/sitemap-pages.xml</loc></sitemap>
</sitemapindex>
"""

DEMO_SITEMAP_POSTS = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
  <url>
    <loc>https://official.demo.example/media-briefing</loc>
    <news:news><news:title>Media briefing</news:title></news:news>
  </url>
  <url>
    <loc>https://official.demo.example/news/launch-update</loc>
    <news:news><news:title>Launch notice</news:title></news:news>
  </url>
  <url><loc>https://official.demo.example/private/secret-press</loc></url>
  <url><loc>https://other.example.net/offsite-press</loc></url>
</urlset>
"""

DEMO_SITEMAP_PAGES = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://official.demo.example/gallery/events</loc></url>
  <url><loc>https://official.demo.example/about</loc></url>
  <url><loc>https://official.demo.example/terms</loc></url>
</urlset>
"""

DEMO_FEED_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>Demo Newsroom</title>
    <link>https://official.demo.example/news/</link>
    <item>
      <title>Spring launch highlights</title>
      <link>https://official.demo.example/news/spring-launch</link>
      <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>
      <enclosure url="https://official.demo.example/media/feed-clip.mp4" type="video/mp4" length="12345"/>
      <description><![CDATA[<p>Watch the launch.</p><video src="https://official.demo.example/media/from-description.webm"></video>]]></description>
    </item>
    <item>
      <title>Behind the scenes update</title>
      <link>https://official.demo.example/blog/behind-the-scenes</link>
      <media:content url="https://official.demo.example/media/feed-photo.jpg" type="image/jpeg"/>
    </item>
  </channel>
</rss>
"""

PRESS_KIT_HTML = """<!doctype html>
<html><head>
<title>Demo Press Kit</title>
<link rel="license" href="https://creativecommons.org/licenses/by/4.0/">
</head><body>
<h1>Press kit</h1>
<video controls><source src="/media/press-kit-clip.mp4" type="video/mp4"></video>
<iframe src="https://www.youtube.com/embed/xyz789"></iframe>
<p><a href="/press-kit/b-roll.zip">Download all B-roll</a></p>
<p><a href="https://player.vimeo.com/video/555">Vimeo cut</a></p>
<p><a href="/private/never-list">Private link</a></p>
</body></html>
"""

PHOTOS_HTML = """<!doctype html>
<html><head><title>Demo Media Gallery</title></head><body>
<a href="/media/photos/race-1.jpg">Race photo 1</a>
<a href="/media/photos/race-2.jpg">Race photo 2</a>
</body></html>
"""

NEWS_HTML = """<!doctype html>
<html><head><title>Demo News</title></head><body>
<a href="/news/spring-launch">Spring launch</a>
<a href="/press-kit">Press kit</a>
<video src="/media/news-clip.mp4"></video>
</body></html>
"""


def demo_site_routes(**overrides):
    """Routing table for the fake official site plus Wikipedia/Wikidata."""
    routes = [
        (SITE + "/robots.txt", make_response(SITE + "/robots.txt", DEMO_ROBOTS, "text/plain")),
        (SITE + "/", make_response(SITE + "/", DEMO_HOME_HTML, "text/html")),
        (SITE, make_response(SITE + "/", DEMO_HOME_HTML, "text/html")),
        (SITE + "/sitemap.xml", make_response(SITE + "/sitemap.xml", DEMO_SITEMAP_INDEX, "application/xml")),
        (SITE + "/sitemap-posts.xml", make_response(SITE + "/sitemap-posts.xml", DEMO_SITEMAP_POSTS, "application/xml")),
        (SITE + "/sitemap-pages.xml", make_response(SITE + "/sitemap-pages.xml", DEMO_SITEMAP_PAGES, "application/xml")),
        (SITE + "/feed/", make_response(SITE + "/feed/", DEMO_FEED_RSS, "application/rss+xml")),
        (SITE + "/press-kit", make_response(SITE + "/press-kit", PRESS_KIT_HTML, "text/html")),
        (SITE + "/media/photos", make_response(SITE + "/media/photos", PHOTOS_HTML, "text/html")),
        (SITE + "/news/", make_response(SITE + "/news/", NEWS_HTML, "text/html")),
        (SITE + "/news", make_response(SITE + "/news/", NEWS_HTML, "text/html", final_url=SITE + "/news/")),
    ]
    replacements = dict(overrides)
    return [(matcher, replacements.get(matcher, handler)) for matcher, handler in routes]


def demo_api_routes(qid="Q1", label="Demo Person", wikidata=None, wiki=None, wiki_search=None):
    wd = wikidata if wikidata is not None else wikidata_payload(
        qid, label, "Fictional demo entity",
        aliases=["Demo P.", "Person, Demo"],
        websites=[SITE + "/"], youtube=["UCdemo123"], x="demoofficial",
        instagram="demoofficial", facebook="demoofficial",
    )
    page = wiki if wiki is not None else wiki_page_payload(label, qid, "Fictional demo entity", "Demo Person is a fictional subject.")
    routes = [(is_wikidata, make_response("https://www.wikidata.org/w/api.php", wd))]
    if wiki_search is not None:
        routes.append((is_wiki_search, make_response("https://en.wikipedia.org/w/api.php", wiki_search)))
    routes.append((is_wiki_page, make_response("https://en.wikipedia.org/w/api.php", page)))
    return routes


def fake_research_payload(subject="Apollo 11", with_errors=False):
    payload = {
        "subject": subject,
        "generated_at": "2026-12-21T00:00:00Z",
        "entity": {
            "subject": subject, "name": subject, "description": "First crewed Moon landing",
            "resolved": True, "official_website": "https://official.demo.example/",
            "official_domains": ["demo.example"],
        },
        "sources": [
            {"type": "official_website", "url": "https://official.demo.example/", "title": subject,
             "confidence": 0.97, "reason": "Wikidata P856 (official website)", "official": True},
            {"type": "wikipedia", "url": "https://en.wikipedia.org/wiki/Apollo_11", "title": subject,
             "confidence": 0.92, "reason": "Wikipedia article (entity resolution)", "official": False},
        ],
        "sites": [{
            "url": "https://official.demo.example/", "final_url": "https://official.demo.example/",
            "domain": "demo.example", "title": "Demo", "source": "wikidata_p856",
            "sitemaps": [], "feeds": [], "pages_inspected": [], "profiles": [], "skipped": [], "error": None,
        }],
        "candidates": [
            {
                "kind": "page", "category": "press_kit", "title": "Press Kit",
                "url": "https://official.demo.example/press-kit", "confidence": 0.90, "score": 5.3,
                "reason": "homepage link: matched press kit", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "embedded", "media_kind": None, "license_url": None, "note": None,
            },
            {
                "kind": "page", "category": "media", "title": "Broken page",
                "url": "https://official.demo.example/broken", "confidence": 0.88, "score": 4.0,
                "reason": "homepage link: matched media", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "embedded", "media_kind": None, "license_url": None, "note": None,
            },
            {
                "kind": "media", "category": "video", "title": "B-roll",
                "url": "https://official.demo.example/media/b-roll.mp4", "confidence": 0.86, "score": 4.9,
                "reason": "homepage link: matched b roll", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "auto", "media_kind": "video", "license_url": None, "note": None,
            },
            {
                "kind": "document", "category": "document", "title": "Press kit PDF",
                "url": "https://official.demo.example/press-kit.pdf", "confidence": 0.84, "score": 6.0,
                "reason": "homepage link: matched press kit", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": False,
                "download_mode": None, "media_kind": "document", "license_url": None, "note": "document",
            },
            {
                "kind": "embed", "category": "video", "title": "YouTube channel (demoofficial)",
                "url": "https://www.youtube.com/@demoofficial", "confidence": 0.78, "score": 3.0,
                "reason": "homepage link: matched video (YouTube channel/profile link)",
                "found_on": "https://official.demo.example/", "source_type": "official_site",
                "official": True, "downloadable": False, "download_mode": None, "media_kind": "video",
                "license_url": None, "note": "YouTube channel/profile link",
            },
        ],
        "provider": {"name": None, "enabled": False, "query": subject, "results_count": 0, "error": None, "note": "none"},
        "errors": [],
        "limits": {"candidates": 12},
        "stats": {"http_requests": 5, "bytes_read": 1000, "pages_inspected": 1, "sitemaps_parsed": 1, "feeds_parsed": 0, "elapsed_ms": 10},
    }
    if with_errors:
        payload["errors"] = [{"source": "wikidata", "message": "lookup timed out"}]
    return payload


# --------------------------------------------------------------------------
# Helpers, URLs, profiles and robots
# --------------------------------------------------------------------------

class HelperTests(unittest.TestCase):
    def test_canonical_url_strips_fragments_tracking_and_default_ports(self):
        self.assertEqual(
            research.canonical_url("HTTPS://WWW.Example.org:443/press/?utm_source=x&id=7&fbclid=abc#top"),
            "https://www.example.org/press/?id=7",
        )
        self.assertEqual(research.canonical_url("/a//b", "https://example.org/root/"), "https://example.org/a/b")
        self.assertIsNone(research.canonical_url("mailto:press@example.org"))
        self.assertIsNone(research.canonical_url("javascript:alert(1)"))
        self.assertIsNone(research.canonical_url("https://user:pass@example.org/private"))
        self.assertIsNone(research.canonical_url("ftp://example.org/file"))

    def test_dedupe_key_merges_scheme_www_and_trailing_slash(self):
        a = research.canonical_url("http://www.example.org/press/?utm_medium=email")
        b = research.canonical_url("https://example.org/press")
        self.assertEqual(research._dedupe_key(a), research._dedupe_key(b))

    def test_site_key_and_same_site(self):
        self.assertEqual(research.site_key("www.lewishamilton.com"), "lewishamilton.com")
        self.assertEqual(research.site_key("press.bbc.co.uk"), "bbc.co.uk")
        self.assertEqual(research.site_key("science.nasa.gov"), "nasa.gov")
        self.assertTrue(research._same_site("https://press.demo.example/news", "demo.example"))
        self.assertTrue(research._same_site("https://www.demo.example/", "demo.example"))
        self.assertFalse(research._same_site("https://other.example/news", "demo.example"))

    def test_profile_from_url(self):
        self.assertEqual(
            research.profile_from_url("https://www.youtube.com/@demoofficial"),
            {"platform": "youtube", "handle": "@demoofficial", "url": "https://www.youtube.com/@demoofficial"},
        )
        self.assertEqual(research.profile_from_url("https://www.youtube.com/channel/UCabc")["handle"], "UCabc")
        self.assertEqual(research.profile_from_url("https://x.com/Someone")["platform"], "x")
        self.assertEqual(research.profile_from_url("https://www.instagram.com/someone/")["handle"], "someone")
        self.assertEqual(research.profile_from_url("https://www.tiktok.com/@someone")["handle"], "@someone")
        self.assertEqual(research.profile_from_url("https://www.linkedin.com/in/some-one")["platform"], "linkedin")
        self.assertEqual(research.profile_from_url("https://www.threads.com/@someone")["platform"], "threads")
        # Posts, videos and utility pages are not profiles.
        self.assertIsNone(research.profile_from_url("https://www.instagram.com/reel/abc123/"))
        self.assertIsNone(research.profile_from_url("https://www.youtube.com/watch?v=abc"))
        self.assertIsNone(research.profile_from_url("https://x.com/intent/tweet?text=hi"))
        self.assertIsNone(research.profile_from_url("https://www.facebook.com/sharer/sharer.php?u=x"))
        self.assertIsNone(research.profile_from_url("https://vimeo.com/123456"))
        self.assertIsNone(research.profile_from_url("https://vimeo.com/channels/staff"))

    def test_parse_robots_and_allows(self):
        parsed = research.parse_robots(
            "User-agent: Googlebot\nDisallow: /\n\n"
            "User-agent: *\nDisallow: /private\nAllow: /private/press-kit\nDisallow: /search\n"
            "User-agent: Other\nDisallow: /nope\n\nSitemap: https://example.org/sitemap.xml\n"
        )
        self.assertEqual(parsed["sitemaps"], ["https://example.org/sitemap.xml"])
        self.assertTrue(research.robots_allows("/press", parsed["rules"]))
        self.assertFalse(research.robots_allows("/private/secret", parsed["rules"]))
        self.assertTrue(research.robots_allows("/private/press-kit/page", parsed["rules"]))
        self.assertFalse(research.robots_allows("/search?q=x", parsed["rules"]))
        self.assertTrue(research.robots_allows("/anything", []))

    def test_robots_wildcards(self):
        rules = research.parse_robots("User-agent: *\nDisallow: /*.pdf$\nDisallow: /tmp*\n")["rules"]
        self.assertFalse(research.robots_allows("/files/kit.pdf", rules))
        self.assertTrue(research.robots_allows("/files/kit.pdf?x=1", rules))
        self.assertFalse(research.robots_allows("/tmp/files", rules))
        self.assertTrue(research.robots_allows("/other", rules))

    def test_user_agent_is_descriptive_and_env_overridable(self):
        self.assertIn("source-anything/", research.DEFAULT_UA)
        self.assertIn("github.com/spaxe-dev/source-anything", research.DEFAULT_UA)
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_UA": "custom-agent/1.0 (test)"}):
            self.assertEqual(research._user_agent(), "custom-agent/1.0 (test)")

    def test_http_request_headers_and_blocked_errors(self):
        requests = []

        def fake_urlopen(req, timeout=None):
            requests.append(req)
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

        with mock.patch.object(research.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(research.FetchError) as ctx:
                research._http_request("https://example.org/press", timeout=5)
        self.assertEqual(ctx.exception.status, 403)
        self.assertIn("not bypassed", str(ctx.exception))
        self.assertEqual(len(requests), 1)
        ua = requests[0].get_header("User-agent") or ""
        self.assertIn("source-anything/", ua)

    def test_http_request_decompresses_gzip_and_rejects_oversize(self):
        import gzip as gzip_mod

        class FakeResponse:
            status = 200
            headers = mock.MagicMock()
            def __init__(self, raw, ctype="application/xml", charset=None, encoding=None):
                self._raw = raw
                self._pos = 0
                self.headers.get_content_type.return_value = ctype
                self.headers.get_content_charset.return_value = charset
                self.headers.get.return_value = encoding
            def geturl(self):
                return "https://example.org/sitemap.xml.gz"
            def read(self, n=-1):
                chunk = self._raw if n is None or n < 0 else self._raw[:n]
                self._raw = b"" if n is None or n < 0 else self._raw[n:]
                return chunk
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        body = b"<urlset><url><loc>https://example.org/press</loc></url></urlset>" * 20
        compressed = gzip_mod.compress(body)
        with mock.patch.object(research.urllib.request, "urlopen", return_value=FakeResponse(compressed)):
            resp = research._http_request("https://example.org/sitemap.xml.gz", max_bytes=100_000)
        self.assertIn("<urlset>", resp["text"])
        self.assertEqual(resp["bytes"], len(body))
        with mock.patch.object(research.urllib.request, "urlopen", return_value=FakeResponse(compressed)):
            with self.assertRaises(research.FetchError) as ctx:
                research._http_request("https://example.org/sitemap.xml.gz", max_bytes=50)
        self.assertIn("larger than", str(ctx.exception))

    def test_fetcher_detects_challenges_and_login_redirects(self):
        challenge = FakeWeb([(
            "https://demo.example/",
            make_response("https://demo.example/", "<html><head><title>Just a moment...</title></head><body>cf-chl-</body></html>"),
        )])
        fetcher = research.Fetcher(transport=challenge)
        with self.assertRaises(research.FetchError) as ctx:
            fetcher.request("https://demo.example/", accept=research.HTML_ACCEPT)
        self.assertIn("never bypasses", str(ctx.exception))

        login = FakeWeb([(
            "https://demo.example/press",
            make_response("https://demo.example/login?next=/press", "<html><body>Sign in</body></html>"),
        )])
        fetcher = research.Fetcher(transport=login)
        with self.assertRaises(research.FetchError) as ctx:
            fetcher.request("https://demo.example/press", accept=research.HTML_ACCEPT)
        self.assertIn("login page", str(ctx.exception))
        # A normal page is returned and counted.
        ok = FakeWeb([("https://demo.example/", make_response("https://demo.example/", "<html><title>OK</title></html>"))])
        fetcher = research.Fetcher(transport=ok)
        response = fetcher.request("https://demo.example/")
        self.assertEqual(response["status"], 200)
        self.assertEqual(fetcher.http_requests, 1)
        self.assertGreater(fetcher.bytes_read, 0)


# --------------------------------------------------------------------------
# Entity resolution
# --------------------------------------------------------------------------

class EntityResolutionTests(unittest.TestCase):
    def test_exact_wikipedia_and_wikidata_resolution(self):
        wiki = wiki_page_payload(
            "Lewis Hamilton", "Q9673", "British racing driver (born 1985)",
            "Sir Lewis Carl Davidson Hamilton is a British racing driver.",
            fullurl="https://en.wikipedia.org/wiki/Lewis_Hamilton",
        )
        wd = wikidata_payload(
            "Q9673", "Lewis Hamilton", "English racing driver (born 1985)",
            aliases=["Sir Lewis Hamilton", "Hamilton, Lewis, Sir", "Hammertime"],
            websites=["https://www.lewishamilton.com/"], youtube=["UCabc123"],
            x="LewisHamilton", instagram="lewishamilton", facebook="LewisHamilton", tiktok="lewishamilton",
            label_lang="mul",
        )
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
        ])
        errors = []
        entity, sources, sites = research.resolve_entity(
            "Lewis Hamilton", research.Fetcher(transport=web), errors=errors
        )
        self.assertEqual(errors, [])
        self.assertTrue(entity["resolved"])
        self.assertEqual(entity["name"], "Lewis Hamilton")  # mul label fallback
        self.assertEqual(entity["description"], "British racing driver (born 1985)")
        self.assertIn("British racing driver", entity["summary"])
        self.assertEqual(entity["official_website"], "https://www.lewishamilton.com/")
        self.assertEqual(entity["official_domains"], ["lewishamilton.com"])
        self.assertEqual(entity["wikidata"]["id"], "Q9673")
        self.assertEqual(entity["wikidata"]["label"], "Lewis Hamilton")
        self.assertEqual(entity["wikidata"]["description"], "English racing driver (born 1985)")
        self.assertEqual(entity["youtube"]["channel_id"], "UCabc123")
        self.assertEqual(entity["youtube"]["url"], "https://www.youtube.com/channel/UCabc123")
        self.assertEqual(
            {item["platform"]: item["handle"] for item in entity["social"]},
            {"x": "LewisHamilton", "instagram": "lewishamilton", "facebook": "LewisHamilton", "tiktok": "@lewishamilton"},
        )
        self.assertIn("Sir Lewis Hamilton", entity["aliases"])
        self.assertIn("Hammertime", entity["aliases"])
        self.assertNotIn("Hamilton, Lewis, Sir", entity["aliases"])
        self.assertEqual(entity["sources"], ["wikipedia", "wikidata"])
        self.assertEqual(
            sites,
            [{"url": "https://www.lewishamilton.com/", "source": "wikidata_p856", "reason": "Wikidata P856 (official website)"}],
        )
        by_type = {}
        for source in sources:
            by_type.setdefault(source["type"], []).append(source)
            self.assertIn("confidence", source)
            self.assertIn("reason", source)
            self.assertIn("url", source)
            self.assertIn("official", source)
        self.assertEqual(by_type["official_website"][0]["confidence"], 0.97)
        self.assertIn("P856", by_type["official_website"][0]["reason"])
        self.assertTrue(by_type["official_website"][0]["official"])
        self.assertEqual(by_type["wikipedia"][0]["confidence"], 0.92)
        self.assertEqual(by_type["wikidata"][0]["url"], "https://www.wikidata.org/wiki/Q9673")
        self.assertEqual(by_type["youtube"][0]["url"], "https://www.youtube.com/channel/UCabc123")
        self.assertEqual(by_type["x"][0]["url"], "https://x.com/LewisHamilton")
        # Only one Wikipedia page request and no search were needed for an exact title.
        self.assertEqual(sum(1 for call in web.calls if is_wiki_page(call["url"])), 1)
        self.assertFalse(any(is_wiki_search(call["url"]) for call in web.calls))

    def test_search_fallback_skips_disambiguation_and_missing_pages(self):
        def page_handler(url, method="GET", data=None, headers=None):
            if "Lewis+Hamiltn" in url:
                return make_response(url, wiki_page_payload("Lewis Hamiltn", missing=True))
            return make_response(url, wiki_page_payload("Lewis Hamilton", "Q9673", "British racing driver", "Text."))

        search = wiki_search_payload([
            {"title": "Lewis Hamilton (disambiguation)"},
            {"title": "Lewis Hamilton"},
            {"title": "Lewis Hamilton bibliography"},
        ])
        web = FakeWeb([
            (is_wiki_search, make_response("", search)),
            (is_wiki_page, page_handler),
            (is_wikidata, make_response("", wikidata_payload("Q9673", "Lewis Hamilton", websites=["https://www.lewishamilton.com/"]))),
        ])
        errors = []
        entity, _, sites = research.resolve_entity("Lewis Hamiltn", research.Fetcher(transport=web), errors=errors)
        self.assertEqual(errors, [])
        self.assertEqual(entity["wikipedia"]["title"], "Lewis Hamilton")
        self.assertEqual(entity["name"], "Lewis Hamilton")
        self.assertEqual(sites[0]["url"], "https://www.lewishamilton.com/")
        titles = [item["title"] for item in entity["alternatives"]]
        self.assertIn("Lewis Hamilton (disambiguation)", titles)
        self.assertIn("Lewis Hamilton bibliography", titles)
        self.assertEqual(sum(1 for call in web.calls if is_wiki_search(call["url"])), 1)

    def test_disambiguation_exact_title_triggers_search(self):
        disambig = wiki_page_payload("Mercury", "Q308", disambiguation=True)
        planet = wiki_page_payload("Mercury (planet)", "Q308", "Planet", "Mercury is the smallest planet.")
        search = wiki_search_payload([{"title": "Mercury (disambiguation)"}, {"title": "Mercury (planet)"}])

        def page_handler(url, method="GET", data=None, headers=None):
            if "titles=Mercury&" in url or url.endswith("titles=Mercury"):
                return make_response(url, disambig)
            return make_response(url, planet)

        web = FakeWeb([
            (is_wiki_search, make_response("", search)),
            (is_wiki_page, page_handler),
            (is_wikidata, make_response("", wikidata_payload("Q308", "Mercury (planet)", websites=[]))),
        ])
        entity, _, sites = research.resolve_entity("Mercury", research.Fetcher(transport=web))
        self.assertEqual(entity["wikipedia"]["title"], "Mercury (planet)")
        self.assertEqual(sites, [])

    def test_wikidata_failure_is_reported_not_hidden(self):
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki_page_payload("Demo Person", "Q1"))),
            (is_wikidata, http_error(503)),
        ])
        errors = []
        entity, sources, sites = research.resolve_entity("Demo Person", research.Fetcher(transport=web), errors=errors)
        self.assertTrue(entity["resolved"])
        self.assertIsNone(entity["official_website"])
        self.assertEqual(sites, [])
        self.assertTrue(any(err["source"] == "wikidata" and "503" in err["message"] for err in errors))
        self.assertEqual([source["type"] for source in sources], ["wikipedia"])

    def test_wikipedia_failure_is_reported_and_returns_unresolved_entity(self):
        web = FakeWeb([(is_wiki_page, http_error(429))])
        errors = []
        entity, sources, sites = research.resolve_entity("Nobody Here", research.Fetcher(transport=web), errors=errors)
        self.assertFalse(entity["resolved"])
        self.assertEqual(entity["name"], "Nobody Here")
        self.assertEqual(sources, [])
        self.assertEqual(sites, [])
        self.assertTrue(any(err["source"] == "wikipedia" and "429" in err["message"] for err in errors))

    def test_no_wikipedia_match_reports_error(self):
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki_page_payload("Zzzqqq", missing=True))),
            (is_wiki_search, make_response("", wiki_search_payload([]))),
        ])
        errors = []
        entity, _, sites = research.resolve_entity("Zzzqqq", research.Fetcher(transport=web), errors=errors)
        self.assertFalse(entity["resolved"])
        self.assertEqual(sites, [])
        self.assertTrue(any("no Wikipedia article matched" in err["message"] for err in errors))

    def test_extlinks_fallback_when_wikidata_has_no_p856(self):
        extlinks = [
            "https://web.archive.org/web/2020/https://www.nasa.gov/mission_pages/apollo/",
            "https://web.archive.org/web/2021/https://www.nasa.gov/mission_pages/apollo/",
            "https://history.nasa.gov/alsj/a11/",
            "https://history.nasa.gov/alsj/a11/a11.landing.html",
            "https://www.nasa.gov/mission_pages/apollo/missions/apollo11.html",
            "https://www.nasa.gov/specials/apollo50th/",
            "https://airandspace.si.edu/explore/topics/apollo/apollo11.cfm",
            "https://airandspace.si.edu/collection-objects/apollo-11",
            "https://www.nytimes.com/interactive/2019/apollo-11.html",
            "https://www.nytimes.com/2019/apollo-11-anniversary.html",
            "https://www.nytimes.com/2019/07/18/apollo.html",
            "https://www.nytimes.com/2019/07/19/apollo.html",
            "https://www.nytimes.com/2019/07/20/apollo.html",
            "https://www.nytimes.com/2019/07/21/apollo.html",
        ]
        wiki = wiki_page_payload("Apollo 11", "Q43653", "First crewed Moon landing (1969)", "Apollo 11 was a spaceflight.", extlinks=extlinks)
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
        ])
        errors = []
        entity, sources, sites = research.resolve_entity("Apollo 11", research.Fetcher(transport=web), errors=errors)
        self.assertEqual(errors, [])
        self.assertIsNone(entity["official_website"])
        self.assertEqual(entity["candidate_domains"], ["nasa.gov"])
        self.assertEqual(sites[0]["url"], "https://www.nasa.gov/")
        self.assertEqual(sites[0]["source"], "wikipedia_external_links")
        probable = [source for source in sources if source["type"] == "probable_official_website"]
        self.assertEqual(len(probable), 1)
        self.assertFalse(probable[0]["official"])
        self.assertEqual(probable[0]["confidence"], 0.6)

    def test_url_subject_shortcut(self):
        web = FakeWeb([])
        entity, sources, sites = research.resolve_entity("https://press.example.org/kit?utm_source=x", research.Fetcher(transport=web))
        self.assertEqual(web.calls, [])
        self.assertTrue(entity["resolved"])
        self.assertEqual(entity["official_website"], "https://press.example.org/kit")
        self.assertEqual(sites[0]["source"], "subject_url")

    def test_p856_preferred_rank_wins_and_multiple_websites_capped(self):
        wd = wikidata_payload("Q1", "Demo", websites=["https://www.demo.example/", "https://press.demo.example/", "https://demo.example/ja/"])
        wd["entities"]["Q1"]["claims"]["P856"][0]["rank"] = "preferred"
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki_page_payload("Demo", "Q1"))),
            (is_wikidata, make_response("", wd)),
        ])
        entity, _, sites = research.resolve_entity("Demo", research.Fetcher(transport=web))
        self.assertEqual(sites[0]["url"], "https://www.demo.example/")
        self.assertEqual(len(sites), 3)


# --------------------------------------------------------------------------
# HTML link extraction and link classification
# --------------------------------------------------------------------------

class LinkExtractionTests(unittest.TestCase):
    def test_parse_html_extracts_title_links_feeds_and_sitemaps(self):
        parsed = research.parse_html(DEMO_HOME_HTML, SITE + "/")
        self.assertEqual(parsed["title"], "Demo Official Site")
        self.assertEqual(parsed["feeds"], [SITE + "/feed/"])
        self.assertEqual(parsed["sitemaps"], [SITE + "/sitemap.xml"])
        by_url = {link["url"]: link for link in parsed["links"]}
        self.assertEqual(by_url[SITE + "/press-kit"]["text"], "Press Kit")
        self.assertIn(SITE + "/news/", by_url)
        self.assertIn(SITE + "/media/photos", by_url)
        self.assertIn("https://www.youtube.com/watch?v=abc123", by_url)
        self.assertIn("https://external.example.org/story", by_url)
        texts = [link["text"] for link in parsed["links"]]
        self.assertIn("Press Kit", texts)
        self.assertIn("YouTube channel", texts)
        # Duplicate hrefs collapse, fragments are dropped.
        html = (
            '<a href="/press#top">Press</a><a href="/press">Press again</a>'
            '<a href="#skip">Skip</a><a href="mailto:x@y.z">Mail</a>'
            '<a href="javascript:void(0)">JS</a>'
        )
        parsed = research.parse_html(html, "https://example.org/")
        self.assertEqual([link["url"] for link in parsed["links"]], ["https://example.org/press"])

    def test_base_href_and_protocol_relative_and_img_alt(self):
        html = (
            '<head><title>  A &amp; B  </title><base href="https://cdn.example.org/v2/"></head>'
            '<a href="press"><img src="x.png" alt="Press images"></a>'
            '<a href="//player.vimeo.com/video/1">Vimeo</a>'
            '<link rel="alternate" type="application/atom+xml" href="atom.xml">'
        )
        parsed = research.parse_html(html, "https://example.org/page")
        self.assertEqual(parsed["title"], "A & B")
        by_url = {link["url"]: link["text"] for link in parsed["links"]}
        self.assertEqual(by_url["https://cdn.example.org/v2/press"], "Press images")
        self.assertIn("https://player.vimeo.com/video/1", by_url)
        self.assertEqual(parsed["feeds"], ["https://cdn.example.org/v2/atom.xml"])

    def test_parse_html_tolerates_malformed_markup(self):
        parsed = research.parse_html("<html><head><title>Broken</title><body><a href='/press'>Press<a href='/news'>News", "https://example.org/")
        self.assertEqual(parsed["title"], "Broken")
        urls = [link["url"] for link in parsed["links"]]
        self.assertIn("https://example.org/press", urls)
        self.assertIn("https://example.org/news", urls)

    def test_classify_press_media_video_and_document_links(self):
        base = "https://example.org"
        cases = [
            ("/press-kit", "Press Kit", "page", "press_kit", True, "embedded", None),
            ("/news/", "News", "page", "news", True, "embedded", None),
            ("/media/photos", "Media Gallery", "page", "press", True, "embedded", None),
            ("/assets/b-roll.mp4", "Download B-roll", "media", "video", True, "auto", "video"),
            ("/stream/master.m3u8", "Live", "stream", "video", True, "auto", "video"),
            ("/press-kit.pdf", "Press kit PDF", "document", "document", False, None, "document"),
            ("/press-kit/b-roll.zip", "Download all B-roll", "document", "document", False, None, "document"),
            ("/media/photos/race-1.jpg", "Race photo 1", "media", "press", True, "auto", "image"),
            ("/audio/interview.mp3", "Interview audio", "media", "audio", True, "auto", "audio"),
        ]
        for path, text, kind, category, downloadable, mode, media_kind in cases:
            with self.subTest(path=path):
                cls = research.classify_link(base + path, text, same_site=True)
                self.assertIsNotNone(cls)
                self.assertEqual(cls["kind"], kind)
                self.assertEqual(cls["category"], category)
                self.assertEqual(cls["downloadable"], downloadable)
                self.assertEqual(cls["download_mode"], mode)
                self.assertEqual(cls["media_kind"], media_kind)
                self.assertGreater(cls["score"], 0)
        doc = research.classify_link(base + "/press-kit.pdf", "Press kit PDF")
        self.assertIn("not fetched", doc["note"])
        self.assertGreaterEqual(doc["score"], 6.0)

    def test_classify_rejects_noise_low_signal_and_icons(self):
        base = "https://example.org"
        for path, text in [
            ("/about", "About us"),
            ("/cart", "Cart"),
            ("/login", "Log in"),
            ("/privacypolicy", "Privacy Policy"),
            ("/press-contact", "Press contact"),
            ("/media/logo.png", "logo"),
            ("/wp-content/uploads/photo-300x200.jpg", "Photo"),
            ("/files/report.docx", "Report"),
            ("/files/terms-2026.pdf", "Terms PDF"),
            ("/random", "Hello"),
        ]:
            with self.subTest(path=path):
                self.assertIsNone(research.classify_link(base + path, text, same_site=True))
        # Unknown extensions and non-http schemes are ignored.
        self.assertIsNone(research.classify_link("mailto:press@example.org", "Press"))
        self.assertIsNone(research.classify_link("javascript:void(0)", "Press"))
        self.assertIsNone(research.classify_link(base + "/style.css", "Press kit stylesheet"))
        # Relative URLs are rejected: callers resolve them first (parse_html does).
        self.assertIsNone(research.classify_link("/press-kit", "Press Kit"))

    def test_classify_keyword_bonus_and_combined_url_text(self):
        base = "https://example.org"
        both = research.classify_link(base + "/press", "Press")
        url_only = research.classify_link(base + "/press", "Home")
        text_only = research.classify_link(base + "/info", "Press")
        self.assertGreater(both["score"], url_only["score"])
        self.assertGreater(both["score"], text_only["score"])
        self.assertEqual(url_only["score"], text_only["score"])
        self.assertEqual(both["category"], "press")
        self.assertEqual(both["keywords"], ["press"])
        press = research.classify_link(base + "/resources", "Press kit")
        self.assertEqual(press["category"], "press_kit")
        self.assertEqual(press["keywords"][0], "press kit")
        self.assertLessEqual(press["score"], research.MAX_LINK_SCORE)

    def test_classify_external_and_video_platform_links(self):
        page = research.classify_link("https://other.example.org/press-kit", "Press kit", same_site=False)
        self.assertIsNone(page)
        # External hosts are still classified when they are video platforms.
        yt = research.classify_link("https://www.youtube.com/watch?v=abc123", "Launch film", same_site=False)
        self.assertEqual((yt["kind"], yt["downloadable"], yt["download_mode"]), ("embed", True, "auto"))
        self.assertIn("video", yt["category"])
        shorts = research.classify_link("https://youtube.com/shorts/xyz", "Short")
        self.assertTrue(shorts["downloadable"])
        channel = research.classify_link("https://www.youtube.com/@demoofficial", "")
        self.assertEqual(channel["kind"], "embed")
        self.assertFalse(channel["downloadable"])
        self.assertIsNone(channel["download_mode"])
        self.assertIn("channel", channel["note"])
        playlist = research.classify_link("https://www.youtube.com/playlist?list=PL123", "Press videos")
        self.assertFalse(playlist["downloadable"])
        self.assertIn("playlist", playlist["note"])
        vimeo_video = research.classify_link("https://vimeo.com/123456789", "Brand film")
        self.assertTrue(vimeo_video["downloadable"])
        vimeo_channel = research.classify_link("https://vimeo.com/demostudio", "Studio")
        self.assertFalse(vimeo_channel["downloadable"])
        dm = research.classify_link("https://www.dailymotion.com/video/x8abc", "Clip")
        self.assertTrue(dm["downloadable"])
        dm_channel = research.classify_link("https://www.dailymotion.com/demochannel", "Channel")
        self.assertFalse(dm_channel["downloadable"])
        embed_frame = research.classify_link("https://www.youtube.com/embed/xyz789", "Player")
        self.assertTrue(embed_frame["downloadable"])

    def test_fallback_titles(self):
        self.assertEqual(research._fallback_title("https://www.youtube.com/user/lewishamilton", "embed"), "YouTube channel (lewishamilton)")
        self.assertEqual(research._fallback_title("https://www.youtube.com/@demo", "embed"), "YouTube channel (@demo)")
        self.assertEqual(research._fallback_title("https://www.youtube.com/watch?v=x", "embed"), "YouTube video")
        self.assertEqual(research._fallback_title("https://example.org/media/hero-shot.mp4", "media"), "hero shot")
        self.assertEqual(research._fallback_title("https://example.org/", "page"), "example.org")


# --------------------------------------------------------------------------
# Sitemap and feed parsing
# --------------------------------------------------------------------------

class SitemapAndFeedTests(unittest.TestCase):
    def test_parse_sitemap_urlset_with_news_title(self):
        parsed = research.parse_sitemap(DEMO_SITEMAP_POSTS)
        self.assertEqual(parsed["type"], "urlset")
        self.assertEqual(parsed["sitemaps"], [])
        self.assertEqual(len(parsed["urls"]), 4)
        first = parsed["urls"][0]
        self.assertEqual(first["loc"], SITE + "/media-briefing")
        self.assertEqual(first["title"], "Media briefing")
        self.assertIsNone(parsed["urls"][2]["title"])

    def test_parse_sitemap_index(self):
        parsed = research.parse_sitemap(DEMO_SITEMAP_INDEX)
        self.assertEqual(parsed["type"], "sitemapindex")
        self.assertEqual([row["loc"] for row in parsed["sitemaps"]], [SITE + "/sitemap-posts.xml", SITE + "/sitemap-pages.xml"])
        self.assertEqual(parsed["urls"], [])

    def test_parse_sitemap_plain_text_and_garbage(self):
        parsed = research.parse_sitemap("https://example.org/press\nhttps://example.org/news\n")
        self.assertEqual(parsed["type"], "urlset")
        self.assertEqual([row["loc"] for row in parsed["urls"]], ["https://example.org/press", "https://example.org/news"])
        with self.assertRaises(ValueError):
            research.parse_sitemap("<html><body>not a sitemap</body></html>")
        with self.assertRaises(ValueError):
            research.parse_sitemap("")
        with self.assertRaises(ValueError):
            research.parse_sitemap('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><urlset><url><loc>&a;</loc></url></urlset>')

    def test_parse_rss_with_enclosures_media_and_content(self):
        parsed = research.parse_feed(DEMO_FEED_RSS)
        self.assertEqual(parsed["type"], "rss")
        self.assertEqual(parsed["title"], "Demo Newsroom")
        self.assertEqual(len(parsed["items"]), 2)
        first = parsed["items"][0]
        self.assertEqual(first["title"], "Spring launch highlights")
        self.assertEqual(first["url"], SITE + "/news/spring-launch")
        self.assertEqual(first["media"][0]["url"], SITE + "/media/feed-clip.mp4")
        self.assertEqual(first["media"][0]["type"], "video/mp4")
        self.assertIn("/media/from-description.webm", first["content"])
        self.assertIn("Mon, 21 Dec 2026", first["date"])
        second = parsed["items"][1]
        self.assertEqual(second["media"][0]["url"], SITE + "/media/feed-photo.jpg")

    def test_parse_atom_feed(self):
        atom = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en">
  <title>Demo Atom News</title>
  <link rel="self" href="https://example.org/atom.xml"/>
  <entry>
    <title>Atom launch story</title>
    <link rel="alternate" href="https://example.org/news/atom-launch"/>
    <link rel="enclosure" href="https://example.org/media/atom-clip.mp4" type="video/mp4"/>
    <updated>2026-12-20T12:00:00Z</updated>
    <summary>Short summary with &lt;b&gt;markup&lt;/b&gt;.</summary>
  </entry>
  <entry>
    <title>Second story</title>
    <id>https://example.org/news/second</id>
    <published>2026-12-19T08:30:00Z</published>
  </entry>
</feed>"""
        parsed = research.parse_feed(atom)
        self.assertEqual(parsed["type"], "atom")
        self.assertEqual(parsed["title"], "Demo Atom News")
        first = parsed["items"][0]
        self.assertEqual(first["url"], "https://example.org/news/atom-launch")
        self.assertEqual(first["date"], "2026-12-20T12:00:00Z")
        self.assertEqual(first["media"][0]["url"], "https://example.org/media/atom-clip.mp4")
        self.assertIn("Short summary", first["content"])
        self.assertEqual(parsed["items"][1]["url"], "https://example.org/news/second")

    def test_parse_feed_rejects_non_feed_and_entities(self):
        with self.assertRaises(ValueError):
            research.parse_feed("<html><head><title>Not a feed</title></head></html>")
        with self.assertRaises(ValueError):
            research.parse_feed('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss><channel/></rss>')
        with self.assertRaises(ValueError):
            research.parse_feed("")


# --------------------------------------------------------------------------
# Ranking and merging
# --------------------------------------------------------------------------

class RankingTests(unittest.TestCase):
    @staticmethod
    def _cand(url, confidence, score=None, kind="page", reason="reason", **extra):
        item = {
            "url": url, "kind": kind, "confidence": confidence, "score": confidence if score is None else score,
            "title": extra.pop("title", url.rsplit("/", 1)[-1] or "home"), "reason": reason,
            "found_on": "https://example.org/", "source_type": "official_site", "official": True,
            "downloadable": True, "download_mode": "embedded" if kind == "page" else "auto",
            "media_kind": None, "license_url": None, "note": None, "category": kind,
        }
        item.update(extra)
        return item

    def test_rank_sorts_by_confidence_then_score_kind_url(self):
        items = [
            self._cand("https://example.org/page-b", 0.80, 5.0, kind="page"),
            self._cand("https://example.org/page-a", 0.80, 5.0, kind="page"),
            self._cand("https://example.org/clip.mp4", 0.80, 5.0, kind="media"),
            self._cand("https://example.org/best", 0.90, 1.0, kind="document"),
            self._cand("https://example.org/worse", 0.70, 9.0, kind="page"),
        ]
        ranked = research.rank_candidates(items, 10)
        self.assertEqual(
            [item["url"] for item in ranked],
            [
                "https://example.org/best",
                "https://example.org/clip.mp4",
                "https://example.org/page-a",
                "https://example.org/page-b",
                "https://example.org/worse",
            ],
        )

    def test_rank_dedupes_merges_reasons_and_keeps_best(self):
        items = [
            self._cand("https://example.org/press-kit?utm_source=news&id=1", 0.72, 3.0, reason="from sitemap"),
            self._cand("http://www.example.org/press-kit/?id=1#top", 0.90, 5.3, reason="from homepage", title="Press Kit"),
            self._cand("https://example.org/press-kit?id=1", 0.80, 4.0, reason="from feed", license_url="https://creativecommons.org/licenses/by/4.0/"),
        ]
        ranked = research.rank_candidates(items, 5)
        self.assertEqual(len(ranked), 1)
        kept = ranked[0]
        self.assertEqual(kept["confidence"], 0.90)
        self.assertEqual(kept["url"], "http://www.example.org/press-kit/?id=1")
        self.assertEqual(kept["reason"], "from homepage")
        self.assertIn("from feed", kept["also_found_via"])
        self.assertIn("from sitemap", kept["also_found_via"])
        self.assertEqual(kept["license_url"], "https://creativecommons.org/licenses/by/4.0/")

    def test_rank_document_cap_and_limit(self):
        items = [self._cand(f"https://example.org/kit-{i}.pdf", 0.90, kind="document", category="document") for i in range(5)]
        items += [self._cand(f"https://example.org/media-{i}.mp4", 0.80, kind="media", category="video") for i in range(6)]
        ranked = research.rank_candidates(items, 4)
        self.assertEqual(len(ranked), 4)
        docs = [item for item in ranked if item["kind"] == "document"]
        self.assertEqual(len(docs), 1)  # max(1, limit // 4)
        ranked8 = research.rank_candidates(items, 8)
        self.assertEqual(len([item for item in ranked8 if item["kind"] == "document"]), 2)
        self.assertEqual(len(ranked8), 8)

    def test_rank_handles_invalid_entries_and_clamps_limit(self):
        items = [
            "not a dict",
            {"url": "mailto:x@example.org", "confidence": 1.0},
            {"url": "https://example.org/x", "confidence": 0.5, "kind": "mystery"},
        ]
        ranked = research.rank_candidates(items, 1)
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["kind"], "page")
        many = [self._cand(f"https://example.org/{i}", 0.5) for i in range(80)]
        self.assertEqual(len(research.rank_candidates(many, 500)), research.MAX_LIMIT)
        self.assertEqual(len(research.rank_candidates(many, 0)), 1)


# --------------------------------------------------------------------------
# End-to-end research() with mocked HTTP
# --------------------------------------------------------------------------

class ResearchEndToEndTests(unittest.TestCase):
    def _run(self, web, **kwargs):
        kwargs.setdefault("limit", 12)
        kwargs.setdefault("env", {"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"})
        with mock.patch.object(research, "_http_request", web):
            return research.research("Demo Person", **kwargs)

    def test_full_research_flow(self):
        web = FakeWeb(demo_site_routes() + demo_api_routes())
        payload = self._run(web, limit=30)
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["subject"], "Demo Person")
        self.assertEqual(payload["entity"]["name"], "Demo Person")
        self.assertEqual(payload["entity"]["official_website"], SITE + "/")
        self.assertEqual(payload["entity"]["official_domains"], ["demo.example"])
        self.assertFalse(payload["provider"]["enabled"])
        self.assertIsNone(payload["provider"]["error"])
        # Official sources include the website, Wikipedia, Wikidata, YouTube and social handles.
        types = [source["type"] for source in payload["sources"]]
        self.assertIn("official_website", types)
        self.assertIn("wikipedia", types)
        self.assertIn("wikidata", types)
        self.assertIn("youtube", types)
        self.assertIn("instagram", types)
        # A profile linked from the official homepage is promoted to sources too.
        tiktok_source = next(s for s in payload["sources"] if s.get("type") == "tiktok")
        self.assertIn("linked from probed site demo.example", tiktok_source["reason"])
        self.assertEqual(tiktok_source["title"], "TikTok profile (@demoofficial)")
        self.assertTrue(tiktok_source["official"])

        self.assertEqual(len(payload["sites"]), 1)
        site = payload["sites"][0]
        self.assertIsNone(site["error"])
        self.assertEqual(site["final_url"], SITE + "/")
        self.assertEqual(site["title"], "Demo Official Site")
        self.assertEqual([sm["type"] for sm in site["sitemaps"]], ["sitemapindex", "urlset", "urlset"])
        self.assertEqual(site["sitemaps"][0]["found_via"], "robots.txt")
        self.assertEqual(site["sitemaps"][1]["found_via"], "sitemap index " + SITE + "/sitemap.xml")
        self.assertEqual([feed["type"] for feed in site["feeds"]], ["rss"])
        self.assertEqual(site["feeds"][0]["items"], 2)
        inspected_urls = [page["url"] for page in site["pages_inspected"]]
        self.assertIn(SITE + "/press-kit", inspected_urls)
        self.assertIn(SITE + "/media/photos", inspected_urls)
        self.assertIn(SITE + "/news/", inspected_urls)
        press_info = next(page for page in site["pages_inspected"] if page["url"] == SITE + "/press-kit")
        self.assertEqual(press_info["title"], "Demo Press Kit")
        self.assertEqual(press_info["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertGreaterEqual(press_info["embedded_found"], 2)
        profile_keys = {(profile["platform"], profile["handle"].lower()) for profile in site["profiles"]}
        self.assertIn(("instagram", "demoofficial"), profile_keys)
        self.assertIn(("tiktok", "@demoofficial"), profile_keys)
        self.assertNotIn(("vimeo", "channels"), profile_keys)

        candidates = payload["candidates"]
        self.assertTrue(0 < len(candidates) <= 30)
        by_url = {item["url"]: item for item in candidates}
        # Stable schema and sorted order.
        required = {"kind", "category", "title", "url", "confidence", "score", "reason", "found_on", "source_type", "official", "downloadable", "download_mode", "media_kind", "license_url", "note"}
        for item in candidates:
            self.assertTrue(required.issubset(item.keys()), sorted(required - set(item.keys())))
            self.assertTrue(0.0 < item["confidence"] <= 0.95)
            self.assertTrue(item["reason"])
        confidences = [item["confidence"] for item in candidates]
        self.assertEqual(confidences, sorted(confidences, reverse=True))

        press_kit = by_url[SITE + "/press-kit"]
        self.assertEqual((press_kit["kind"], press_kit["category"], press_kit["downloadable"]), ("page", "press_kit", True))
        self.assertEqual(press_kit["confidence"], 0.90)
        self.assertEqual(press_kit["download_mode"], "embedded")
        self.assertEqual(press_kit["source_type"], "official_site")
        self.assertIn("homepage link", press_kit["reason"])
        self.assertIn("press kit", press_kit["reason"])

        clip = by_url[SITE + "/media/press-kit-clip.mp4"]
        self.assertEqual((clip["kind"], clip["media_kind"], clip["download_mode"]), ("media", "video", "auto"))
        self.assertEqual(clip["confidence"], 0.95)
        self.assertIn("embedded on inspected page", clip["reason"])
        self.assertEqual(clip["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(clip["found_on"], SITE + "/press-kit")

        news_clip = by_url[SITE + "/media/news-clip.mp4"]
        self.assertEqual(news_clip["kind"], "media")
        self.assertEqual(news_clip["found_on"], SITE + "/news/")

        broll = by_url[SITE + "/assets/b-roll.mp4"]
        self.assertEqual((broll["kind"], broll["downloadable"], broll["download_mode"]), ("media", True, "auto"))

        zip_doc = by_url[SITE + "/press-kit/b-roll.zip"]
        self.assertEqual((zip_doc["kind"], zip_doc["downloadable"], zip_doc["download_mode"]), ("document", False, None))
        pdf_doc = by_url[SITE + "/press-kit.pdf"]
        self.assertEqual((pdf_doc["kind"], pdf_doc["downloadable"]), ("document", False))

        yt_watch = by_url["https://www.youtube.com/watch?v=abc123"]
        self.assertEqual((yt_watch["kind"], yt_watch["downloadable"], yt_watch["download_mode"]), ("embed", True, "auto"))
        yt_channel = by_url["https://www.youtube.com/@demoofficial"]
        self.assertEqual((yt_channel["kind"], yt_channel["downloadable"]), ("embed", False))
        self.assertEqual(yt_channel["title"], "YouTube channel")
        self.assertIn("channel", yt_channel["note"])

        self.assertEqual(by_url[SITE + "/media/photos/race-1.jpg"]["media_kind"], "image")

        # Feed discoveries: enclosure, inline media URL and page items.
        self.assertIn(SITE + "/media/feed-clip.mp4", by_url)
        self.assertIn(SITE + "/media/from-description.webm", by_url)
        self.assertIn(SITE + "/news/spring-launch", by_url)
        # Sitemap discoveries (including news:title).
        self.assertIn(SITE + "/media-briefing", by_url)
        self.assertEqual(by_url[SITE + "/media-briefing"]["source_type"], "sitemap")
        self.assertIn("matched media", by_url[SITE + "/media-briefing"]["reason"])
        self.assertEqual(by_url[SITE + "/media-briefing"]["title"], "Media briefing")
        self.assertIn(SITE + "/news/launch-update", by_url)
        self.assertEqual(by_url[SITE + "/news/launch-update"]["title"], "Launch notice")
        self.assertIn("matched news", by_url[SITE + "/news/launch-update"]["reason"])
        # Noise, off-site stories, icon images and robots-disallowed URLs are excluded.
        for url in (
            SITE + "/about", SITE + "/cart", SITE + "/privacypolicy", SITE + "/login",
            SITE + "/press-contact", SITE + "/media/logo.png", "https://external.example.org/story",
            "https://other.example.net/offsite-press", SITE + "/private/secret-press",
        ):
            self.assertNotIn(url, by_url)
        self.assertIn(SITE + "/private/secret-press", [item["url"] for item in site["skipped"]])
        # Robots-disallowed URLs were never requested.
        self.assertFalse(any("/private/" in url for url in web.urls()))

        stats = payload["stats"]
        self.assertEqual(stats["http_requests"], len(web.calls))
        self.assertEqual(stats["pages_inspected"], 3)
        self.assertEqual(stats["sitemaps_parsed"], 3)
        self.assertEqual(stats["feeds_parsed"], 1)
        self.assertLessEqual(stats["http_requests"], 14)
        self.assertEqual(
            web.urls().count(SITE + "/press-kit"), 1,
            "press-kit must be fetched once (inspected) even though several links point to it",
        )
        self.assertEqual(payload["limits"]["candidates"], 30)
        self.assertEqual(payload["limits"]["inspect_pages"], 3)

    def test_limit_restricts_candidates_and_clamps(self):
        web = FakeWeb(demo_site_routes() + demo_api_routes())
        payload = self._run(web, limit=3)
        self.assertEqual(len(payload["candidates"]), 3)
        self.assertEqual(payload["limits"]["candidates"], 3)
        self.assertEqual([c["confidence"] for c in payload["candidates"]], [0.95, 0.90, 0.90])
        self.assertEqual(len(payload["sources"]), 9)  # sources are not cut by candidate limit
        web2 = FakeWeb(demo_site_routes() + demo_api_routes())
        payload2 = self._run(web2, limit=999, inspect_pages=0)
        self.assertEqual(payload2["limits"]["candidates"], research.MAX_LIMIT)
        self.assertLessEqual(len(payload2["candidates"]), research.MAX_LIMIT)
        self.assertEqual(payload2["stats"]["pages_inspected"], 0)
        self.assertEqual(payload2["sites"][0]["pages_inspected"], [])

    def test_homepage_blocked_by_robots_records_error_without_fetching(self):
        robots = "User-agent: *\nDisallow: /\n"
        web = FakeWeb(demo_site_routes(**{SITE + "/robots.txt": make_response("", robots, "text/plain")}) + demo_api_routes())
        payload = self._run(web)
        self.assertEqual(payload["candidates"], [])
        site = payload["sites"][0]
        self.assertIn("disallowed by robots.txt", site["error"])
        self.assertTrue(any(err["source"] == "research:site:demo.example" and "robots.txt" in err["message"] for err in payload["errors"]))
        self.assertNotIn(SITE + "/", web.urls())

    def test_http_403_on_homepage_is_reported_not_bypassed(self):
        web = FakeWeb(demo_site_routes(**{SITE + "/": http_error(403)}) + demo_api_routes())
        payload = self._run(web)
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["entity"]["name"], "Demo Person")
        site = payload["sites"][0]
        self.assertIn("403", site["error"])
        self.assertIn("not bypassed", site["error"])
        self.assertTrue(any(err["source"] == "research:site:demo.example" and "403" in err["message"] for err in payload["errors"]))
        # No retry or bypass attempt: the homepage was requested once.
        self.assertEqual(web.urls().count(SITE + "/"), 1)

    def test_challenge_page_is_reported(self):
        challenge = "<html><head><title>Just a moment...</title></head><body>Enable JavaScript and cookies to continue</body></html>"
        web = FakeWeb(demo_site_routes(**{SITE + "/": make_response(SITE + "/", challenge, "text/html")}) + demo_api_routes())
        payload = self._run(web)
        self.assertEqual(payload["candidates"], [])
        site = payload["sites"][0]
        self.assertIn("challenge", site["error"])
        self.assertTrue(any("challenge" in err["message"] for err in payload["errors"]))

    def test_sitemap_failure_is_reported_and_other_stages_continue(self):
        routes = demo_site_routes(**{SITE + "/sitemap.xml": http_error(500)}) + demo_api_routes()
        web = FakeWeb(routes)
        payload = self._run(web, inspect_pages=0)
        self.assertTrue(any(err["source"] == "research:sitemap:demo.example" and "500" in err["message"] for err in payload["errors"]))
        site = payload["sites"][0]
        self.assertIsNotNone(site["sitemaps"][0]["error"])
        urls = {c["url"] for c in payload["candidates"]}
        self.assertIn(SITE + "/press-kit", urls)
        self.assertIn(SITE + "/media/home-hero.mp4", urls)
        self.assertEqual(site["feeds"][0]["type"], "rss")

    def test_standard_sitemap_probe_unexpected_failure_is_reported(self):
        home = "<html><head><title>Sparse Site</title></head><body><a href='/press-kit'>Press kit</a></body></html>"
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", http_error(503)),
            (SITE + "/press-kit", make_response(SITE + "/press-kit", "<html><head><title>Press Kit</title></head><body></body></html>", "text/html")),
        ]
        web = FakeWeb(routes)
        payload = self._run(web, inspect_pages=0)
        errors = [err for err in payload["errors"] if err["source"] == "research:sitemap:demo.example"]
        self.assertEqual(len(errors), 1)
        self.assertIn("503", errors[0]["message"])
        # It kept probing the remaining standard paths after the 503.
        self.assertIn(SITE + "/sitemap_index.xml", web.urls())

    def test_wikipedia_extlinks_fallback_site_is_probed_with_lower_confidence(self):
        wiki = wiki_page_payload(
            "Demo Person", "Q1", "Fictional demo entity", "Demo Person is a fictional subject.",
            extlinks=[SITE + "/press-kit", SITE + "/news/", "https://news.example.org/demo-person"],
        )
        wd = wikidata_payload("Q1", "Demo Person", websites=[])
        web = FakeWeb(demo_site_routes() + demo_api_routes(wiki=wiki, wikidata=wd))
        payload = self._run(web, inspect_pages=3)
        self.assertEqual(payload["errors"], [])
        self.assertIsNone(payload["entity"]["official_website"])
        self.assertEqual(payload["entity"]["candidate_domains"], ["demo.example"])
        probable = [source for source in payload["sources"] if source["type"] == "probable_official_website"]
        self.assertEqual(len(probable), 1)
        self.assertFalse(probable[0]["official"])
        site = payload["sites"][0]
        self.assertEqual(site["source"], "wikipedia_external_links")
        self.assertEqual(site["final_url"], SITE + "/")
        by_url = {item["url"]: item for item in payload["candidates"]}
        press_kit = by_url[SITE + "/press-kit"]
        self.assertFalse(press_kit["official"])  # fallback site: not confirmed official
        self.assertEqual(press_kit["confidence"], 0.82)  # 0.52 base + 0.30 for keyword score 5
        clip = by_url[SITE + "/media/press-kit-clip.mp4"]
        self.assertEqual(clip["confidence"], 0.87)  # 0.82 parent + 0.05 embedded direct
        self.assertFalse(clip["official"])

    def test_inspect_page_failure_is_reported_and_others_continue(self):
        routes = demo_site_routes(**{SITE + "/press-kit": http_error(403)}) + demo_api_routes()
        web = FakeWeb(routes)
        payload = self._run(web)
        self.assertTrue(any(err["source"] == "research:inspect:demo.example" and "/press-kit" in err["message"] for err in payload["errors"]))
        site = payload["sites"][0]
        failed = [page for page in site["pages_inspected"] if page["url"] == SITE + "/press-kit"]
        self.assertEqual(len(failed), 1)
        self.assertIn("403", failed[0]["error"])
        urls = {c["url"] for c in payload["candidates"]}
        self.assertIn(SITE + "/news/", [page["url"] for page in site["pages_inspected"]])
        self.assertIn(SITE + "/media/news-clip.mp4", urls)
        self.assertIn(SITE + "/media/photos/race-1.jpg", urls)

    def test_wikipedia_down_returns_unresolved_payload_without_crashing(self):
        web = FakeWeb([(is_wiki_page, http_error(503)), (is_wiki_search, http_error(503))])
        payload = self._run(web)
        self.assertFalse(payload["entity"]["resolved"])
        self.assertEqual(payload["sites"], [])
        self.assertEqual(payload["candidates"], [])
        self.assertTrue(any(err["source"] == "wikipedia" and "503" in err["message"] for err in payload["errors"]))
        self.assertEqual(payload["stats"]["http_requests"], len(web.calls))

    def test_no_standard_sitemap_or_feed_links_probes_default_paths_once(self):
        home = "<html><head><title>Sparse Site</title></head><body><a href='/press-kit'>Press kit</a></body></html>"
        robots = "User-agent: *\nAllow: /\n"
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", robots, "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", make_response(SITE + "/sitemap.xml", '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://official.demo.example/press-kit</loc></url></urlset>', "application/xml")),
            (SITE + "/feed", make_response(SITE + "/feed", DEMO_FEED_RSS, "application/rss+xml")),
            (SITE + "/press-kit", make_response(SITE + "/press-kit", "<html><head><title>Press Kit</title></head><body>No media here.</body></html>", "text/html")),
        ]
        web = FakeWeb(routes)
        payload = self._run(web, inspect_pages=1)
        self.assertEqual(payload["errors"], [])
        urls = web.urls()
        # /sitemap.xml succeeded so the other standard sitemap paths were not probed.
        self.assertIn(SITE + "/sitemap.xml", urls)
        self.assertNotIn(SITE + "/sitemap_index.xml", urls)
        self.assertNotIn(SITE + "/wp-sitemap.xml", urls)
        # /feed succeeded so /feed/ and /rss.xml were not probed.
        self.assertIn(SITE + "/feed", urls)
        self.assertNotIn(SITE + "/feed/", urls)
        self.assertNotIn(SITE + "/rss.xml", urls)
        site = payload["sites"][0]
        self.assertEqual(site["sitemaps"][0]["found_via"], "probe (/sitemap.xml, /sitemap_index.xml, /wp-sitemap.xml)")
        self.assertEqual(site["feeds"][0]["found_via"], "probe (/feed, /feed/, /rss.xml)")
        self.assertEqual([page["url"] for page in site["pages_inspected"]], [SITE + "/press-kit"])

    def test_sitemap_child_limit_and_priority(self):
        index = ["<?xml version=\"1.0\"?><sitemapindex xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">"]
        for name in ("sitemap-authors.xml", "sitemap-tags.xml", "sitemap-news.xml", "sitemap-video.xml", "sitemap-pages.xml", "sitemap-extra.xml"):
            index.append(f"<sitemap><loc>{SITE}/{name}</loc></sitemap>")
        index.append("</sitemapindex>")
        home = "<html><head><title>Many sitemaps</title></head><body></body></html>"
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", make_response(SITE + "/sitemap.xml", "".join(index), "application/xml")),
            ("*", lambda url, **kw: make_response(url, '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>', "application/xml")),
        ]
        web = FakeWeb(routes)
        payload = self._run(web, inspect_pages=0)
        fetched_children = [url for url in web.urls() if "sitemap-" in url and not url.endswith("/sitemap.xml")]
        self.assertEqual(len(fetched_children), research.MAX_CHILD_SITEMAPS)
        # Keyword children are preferred over author/tag sitemaps.
        self.assertTrue(any("news" in url or "video" in url or "pages" in url for url in fetched_children))
        self.assertFalse(any("authors" in url for url in fetched_children))
        self.assertLessEqual(len(payload["sites"][0]["sitemaps"]), research.MAX_SITEMAP_DOCS_PER_SITE)


# --------------------------------------------------------------------------
# Optional search provider
# --------------------------------------------------------------------------

class SearchProviderTests(unittest.TestCase):
    def test_detect_provider_configuration(self):
        self.assertIsNone(research.detect_provider({}))
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_SEARXNG_URL": "https://searx.example.org/"}),
            {"name": "searxng", "base_url": "https://searx.example.org/"},
        )
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_BRAVE_API_KEY": "bk"}),
            {"name": "brave", "api_key": "bk"},
        )
        self.assertEqual(
            research.detect_provider({"TAVILY_API_KEY": "tk"}),
            {"name": "tavily", "api_key": "tk"},
        )
        both = {"SOURCE_ANYTHING_SEARXNG_URL": "https://s.example", "SOURCE_ANYTHING_BRAVE_API_KEY": "bk"}
        self.assertEqual(research.detect_provider(both)["name"], "searxng")
        self.assertEqual(research.detect_provider({**both, "SOURCE_ANYTHING_SEARCH_PROVIDER": "brave"})["name"], "brave")
        self.assertIsNone(research.detect_provider({**both, "SOURCE_ANYTHING_SEARCH_PROVIDER": "none"}))
        missing = research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "tavily"})
        self.assertEqual(missing["name"], "tavily")
        self.assertIn("SOURCE_ANYTHING_TAVILY_API_KEY", missing["error"])
        unknown = research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "altavista", "SOURCE_ANYTHING_BRAVE_API_KEY": "bk"})
        self.assertIn("unsupported search provider", unknown["error"])

    def test_searxng_provider_results_with_official_domain_boost(self):
        searx = {
            "results": [
                {"title": "Demo Person press kit", "url": SITE + "/press-kit", "content": "Official press kit", "engine": "demo"},
                {"title": "Demo Person coverage", "url": "https://news.example.org/demo-person", "content": "Third-party story", "engine": "demo"},
                {"title": "Demo Person launch film", "url": "https://www.youtube.com/watch?v=zzz999", "content": "Video", "engine": "demo"},
            ]
        }
        routes = [
            ("https://searx.example.org/search*", make_response("https://searx.example.org/search", searx, "application/json")),
        ] + demo_site_routes() + demo_api_routes()
        web = FakeWeb(routes)
        with mock.patch.object(research, "_http_request", web):
            payload = research.research("Demo Person", limit=30, env={"SOURCE_ANYTHING_SEARXNG_URL": "https://searx.example.org"})
        self.assertEqual(payload["errors"], [])
        self.assertTrue(payload["provider"]["enabled"])
        self.assertEqual(payload["provider"]["name"], "searxng")
        self.assertEqual(payload["provider"]["results_count"], 3)
        web_results = [source for source in payload["sources"] if source["type"] == "web_result"]
        self.assertEqual(len(web_results), 3)
        official = next(item for item in web_results if item["url"] == SITE + "/press-kit")
        external = next(item for item in web_results if item["url"] == "https://news.example.org/demo-person")
        self.assertTrue(official["official"])
        self.assertFalse(external["official"])
        self.assertGreater(official["confidence"], external["confidence"])
        self.assertIn("official domain match", official["reason"])
        by_url = {item["url"]: item for item in payload["candidates"]}
        self.assertIn(SITE + "/press-kit", by_url)
        self.assertIn("also_found_via", by_url[SITE + "/press-kit"])
        ext_cand = by_url["https://news.example.org/demo-person"]
        self.assertEqual(ext_cand["source_type"], "search")
        self.assertFalse(ext_cand["official"])
        self.assertIn("searxng search result #2", ext_cand["reason"])
        self.assertEqual(ext_cand["snippet"], "Third-party story")
        yt_cand = by_url["https://www.youtube.com/watch?v=zzz999"]
        self.assertEqual((yt_cand["kind"], yt_cand["downloadable"], yt_cand["source_type"]), ("embed", True, "search"))

    def test_provider_failure_is_reported_and_rest_continues(self):
        routes = [("https://searx.example.org/search*", http_error(429))] + demo_site_routes() + demo_api_routes()
        web = FakeWeb(routes)
        with mock.patch.object(research, "_http_request", web):
            payload = research.research("Demo Person", limit=6, env={"SOURCE_ANYTHING_SEARXNG_URL": "https://searx.example.org"})
        self.assertEqual(payload["provider"]["name"], "searxng")
        self.assertIn("429", payload["provider"]["error"])
        self.assertTrue(any(err["source"] == "provider:searxng" and "429" in err["message"] for err in payload["errors"]))
        self.assertGreater(len(payload["candidates"]), 0)
        self.assertEqual(payload["entity"]["name"], "Demo Person")

    def test_brave_and_tavily_request_shapes(self):
        brave = {"web": {"results": [{"title": "Brave hit", "url": "https://example.org/a", "description": "Brave snippet"}]}}
        web = FakeWeb([("https://api.search.brave.com/res/v1/web/search*", make_response("", brave, "application/json"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider({"name": "brave", "api_key": "secret-brave"}, "demo query", 5, 5)
        self.assertIsNone(result["error"])
        self.assertEqual(result["results"][0]["title"], "Brave hit")
        self.assertEqual(result["results"][0]["snippet"], "Brave snippet")
        call = web.calls[0]
        self.assertIn("q=demo+query", call["url"])
        self.assertIn("count=5", call["url"])
        self.assertEqual(call["headers"]["X-Subscription-Token"], "secret-brave")

        tavily = {"results": [{"title": "Tavily hit", "url": "https://example.org/b", "content": "Tavily snippet"}]}
        web = FakeWeb([("https://api.tavily.com/search", make_response("", tavily, "application/json"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider({"name": "tavily", "api_key": "secret-tavily"}, "demo query", 4, 5)
        self.assertIsNone(result["error"])
        self.assertEqual(result["results"][0]["url"], "https://example.org/b")
        call = web.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["data"]["api_key"], "secret-tavily")
        self.assertEqual(call["data"]["max_results"], 4)
        self.assertEqual(call["headers"]["Authorization"], "Bearer secret-tavily")

    def test_provider_errors_are_returned_not_raised(self):
        web = FakeWeb([("https://searx.example.org/search*", make_response("", "not json", "text/html"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider({"name": "searxng", "base_url": "https://searx.example.org"}, "q", 3, 5)
        self.assertIn("invalid JSON", result["error"])
        missing = research.run_search_provider(research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "brave"}), "q", 3, 5)
        self.assertIn("SOURCE_ANYTHING_BRAVE_API_KEY", missing["error"])
        web2 = FakeWeb(demo_site_routes() + demo_api_routes())
        with mock.patch.object(research, "_http_request", web2):
            payload = research.research("Demo Person", limit=3, env={"SOURCE_ANYTHING_SEARCH_PROVIDER": "altavista", "SOURCE_ANYTHING_BRAVE_API_KEY": "bk"})
        # Unknown provider is reported, keyless research still runs.
        self.assertTrue(any(err["source"] == "provider:altavista" for err in payload["errors"]))
        self.assertTrue(payload["entity"]["resolved"])


# --------------------------------------------------------------------------
# CLI and rendering
# --------------------------------------------------------------------------

class CliTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"}, clear=True)
        self._env.start()
        self.addCleanup(self._env.stop)

    def _run_cli(self, argv, web):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(research, "_http_request", web), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = sa.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_parser_research_flags(self):
        parser = sa.build_parser()
        args = parser.parse_args(["research", "Lewis", "Hamilton", "--limit", "5", "--json"])
        self.assertEqual(args.command, "research")
        self.assertEqual(args.subject, ["Lewis", "Hamilton"])
        self.assertEqual(args.limit, 5)
        self.assertTrue(args.json)
        self.assertIs(args.func, sa.cmd_research)
        defaults = parser.parse_args(["research", "Apollo 11"])
        self.assertEqual(defaults.limit, 12)
        self.assertFalse(defaults.json)

    def test_research_json_payload_shape(self):
        web = FakeWeb(demo_site_routes() + demo_api_routes())
        code, out, err = self._run_cli(["research", "Demo Person", "--limit", "4", "--json"], web)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        for key in ("subject", "generated_at", "entity", "sources", "sites", "candidates", "provider", "errors", "limits", "stats"):
            self.assertIn(key, payload)
        self.assertEqual(payload["subject"], "Demo Person")
        self.assertEqual(payload["limits"]["candidates"], 4)
        self.assertEqual(len(payload["candidates"]), 4)
        self.assertEqual(payload["errors"], [])
        for candidate in payload["candidates"]:
            for key in ("url", "kind", "title", "confidence", "reason", "found_on", "official", "downloadable", "download_mode", "source_type", "category", "note"):
                self.assertIn(key, candidate)
        for source in payload["sources"]:
            for key in ("type", "url", "title", "confidence", "reason", "official"):
                self.assertIn(key, source)
        self.assertEqual(err, "")

    def test_research_markdown_output(self):
        web = FakeWeb(demo_site_routes() + demo_api_routes())
        code, out, err = self._run_cli(["research", "Demo Person", "--limit", "3"], web)
        self.assertEqual(code, 0, err)
        self.assertIn("## Research — Demo Person", out)
        self.assertIn("**Entity:** Demo Person — Fictional demo entity", out)
        self.assertIn("### Official sources", out)
        self.assertIn("### Page & media candidates (3)", out)
        self.assertIn("1. **", out)
        self.assertIn("Why: ", out)
        self.assertIn("### Sites probed (1)", out)
        self.assertIn("Search provider: none configured (keyless mode)", out)
        self.assertIn("Confidence and discovery reasons describe how a candidate was found", out)

    def test_research_unresolved_subject_returns_nonzero_and_reports_error(self):
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki_page_payload("Nobody Here", missing=True))),
            (is_wiki_search, make_response("", wiki_search_payload([]))),
        ])
        code, out, _ = self._run_cli(["research", "Nobody Here", "--json"], web)
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["entity"]["resolved"])
        self.assertEqual(payload["candidates"], [])
        self.assertTrue(any(err["source"] == "wikipedia" for err in payload["errors"]))
        md_code, md_out, _ = self._run_cli(["research", "Nobody Here"], FakeWeb([
            (is_wiki_page, make_response("", wiki_page_payload("Nobody Here", missing=True))),
            (is_wiki_search, make_response("", wiki_search_payload([]))),
        ]))
        self.assertEqual(md_code, 1)
        self.assertIn("_No page or media candidates discovered._", md_out)
        self.assertIn("### Errors (1)", md_out)

    def test_research_empty_subject_is_rejected(self):
        args = argparse.Namespace(subject=["  "], limit=5, json=True)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(research, "research") as mocked, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = sa.cmd_research(args)
        self.assertEqual(code, 2)
        mocked.assert_not_called()
        self.assertIn("must not be empty", stderr.getvalue())


# --------------------------------------------------------------------------
# sa.py find --research integration
# --------------------------------------------------------------------------

OPEN_RESULT = {
    "query": "Apollo 11", "kind": "all",
    "results": [{
        "source": "wikimedia", "kind": "image", "title": "Apollo 11 launch.jpg",
        "page_url": "https://commons.wikimedia.org/wiki/File:Apollo_11_launch.jpg",
        "media_url": "https://upload.wikimedia.org/apollo11.jpg", "license": "Public domain",
    }],
    "errors": [],
}


class FindResearchTests(unittest.TestCase):
    def test_find_without_research_is_unchanged(self):
        with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
            sa.research, "research"
        ) as mocked:
            payload = sa.run_find("Apollo 11", sources=["wikimedia"], allow_install=False)
        mocked.assert_not_called()
        self.assertNotIn("research", payload)
        markdown = sa.render_find_markdown(payload)
        self.assertNotIn("Research", markdown)
        self.assertIn("### Open sources", markdown)
        self.assertIn("Apollo 11 launch.jpg", markdown)

    def test_find_research_merges_section_and_errors_in_parallel_path(self):
        fake = fake_research_payload(with_errors=True)
        with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
            sa.research, "research", return_value=fake
        ) as mocked, mock.patch.object(sa, "download_any") as downloader:
            payload = sa.run_find("Apollo 11", sources=["wikimedia"], allow_install=False, research_enabled=True, research_limit=7)
        mocked.assert_called_once_with("Apollo 11", limit=7)
        downloader.assert_not_called()
        self.assertEqual(payload["research"]["entity"]["name"], "Apollo 11")
        self.assertEqual(len(payload["research"]["candidates"]), 5)
        self.assertIn({"source": "research:wikidata", "message": "lookup timed out"}, payload["errors"])
        # Existing search results are still present and unchanged.
        self.assertEqual(payload["open"]["results"][0]["title"], "Apollo 11 launch.jpg")
        self.assertEqual(payload["angles"], [{"name": "general", "query": "Apollo 11", "candidates": []}])
        self.assertNotIn("out_dir", payload)

        markdown = sa.render_find_markdown(payload)
        self.assertIn("**5** research candidates", markdown)
        self.assertIn("### Research — Apollo 11", markdown)
        self.assertIn("#### Official sources (2)", markdown)
        self.assertIn("#### Page & media candidates (5)", markdown)
        self.assertIn("Apollo 11 launch.jpg", markdown)
        self.assertIn("research:wikidata: lookup timed out", markdown)
        # The research error appears once (Notes and errors), not duplicated inside the research section.
        self.assertEqual(markdown.count("lookup timed out"), 1)
        self.assertNotIn("#### Errors", markdown)

    def test_find_research_exception_is_reported_and_find_still_returns_results(self):
        with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
            sa.research, "research", side_effect=RuntimeError("research exploded")
        ):
            payload = sa.run_find("Apollo 11", sources=["wikimedia"], allow_install=False, research_enabled=True)
        self.assertIn("research", payload)
        self.assertEqual(payload["research"]["candidates"], [])
        self.assertFalse(payload["research"]["entity"]["resolved"])
        self.assertEqual(payload["research"]["errors"], [{"source": "research", "message": "research exploded"}])
        self.assertIn({"source": "research:research", "message": "research exploded"}, payload["errors"])
        self.assertEqual(payload["open"]["results"][0]["title"], "Apollo 11 launch.jpg")
        markdown = sa.render_find_markdown(payload)
        self.assertIn("_No page or media candidates discovered._", markdown)
        self.assertIn("research:research: research exploded", markdown)

    def test_find_research_download_path_uses_download_any_and_records_provenance(self):
        fake = fake_research_payload()
        calls = []

        def fake_download_any(url, out_dir, **kwargs):
            calls.append({"url": url, "out_dir": str(out_dir), "kwargs": kwargs})
            if url.endswith("/broken"):
                raise RuntimeError("embedded candidates failed: HTTP 403")
            name = Path(url).name or "index.html"
            return [{
                "entry": {
                    "file": name,
                    "source_url": url,
                    "direct_url": None,
                    "title": "Downloaded " + name,
                    "publisher": "official.demo.example",
                    "creator": "official.demo.example",
                    "license": sa.NO_LICENSE,
                    "license_url": None,
                    "rights_note": sa.RIGHTS_NOTE,
                    "section": None,
                    "method": "embedded-direct" if kwargs.get("embedded") else "yt-dlp",
                    "downloaded_at": "2026-12-21T00:00:00Z",
                    "bytes": 100,
                },
                "path": str(Path(out_dir) / name),
            }]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "footage" / "apollo-11"
            with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
                sa.research, "research", return_value=fake
            ), mock.patch.object(sa, "download_any", side_effect=fake_download_any):
                payload = sa.run_find(
                    "Apollo 11", sources=["wikimedia"], allow_install=False,
                    research_enabled=True, download_n=2, out_dir=str(out_dir),
                )
            # press-kit (embedded, ok), broken (embedded, fails), b-roll (auto, ok) -> stops at 2.
            self.assertEqual([call["url"] for call in calls], [
                "https://official.demo.example/press-kit",
                "https://official.demo.example/broken",
                "https://official.demo.example/media/b-roll.mp4",
            ])
            self.assertTrue(calls[0]["kwargs"]["embedded"])
            self.assertTrue(calls[1]["kwargs"]["embedded"])
            self.assertFalse(calls[2]["kwargs"]["embedded"])
            self.assertEqual(calls[0]["kwargs"]["limit"], 1)
            self.assertEqual(calls[0]["kwargs"]["allow_install"], False)
            self.assertEqual(len(payload["downloads"]), 2)
            self.assertEqual([d["angle"] for d in payload["downloads"]], ["research", "research"])
            # Existing find behaviour still reports that YouTube was excluded from --sources.
            self.assertEqual(
                [item for item in payload["download_errors"] if item["source"] == "youtube"],
                [{"source": "youtube", "message": "download skipped: YouTube is not in --sources"}],
            )
            research_errors = [item for item in payload["download_errors"] if item["source"] == "research"]
            self.assertEqual(len(research_errors), 1)
            err = research_errors[0]
            self.assertEqual(err["url"], "https://official.demo.example/broken")
            self.assertIn("403", err["message"])
            manifest_path = Path(payload["manifest"])
            self.assertTrue(manifest_path.exists())
            self.assertTrue(Path(payload["credits"]).exists())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 2)
            first, second = manifest["assets"]
            self.assertEqual(first["angle"], "research")
            self.assertEqual(first["file"], "press-kit")
            self.assertEqual(first["research"]["subject"], "Apollo 11")
            self.assertEqual(first["research"]["entity"], "Apollo 11")
            self.assertEqual(first["research"]["kind"], "page")
            self.assertEqual(first["research"]["confidence"], 0.90)
            self.assertEqual(first["research"]["reason"], "homepage link: matched press kit")
            self.assertEqual(first["research"]["found_on"], "https://official.demo.example/")
            self.assertTrue(first["research"]["official"])
            self.assertEqual(second["research"]["kind"], "media")
            self.assertEqual(second["file"], "b-roll.mp4")
            self.assertIn("research", Path(payload["credits"]).read_text(encoding="utf-8"))
            self.assertEqual(payload["out_dir"], str(out_dir.resolve()))
            markdown = sa.render_find_markdown(payload)
            self.assertIn("### Downloaded (2)", markdown)
            self.assertIn("[research]", markdown)
            self.assertIn("research: embedded candidates failed: HTTP 403", markdown)

    def test_find_research_download_with_no_downloadable_candidates(self):
        fake = fake_research_payload()
        fake["candidates"] = [c for c in fake["candidates"] if not c["downloadable"]]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=dict(OPEN_RESULT)
        ), mock.patch.object(sa.research, "research", return_value=fake), mock.patch.object(sa, "download_any") as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["wikimedia"], allow_install=False,
                research_enabled=True, download_n=2, out_dir=str(Path(tmp) / "out"),
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertIn({"source": "research", "message": "no research candidates to download"}, payload["download_errors"])

    def test_find_research_download_skips_when_download_flag_is_absent(self):
        fake = fake_research_payload()
        with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
            sa.research, "research", return_value=fake
        ), mock.patch.object(sa, "download_any") as downloader:
            payload = sa.run_find("Apollo 11", sources=["wikimedia"], allow_install=False, research_enabled=True, download_open_n=0)
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertEqual(payload["download_errors"], [])
        self.assertNotIn("out_dir", payload)

    def test_find_research_with_cli_parser_and_cmd_find(self):
        parser = sa.build_parser()
        args = parser.parse_args(["find", "Apollo 11", "--research", "--download", "2", "--research-limit", "5", "--json"])
        self.assertTrue(args.research)
        self.assertEqual(args.download, 2)
        self.assertEqual(args.research_limit, 5)
        args.sources = ["wikimedia"]
        minimal = {
            "subject": "Apollo 11", "pack": None, "sources": ["wikimedia"], "youtube_searched": False,
            "open_searched": True, "angles": [{"name": "general", "query": "Apollo 11", "candidates": []}],
            "open": {"results": [], "errors": []}, "errors": [], "downloads": [], "download_errors": [],
            "research": fake_research_payload(),
        }
        stdout = io.StringIO()
        with mock.patch.object(sa, "run_find", return_value=minimal) as mocked, contextlib.redirect_stdout(stdout):
            code = sa.cmd_find(args)
        self.assertEqual(code, 0)
        self.assertEqual(mocked.call_args.kwargs["research_enabled"], True)
        self.assertEqual(mocked.call_args.kwargs["research_limit"], 5)
        self.assertEqual(json.loads(stdout.getvalue())["research"]["subject"], "Apollo 11")

    def test_render_find_markdown_research_only_payload(self):
        payload = {
            "subject": "Apollo 11", "pack": None, "youtube_searched": False, "open_searched": False,
            "angles": [{"name": "general", "query": "Apollo 11", "candidates": []}], "open": None,
            "research": fake_research_payload(), "errors": [], "downloads": [], "download_errors": [],
        }
        text = sa.render_find_markdown(payload)
        self.assertIn("Found **5** research candidates.", text)
        self.assertIn("### Research — Apollo 11", text)
        self.assertNotIn("Open sources", text)


# --------------------------------------------------------------------------
# Real urllib transport against a local HTTP server (no external network)
# --------------------------------------------------------------------------

class LocalServerIntegrationTests(unittest.TestCase):
    """Exercise the real research fetcher and download_any against 127.0.0.1."""

    @classmethod
    def setUpClass(cls) -> None:
        clip = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 400
        routes = {
            "/": (200, "text/html; charset=utf-8", b"<html><head><title>Local Studio</title></head><body>"
                  b"<a href='/press-kit'>Press kit</a><a href='/clip.mp4'>Download B-roll</a></body></html>"),
            "/press-kit": (200, "text/html; charset=utf-8", b"<html><head><title>Press Kit</title></head><body>"
                           b"<video controls><source src='/clip.mp4' type='video/mp4'></video></body></html>"),
            "/clip.mp4": (200, "video/mp4", clip),
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                status, ctype, body = routes.get(self.path, (404, "text/plain", b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_research_url_subject_and_find_research_download_real_transport(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"}, clear=False
        ), mock.patch.object(
            sa.scout, "scout", return_value={"query": self.base, "kind": "all", "results": [], "errors": []}
        ):
            out_dir = Path(tmp) / "out"
            payload = sa.run_find(
                self.base + "/", sources=["wikimedia"], research_enabled=True, download_n=1,
                out_dir=str(out_dir), allow_install=False, timeout=30,
            )
            research = payload["research"]
            self.assertEqual(research["errors"], [])
            self.assertTrue(research["entity"]["resolved"])
            self.assertEqual(research["entity"]["official_website"], self.base + "/")
            site = research["sites"][0]
            self.assertEqual(site["source"], "subject_url")
            self.assertEqual(site["final_url"], self.base + "/")
            self.assertEqual([page["url"] for page in site["pages_inspected"]], [self.base + "/press-kit"])
            cands = {item["url"]: item for item in research["candidates"]}
            clip = cands[self.base + "/clip.mp4"]
            self.assertEqual(clip["kind"], "media")
            self.assertEqual(clip["source_type"], "inspect")
            self.assertEqual(clip["confidence"], 0.95)
            self.assertEqual(clip["download_mode"], "auto")
            self.assertIn(self.base + "/press-kit", cands)
            self.assertEqual(cands[self.base + "/press-kit"]["confidence"], 0.90)

            self.assertEqual(len(payload["downloads"]), 1)
            downloaded = payload["downloads"][0]
            self.assertEqual(downloaded["angle"], "research")
            self.assertEqual(downloaded["entry"]["research"]["kind"], "media")
            self.assertEqual(downloaded["entry"]["research"]["confidence"], 0.95)
            self.assertTrue(Path(downloaded["path"]).exists())
            self.assertTrue(downloaded["path"].endswith(".mp4"))
            manifest = json.loads((out_dir / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 1)
            asset = manifest["assets"][0]
            self.assertEqual(asset["angle"], "research")
            self.assertEqual(asset["source_url"], self.base + "/clip.mp4")
            self.assertEqual(asset["research"]["found_on"], self.base + "/press-kit")
            self.assertEqual(asset["research"]["reason"], "embedded on inspected page %s/press-kit (<source>)" % self.base)
            self.assertIn("not detected", asset["license"].lower())
            self.assertTrue((out_dir / "CREDITS.md").exists())
            self.assertIn("Shot type:** research", (out_dir / "CREDITS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

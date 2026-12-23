#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for research.py and its sa.py integration (stdlib only, no network)."""
from __future__ import annotations

import argparse
import contextlib
import io
import copy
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
            "official_domains": ["demo.example"], "query_type": "entity",
            "resolution": {"status": "resolved", "method": "exact_title", "confidence": 0.95, "reason": "test fixture", "checks": {}},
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
                "kind": "page", "category": "press_kit", "title": "Apollo 11 Press Kit",
                "url": "https://official.demo.example/press-kit", "confidence": 0.90, "score": 5.3,
                "reason": "homepage link: matched press kit", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "embedded", "media_kind": None, "license_url": None, "note": None,
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": True, "role": "download_candidate", "auto_download_reason": None,
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            },
            {
                "kind": "page", "category": "media", "title": "Apollo 11 Broken page",
                "url": "https://official.demo.example/broken", "confidence": 0.88, "score": 4.0,
                "reason": "homepage link: matched media", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "embedded", "media_kind": None, "license_url": None, "note": None,
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": True, "role": "download_candidate", "auto_download_reason": None,
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            },
            {
                "kind": "media", "category": "video", "title": "Apollo 11 B-roll",
                "url": "https://official.demo.example/media/b-roll.mp4", "confidence": 0.86, "score": 4.9,
                "reason": "homepage link: matched b roll", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": True,
                "download_mode": "auto", "media_kind": "video", "license_url": None, "note": None,
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": True, "role": "download_candidate", "auto_download_reason": None,
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            },
            {
                "kind": "media", "category": "video", "title": "Unrelated Dragonfly rotorcraft",
                "url": "https://official.demo.example/media/dragonfly.mp4", "confidence": 0.85, "score": 4.5,
                "reason": "homepage embed", "found_on": "https://official.demo.example/",
                "source_type": "homepage_embed", "official": True, "downloadable": True,
                "download_mode": "auto", "media_kind": "video", "license_url": None, "note": None,
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": False, "role": "lead",
                "auto_download_reason": "subject/relevance match failed",
                "relevance": {"relevant": False, "matched_tokens": [], "basis": "fixture"},
            },
            {
                "kind": "document", "category": "document", "title": "Press kit PDF",
                "url": "https://official.demo.example/press-kit.pdf", "confidence": 0.84, "score": 6.0,
                "reason": "homepage link: matched press kit", "found_on": "https://official.demo.example/",
                "source_type": "official_site", "official": True, "downloadable": False,
                "download_mode": None, "media_kind": "document", "license_url": None, "note": "document",
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": False, "role": "lead",
                "auto_download_reason": "candidate is not downloadable",
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            },
            {
                "kind": "embed", "category": "video", "title": "YouTube channel (demoofficial)",
                "url": "https://www.youtube.com/@demoofficial", "confidence": 0.78, "score": 3.0,
                "reason": "homepage link: matched video (YouTube channel/profile link)",
                "found_on": "https://official.demo.example/", "source_type": "official_site",
                "official": True, "downloadable": False, "download_mode": None, "media_kind": "video",
                "license_url": None, "note": "YouTube channel/profile link",
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": False, "role": "lead",
                "auto_download_reason": "candidate is not downloadable",
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            },
        ],
        "download_candidates": [
            {
                "url": "https://official.demo.example/press-kit", "title": "Apollo 11 Press Kit",
                "confidence": 0.90, "kind": "page",
            },
            {
                "url": "https://official.demo.example/broken", "title": "Apollo 11 Broken page",
                "confidence": 0.88, "kind": "page",
            },
            {
                "url": "https://official.demo.example/media/b-roll.mp4", "title": "Apollo 11 B-roll",
                "confidence": 0.86, "kind": "media",
            },
        ],
        "leads": [
            "https://official.demo.example/media/dragonfly.mp4",
            "https://official.demo.example/press-kit.pdf",
            "https://www.youtube.com/@demoofficial",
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

    def test_parse_sitemap_video_entries_extract_title_locations_and_description(self):
        sitemap = """<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
                xmlns:video="http://www.google.com/schemas/sitemap-video/1.1">
          <url><loc>https://example.org/film</loc>
            <video:video>
              <video:title>Rare restored launch film</video:title>
              <video:content_loc>https://cdn.example.org/launch.mp4</video:content_loc>
              <video:player_loc>https://player.vimeo.com/video/123</video:player_loc>
              <video:description>Restored launch footage</video:description>
              <video:duration>90</video:duration>
            </video:video>
          </url>
        </urlset>"""
        parsed = research.parse_sitemap(sitemap)
        entry = parsed["urls"][0]
        self.assertEqual(entry["title"], "Rare restored launch film")
        self.assertEqual(len(entry["videos"]), 1)
        video = entry["videos"][0]
        self.assertEqual(video["content_loc"], "https://cdn.example.org/launch.mp4")
        self.assertEqual(video["player_loc"], "https://player.vimeo.com/video/123")
        self.assertEqual(video["description"], "Restored launch footage")
        self.assertEqual(video["duration"], "90")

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
# Regression tests: query intent, relevance gating, official-domain trust,
# probe short-circuiting and entity profile normalization
# --------------------------------------------------------------------------

class ResearchCorrectnessRegressionTests(unittest.TestCase):
    def _run(self, subject, web, **kwargs):
        kwargs.setdefault("env", {"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"})
        with mock.patch.object(research, "_http_request", web):
            return research.research(subject, **kwargs)

    def test_event_news_and_generic_queries_skip_wikipedia_and_probing(self):
        wiki_search = wiki_search_payload([{"title": "Hapoel Tel Aviv F.C."}])
        wiki_page = wiki_page_payload(
            "Hapoel Tel Aviv F.C.", "Q206585", "Association football club in Israel",
            "Hapoel Tel Aviv F.C. is an Israeli football club.",
        )
        wd = wikidata_payload("Q206585", "Hapoel Tel Aviv F.C.", websites=["https://www.htafc.co.il/"])
        for subject, expected_type in (
            ("Tel Aviv protests December 2026", "event"),
            ("France cost-of-living protests December 2026", "event"),
            ("rainy city street at night b-roll", "generic"),
        ):
            with self.subTest(subject=subject):
                web = FakeWeb([
                    (is_wiki_page, make_response("", wiki_page)),
                    (is_wiki_search, make_response("", wiki_search)),
                    (is_wikidata, make_response("", wd)),
                ])
                payload = self._run(subject, web)
                self.assertEqual(payload["entity"]["query_type"], expected_type)
                self.assertFalse(payload["entity"]["resolved"])
                self.assertIsNone(payload["entity"]["wikipedia"])
                self.assertEqual(payload["entity"]["alternatives"], [])
                self.assertEqual(payload["entity"]["resolution"]["status"], "skipped")
                self.assertEqual(payload["sites"], [])
                self.assertEqual(payload["candidates"], [])
                self.assertEqual(payload["download_candidates"], [])
                self.assertEqual(web.calls, [])  # no Wikipedia/Wikidata request at all
                self.assertTrue(any(err["source"] == "entity" for err in payload["errors"]))

    def test_event_query_provider_leads_are_not_auto_download_candidates(self):
        searx = {"results": [
            {"title": "Tel Aviv protests coverage", "url": "https://news.example.org/tel-aviv-protests", "content": "Report"},
        ]}
        web = FakeWeb([
            ("https://searx.example.org/search*", make_response("https://searx.example.org/search", searx, "application/json")),
        ])
        with mock.patch.object(research, "_http_request", web):
            payload = research.research(
                "Tel Aviv protests December 2026", env={"SOURCE_ANYTHING_SEARXNG_URL": "https://searx.example.org"}
            )
        self.assertEqual(payload["sites"], [])
        self.assertEqual(len(payload["candidates"]), 1)
        cand = payload["candidates"][0]
        self.assertFalse(cand["official"])
        self.assertFalse(cand["auto_download"])
        self.assertEqual(cand["role"], "lead")
        self.assertIn("leads only", cand["auto_download_reason"] or "")
        self.assertEqual(payload["download_candidates"], [])
        self.assertEqual(payload["leads"], ["https://news.example.org/tel-aviv-protests"])
        self.assertFalse(any("wikipedia.org" in url or "wikidata.org" in url for url in web.urls()))

    def test_weak_wikipedia_search_match_is_rejected_not_forced(self):
        subject = "Springfield Armory historic site"
        search = wiki_search_payload([
            {"title": "Springfield, Illinois"},
            {"title": "List of songs about Springfield"},
        ])
        springfield = wiki_page_payload(
            "Springfield, Illinois", "Q1", "Capital city of Illinois",
            "Springfield is the capital city of Illinois.",
        )
        list_page = wiki_page_payload(
            "List of songs about Springfield", "Q2", "Song list", "A list of songs.",
        )

        def page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == subject:
                return make_response(url, wiki_page_payload(subject, missing=True))
            if title == "List of songs about Springfield":
                return make_response(url, list_page)
            if title == "Springfield, Illinois":
                return make_response(url, springfield)
            return make_response(url, wiki_page_payload(title or subject, missing=True))

        web = FakeWeb([
            (is_wiki_page, page_handler),
            (is_wiki_search, make_response("", search)),
            (is_wikidata, make_response("", wikidata_payload("Q1", "Springfield, Illinois"))),
        ])
        errors = []
        entity, sources, sites = research.resolve_entity(subject, research.Fetcher(transport=web), errors=errors)
        self.assertFalse(entity["resolved"])
        self.assertIsNone(entity["wikipedia"])
        self.assertEqual(sources, [])
        self.assertEqual(sites, [])
        self.assertEqual(entity["resolution"]["status"], "unresolved")
        self.assertIn("weak", entity["resolution"]["reason"])
        titles = [item["title"] for item in entity["alternatives"]]
        self.assertIn("Springfield, Illinois", titles)
        self.assertFalse(any(is_wikidata(call["url"]) for call in web.calls))
        self.assertTrue(any(err["source"] == "entity" for err in errors))

    def test_ambiguous_wikipedia_search_match_is_flagged_not_resolved(self):
        disambig = wiki_page_payload("Mercury", "Q308", disambiguation=True)
        planet = wiki_page_payload("Mercury (planet)", "Q308", "Planet", "Mercury is the smallest planet.")
        element = wiki_page_payload("Mercury (element)", "Q925", "Chemical element", "Mercury is a chemical element.")
        search = wiki_search_payload([{"title": "Mercury (planet)"}, {"title": "Mercury (element)"}])

        def page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == "Mercury":
                return make_response(url, disambig)
            if title == "Mercury (element)":
                return make_response(url, element)
            return make_response(url, planet)

        web = FakeWeb([
            (is_wiki_page, page_handler),
            (is_wiki_search, make_response("", search)),
            (is_wikidata, make_response("", wikidata_payload("Q308", "Mercury"))),
        ])
        errors = []
        entity, _, sites = research.resolve_entity("Mercury", research.Fetcher(transport=web), errors=errors)
        self.assertFalse(entity["resolved"])
        self.assertEqual(entity["resolution"]["status"], "ambiguous")
        self.assertIn("ambiguous", entity["resolution"]["reason"])
        self.assertEqual(sites, [])
        self.assertFalse(any(is_wikidata(call["url"]) for call in web.calls))
        self.assertTrue(any("ambiguous" in err["message"] for err in errors))

    def test_disambiguation_only_search_returns_leads_not_entity(self):
        disambig = wiki_page_payload("Mercury", "Q308", disambiguation=True)
        search = wiki_search_payload([{"title": "Mercury (disambiguation)"}])

        def page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == "Mercury":
                return make_response(url, disambig)
            return make_response(url, wiki_page_payload(title, disambiguation=True))

        web = FakeWeb([(is_wiki_page, page_handler), (is_wiki_search, make_response("", search))])
        errors = []
        entity, sources, sites = research.resolve_entity("Mercury", research.Fetcher(transport=web), errors=errors)
        self.assertFalse(entity["resolved"])
        self.assertEqual(entity["resolution"]["status"], "unresolved")
        self.assertIn("disambiguation", entity["resolution"]["reason"])
        self.assertEqual(entity["alternatives"][0]["title"], "Mercury (disambiguation)")
        self.assertEqual(sources, [])
        self.assertEqual(sites, [])

    def test_type_qualifier_mismatch_is_rejected(self):
        subject = "Dune film"
        search = wiki_search_payload([{"title": "Dune Film"}])
        novel = wiki_page_payload(
            "Dune Film", "Q1939", "1965 science fiction novel",
            "Dune is a 1965 novel by Frank Herbert.",
        )

        def page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == subject:
                return make_response(url, wiki_page_payload(subject, missing=True))
            return make_response(url, novel)

        web = FakeWeb([
            (is_wiki_page, page_handler),
            (is_wiki_search, make_response("", search)),
            (is_wikidata, make_response("", wikidata_payload("Q1939", "Dune film"))),
        ])
        entity, _, sites = research.resolve_entity(subject, research.Fetcher(transport=web))
        self.assertFalse(entity["resolved"])
        self.assertIn("type", entity["resolution"]["reason"])
        self.assertEqual(sites, [])
        self.assertFalse(any(is_wikidata(call["url"]) for call in web.calls))

    def test_fallback_homepage_og_video_without_subject_match_is_not_harvested(self):
        site = "https://www.nasa.gov"
        wiki = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.",
            extlinks=[site + "/mission_pages/apollo/1", site + "/mission_pages/apollo/2"],
        )
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])
        home = (
            "<html><head><title>NASA</title>"
            "<meta property=\"og:video\" content=\"https://cdn.nasa.gov/dragonfly-landscape.mp4\">"
            "</head><body><a href=\"/news/\">News</a><a href=\"/media/\">Media</a></body></html>"
        )
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
            (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (site + "/", make_response(site + "/", home, "text/html")),
        ])
        payload = self._run("Apollo 11", web)
        self.assertEqual(len(payload["sites"]), 1)
        self.assertIn("not subject-relevant", payload["sites"][0]["short_circuit"])
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["download_candidates"], [])
        self.assertFalse(any("dragonfly" in call["url"] for call in web.calls))
        self.assertNotIn("dragonfly", json.dumps(payload))
        self.assertFalse(any("/news/" in call["url"] for call in web.calls))

    def test_official_homepage_video_requires_relevance_and_only_relevant_pages_are_inspected(self):
        site = "https://www.nasa.gov"
        wiki = wiki_page_payload("Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.")
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[site + "/"])
        home = (
            "<html><head><title>NASA</title>"
            "<meta property=\"og:video\" content=\"https://cdn.nasa.gov/dragonfly.mp4\">"
            "</head><body><a href=\"/apollo-11/media\">Apollo 11 media</a></body></html>"
        )
        media_page = (
            "<html><head><title>Apollo 11 Media</title></head>"
            "<body><video controls><source src=\"/apollo-11/clip.mp4\" type=\"video/mp4\"></video></body></html>"
        )
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
            (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (site + "/", make_response(site + "/", home, "text/html")),
            (site + "/apollo-11/media", make_response(site + "/apollo-11/media", media_page, "text/html")),
        ])
        payload = self._run("Apollo 11", web, limit=20)
        urls = {c["url"]: c for c in payload["candidates"]}
        self.assertNotIn("https://cdn.nasa.gov/dragonfly.mp4", urls)
        self.assertEqual(payload["sites"][0]["skipped_embedded"], 1)
        clip = urls[site + "/apollo-11/clip.mp4"]
        self.assertTrue(clip["auto_download"])
        self.assertEqual(clip["role"], "download_candidate")
        self.assertEqual(clip["page_title"], "Apollo 11 Media")
        self.assertEqual(clip["page_origin"], site)
        self.assertEqual(clip["found_on"], site + "/apollo-11/media")
        self.assertIn(clip["url"], [item["url"] for item in payload["download_candidates"]])
        page = urls[site + "/apollo-11/media"]
        self.assertTrue(page["auto_download"])

    def test_relevant_official_homepage_embed_keeps_origin_evidence_and_auto_downloads(self):
        site = "https://official.demo.example"
        wiki = wiki_page_payload("Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.")
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[site + "/"])
        home = (
            "<html><head><title>Apollo 11 Official Site</title>"
            "<meta property=\"og:video\" content=\"/media/apollo-hero.mp4\">"
            "</head><body></body></html>"
        )
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
            (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (site + "/", make_response(site + "/", home, "text/html")),
        ])
        payload = self._run("Apollo 11", web)
        hero = next(c for c in payload["candidates"] if c["url"] == site + "/media/apollo-hero.mp4")
        self.assertEqual(hero["source_type"], "homepage_embed")
        self.assertEqual(hero["page_title"], "Apollo 11 Official Site")
        self.assertEqual(hero["page_origin"], site)
        self.assertTrue(hero["auto_download"])
        self.assertIn(hero["url"], [item["url"] for item in payload["download_candidates"]])

    def test_unrelated_media_on_official_site_is_lead_not_auto_download(self):
        site = "https://studio.example"
        wiki = wiki_page_payload("Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.")
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[site + "/"])
        home = (
            "<html><head><title>Studio</title></head><body>"
            "<a href=\"/media/dragonfly.mp4\">Dragonfly rotorcraft</a>"
            "<a href=\"/media/apollo-11-broll.mp4\">Apollo 11 b-roll</a>"
            "</body></html>"
        )
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
            (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (site + "/", make_response(site + "/", home, "text/html")),
        ])
        payload = self._run("Apollo 11", web)
        by_url = {c["url"]: c for c in payload["candidates"]}
        dragonfly = by_url[site + "/media/dragonfly.mp4"]
        self.assertTrue(dragonfly["official"])
        self.assertFalse(dragonfly["auto_download"])
        self.assertEqual(dragonfly["role"], "lead")
        self.assertIn("relevance", dragonfly["auto_download_reason"])
        self.assertIn(dragonfly["url"], payload["leads"])
        self.assertNotIn(dragonfly["url"], [item["url"] for item in payload["download_candidates"]])
        broll = by_url[site + "/media/apollo-11-broll.mp4"]
        self.assertTrue(broll["auto_download"])
        self.assertEqual(broll["role"], "download_candidate")

    def test_extlinks_fallback_blocks_noise_and_requires_clear_entity_link(self):
        blocked_cases = [
            ("Kerch", ["https://megalodon.jp/2022-1217-0000-00/example"] * 12),
            ("France", ["https://www.nih.gov/", "https://pubmed.ncbi.nlm.nih.gov/", "https://www.nlm.nih.gov/"] * 4),
            ("generic b-roll", ["https://www.niehs.nih.gov/a", "https://www.niehs.nih.gov/b"] * 4),
            ("humanoid robots", ["https://www.media.mit.edu/a", "https://www.media.mit.edu/b"] * 4),
            ("Generic Topic", [f"https://randomblog.example/item-{i}" for i in range(8)]),
        ]
        for subject, links in blocked_cases:
            with self.subTest(subject=subject):
                self.assertEqual(research._candidate_domains_from_extlinks(links, subject), [])
        by_domain = research._candidate_domains_from_extlinks(
            ["https://www.dunemovie.net/about", "https://www.dunemovie.net/press"], "Dune"
        )
        self.assertEqual(by_domain[0]["domain"], "dunemovie.net")
        by_path = research._candidate_domains_from_extlinks(
            ["https://www.nasa.gov/mission_pages/apollo/a", "https://www.nasa.gov/mission_pages/apollo/b"], "Apollo 11"
        )
        self.assertEqual(by_path[0]["domain"], "nasa.gov")

    def test_blocklisted_extlinks_do_not_produce_probable_official_site(self):
        wiki = wiki_page_payload(
            "Kerch", "Q159", "City in Crimea", "Kerch is a city.",
            extlinks=["https://megalodon.jp/2022-1217-0000-00/example"] * 6,
        )
        wd = wikidata_payload("Q159", "Kerch", "city in Crimea", websites=[])
        web = FakeWeb([(is_wiki_page, make_response("", wiki)), (is_wikidata, make_response("", wd))])
        entity, sources, sites = research.resolve_entity("Kerch", research.Fetcher(transport=web), errors=[])
        self.assertTrue(entity["resolved"])
        self.assertEqual(entity["candidate_domains"], [])
        self.assertEqual(sites, [])
        self.assertFalse(any(source["type"] == "probable_official_website" for source in sources))

    def test_robots_403_short_circuits_site_with_single_error(self):
        web = FakeWeb(demo_site_routes(**{SITE + "/robots.txt": http_error(403)}) + demo_api_routes())
        payload = self._run("Demo Person", web)
        self.assertEqual(payload["candidates"], [])
        site = payload["sites"][0]
        self.assertIn("403", site["error"])
        self.assertIn("not bypassed", site["error"])
        self.assertNotIn(SITE + "/", web.urls())
        self.assertNotIn(SITE, web.urls())
        robot_errors = [e for e in payload["errors"] if e["source"].startswith("research:robots")]
        self.assertEqual(len(robot_errors), 1)
        self.assertEqual([e for e in payload["errors"] if e["source"].startswith("research:site")], [])

    def test_expired_tls_certificate_is_reported_cleanly_without_bypass(self):
        tls = research.FetchError(
            "network error (https://official.demo.example/robots.txt): "
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired (_ssl.c:1000)"
        )
        web = FakeWeb(demo_site_routes(**{SITE + "/robots.txt": tls}) + demo_api_routes())
        payload = self._run("Demo Person", web)
        site = payload["sites"][0]
        self.assertIn("TLS certificate", site["error"])
        self.assertIn("not bypassed", site["error"])
        errors = [e for e in payload["errors"] if e["source"].startswith("research:robots")]
        self.assertEqual(len(errors), 1)
        self.assertIn("TLS certificate", errors[0]["message"])
        self.assertNotIn(SITE + "/", web.urls())
        self.assertEqual(payload["candidates"], [])

    def test_oversized_sitemap_is_capped_and_stops_probe_work(self):
        home = "<html><head><title>Demo Official Site</title></head><body></body></html>"
        oversized = research.FetchError(
            "response is larger than 1000000 bytes (https://official.demo.example/sitemap.xml)"
        )
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", oversized),
        ]
        web = FakeWeb(routes)
        payload = self._run("Demo Person", web, inspect_pages=0)
        sitemap_errors = [e for e in payload["errors"] if e["source"].startswith("research:sitemap")]
        self.assertEqual(len(sitemap_errors), 1)
        self.assertIn("larger than", sitemap_errors[0]["message"])
        self.assertIn("error", payload["sites"][0]["sitemaps"][0])
        self.assertIn(SITE + "/sitemap.xml", web.urls())
        self.assertNotIn(SITE + "/sitemap_index.xml", web.urls())
        self.assertNotIn(SITE + "/wp-sitemap.xml", web.urls())

    def test_oversized_sitemap_body_is_capped_even_if_transport_does_not_raise(self):
        home = "<html><head><title>Demo Official Site</title></head><body></body></html>"
        robots = "User-agent: *\nAllow: /\nSitemap: https://official.demo.example/sitemap.xml\n"
        huge = "<urlset>" + ("<url><loc>https://official.demo.example/news/x</loc></url>" * 20) + "</urlset>"
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", robots, "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", make_response(SITE + "/sitemap.xml", huge, "application/xml")),
        ]
        web = FakeWeb(routes)
        with mock.patch.object(research, "SITEMAP_MAX_BYTES", 100):
            payload = self._run("Demo Person", web, inspect_pages=0)
        sitemap_errors = [e for e in payload["errors"] if e["source"].startswith("research:sitemap")]
        self.assertEqual(len(sitemap_errors), 1)
        self.assertIn("larger than 100 bytes", sitemap_errors[0]["message"])
        self.assertNotIn(SITE + "/sitemap_index.xml", web.urls())

    def test_empty_sitemap_document_is_not_noise(self):
        home = "<html><head><title>Demo Official Site</title></head><body></body></html>"
        robots = "User-agent: *\nAllow: /\nSitemap: https://official.demo.example/sitemap.xml\n"
        routes = demo_api_routes() + [
            (SITE + "/robots.txt", make_response(SITE + "/robots.txt", robots, "text/plain")),
            (SITE + "/", make_response(SITE + "/", home, "text/html")),
            (SITE + "/sitemap.xml", make_response(SITE + "/sitemap.xml", "", "application/xml")),
            (SITE + "/feed", make_response(SITE + "/feed", "", "application/rss+xml")),
        ]
        web = FakeWeb(routes)
        payload = self._run("Demo Person", web, inspect_pages=0)
        self.assertEqual([e for e in payload["errors"] if e["source"].startswith("research:sitemap")], [])
        sm = payload["sites"][0]["sitemaps"][0]
        self.assertEqual(sm["type"], "urlset")
        self.assertEqual(sm["urls"], 0)
        self.assertIsNone(sm["error"])

    def test_repeated_probe_errors_are_grouped(self):
        web = FakeWeb(
            demo_site_routes(**{
                SITE + "/press-kit": http_error(403),
                SITE + "/media/photos": http_error(403),
            }) + demo_api_routes()
        )
        payload = self._run("Demo Person", web, inspect_pages=3)
        inspect_errors = [e for e in payload["errors"] if e["source"] == "research:inspect:demo.example"]
        self.assertEqual(len(inspect_errors), 1)
        self.assertIn("403", inspect_errors[0]["message"])
        self.assertIn("+1 more similar probe error", inspect_errors[0]["message"])
        self.assertEqual(inspect_errors[0]["count"], 2)
        self.assertIn(SITE + "/news/", [page["url"] for page in payload["sites"][0]["pages_inspected"]])

    def test_youtube_profile_from_site_populates_entity_youtube(self):
        wd = wikidata_payload(
            "Q1", "Demo Person", "Fictional demo entity", websites=[SITE + "/"],
            youtube=[], x=None, instagram=None, facebook=None, tiktok=None,
        )
        home = DEMO_HOME_HTML.replace(
            "</main>",
            '<a href="https://www.linkedin.com/company/democo">LinkedIn</a></main>',
        )
        web = FakeWeb(demo_site_routes(**{SITE + "/": make_response(SITE + "/", home, "text/html")}) + demo_api_routes(wikidata=wd))
        payload = self._run("Demo Person", web)
        youtube = payload["entity"]["youtube"]
        self.assertEqual(youtube["url"], "https://www.youtube.com/@demoofficial")
        self.assertEqual(youtube["handle"], "@demoofficial")
        self.assertIn("youtube", [source["type"] for source in payload["sources"]])
        self.assertTrue(any(
            source["type"] == "youtube" and source["url"] == "https://www.youtube.com/@demoofficial"
            for source in payload["sources"]
        ))
        social = {(item["platform"], item["handle"]) for item in payload["entity"]["social"]}
        self.assertIn(("linkedin", "company/democo"), social)

    def test_historical_event_queries_resolve_exact_and_near_exact_titles(self):
        apollo_page = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing",
            "Apollo 11 was the American spaceflight that first landed humans on the Moon in 1969.",
        )
        apollo_search = wiki_search_payload(["Apollo 11"])
        apollo_wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])

        def apollo_page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == "Apollo 11 Moon landing 1969":
                return make_response(url, wiki_page_payload(title, missing=True))
            if title == "Apollo 11":
                return make_response(url, apollo_page)
            return make_response(url, wiki_page_payload(title or "Apollo 11", missing=True))

        apollo_web = FakeWeb([
            (is_wiki_page, apollo_page_handler),
            (is_wiki_search, make_response("", apollo_search)),
            (is_wikidata, make_response("", apollo_wd)),
        ])
        apollo = self._run("Apollo 11 Moon landing 1969", apollo_web)
        self.assertTrue(apollo["entity"]["resolved"])
        self.assertEqual(apollo["entity"]["name"], "Apollo 11")
        self.assertEqual(apollo["entity"]["query_type"], "event")
        self.assertEqual(apollo["entity"]["event_class"], "historical_named")
        self.assertEqual(apollo["entity"]["resolution"]["status"], "resolved")
        self.assertEqual(apollo["entity"]["resolution"]["method"], "search")
        self.assertGreaterEqual(apollo["entity"]["resolution"]["checks"]["entity_coverage"], 0.75)
        self.assertEqual(apollo["entity"]["wikipedia"]["title"], "Apollo 11")
        self.assertTrue(any(is_wiki_search(call["url"]) for call in apollo_web.calls))

        quake = wiki_page_payload(
            "1906 San Francisco earthquake", "Q211750", "Earthquake and fire in San Francisco, California",
            "The 1906 San Francisco earthquake struck the coast of Northern California on April 18, 1906.",
            extlinks=["https://www.youtube.com/@USGS"],
        )
        quake_wd = wikidata_payload("Q211750", "1906 San Francisco earthquake", "1906 earthquake and fire", websites=[])
        quake_web = FakeWeb([
            (is_wiki_page, make_response("", quake)),
            (is_wikidata, make_response("", quake_wd)),
        ])
        quake_payload = self._run("1906 San Francisco earthquake", quake_web)
        self.assertTrue(quake_payload["entity"]["resolved"])
        self.assertEqual(quake_payload["entity"]["name"], "1906 San Francisco earthquake")
        self.assertEqual(quake_payload["entity"]["query_type"], "event")
        self.assertEqual(quake_payload["entity"]["event_class"], "historical_named")
        self.assertEqual(quake_payload["entity"]["resolution"]["method"], "exact_title")
        self.assertEqual(quake_payload["entity"]["resolution"]["confidence"], 0.95)
        # Wikipedia external-link YouTube fallback is populated for resolved historical events too.
        self.assertEqual(quake_payload["entity"]["youtube"]["url"], "https://www.youtube.com/@USGS")
        self.assertFalse(any("youtube.com" in call["url"] for call in quake_web.calls))

    def test_vague_news_events_stay_skipped_and_wrong_event_entities_rejected(self):
        hapoel = wiki_page_payload(
            "Hapoel Tel Aviv F.C.", "Q206585", "Association football club in Israel",
            "Hapoel Tel Aviv F.C. is an Israeli football club.",
        )
        hapoel_wd = wikidata_payload("Q206585", "Hapoel Tel Aviv F.C.", websites=["https://www.htafc.co.il/"])
        hapoel_search = wiki_search_payload(["Hapoel Tel Aviv F.C."])
        for subject in (
            "Tel Aviv protests December 2026",
            "France cost-of-living protests December 2026",
            "Kerch Bridge strike December 2026",
            "Kerch strike news",
            "Tel Aviv protests",
        ):
            with self.subTest(subject=subject):
                web = FakeWeb([
                    (is_wiki_page, make_response("", hapoel)),
                    (is_wiki_search, make_response("", hapoel_search)),
                    (is_wikidata, make_response("", hapoel_wd)),
                ])
                payload = self._run(subject, web)
                self.assertEqual(payload["entity"]["query_type"], "event")
                self.assertEqual(payload["entity"]["event_class"], "vague_news")
                self.assertFalse(payload["entity"]["resolved"])
                self.assertEqual(payload["entity"]["resolution"]["status"], "skipped")
                self.assertIsNone(payload["entity"]["wikipedia"])
                self.assertEqual(payload["entity"]["alternatives"], [])
                self.assertEqual(payload["sites"], [])
                self.assertEqual(payload["candidates"], [])
                self.assertEqual(web.calls, [])
                self.assertTrue(any(err["source"] == "entity" for err in payload["errors"]))

        # A historical event query still rejects a wrong-type entity (city page).
        city = wiki_page_payload("San Francisco", "Q62", "City in California", "San Francisco is a city in California.")
        city_search = wiki_search_payload(["San Francisco"])
        city_wd = wikidata_payload("Q62", "San Francisco", "city in California", websites=[])

        def city_page_handler(url, method="GET", data=None, headers=None):
            title = research.urllib.parse.parse_qs(research.urllib.parse.urlsplit(url).query).get("titles", [""])[0]
            if title == "San Francisco":
                return make_response(url, city)
            return make_response(url, wiki_page_payload(title or "1906 San Francisco earthquake", missing=True))

        city_web = FakeWeb([
            (is_wiki_page, city_page_handler),
            (is_wiki_search, make_response("", city_search)),
            (is_wikidata, make_response("", city_wd)),
        ])
        city_payload = self._run("1906 San Francisco earthquake", city_web)
        self.assertFalse(city_payload["entity"]["resolved"])
        self.assertEqual(city_payload["entity"]["query_type"], "event")
        self.assertEqual(city_payload["entity"]["event_class"], "historical_named")
        self.assertEqual(city_payload["sites"], [])
        self.assertEqual(city_payload["entity"]["name"], "1906 San Francisco earthquake")
        self.assertIsNone(city_payload["entity"]["wikipedia"])
        self.assertTrue(any("not a historical event" in err["message"] for err in city_payload["errors"]))

        # Sports clubs, organisations and people are rejected for historical event queries.
        for label, desc, reason_hint in (
            ("Apollo 11 Football Club", "Association football club in Israel", "sports club"),
            ("Apollo 11 Industries", "American aerospace company", "organisation"),
            ("Apollo 11 Astronaut", "American astronaut", "person"),
        ):
            with self.subTest(rejected=label):
                bad_page = wiki_page_payload(
                    label, "Q999", desc, f"{label} is described as {desc}.",
                )["query"]["pages"][0]
                ok, why, _ = research._assess_event_page("Apollo 11 Moon landing 1969", bad_page)
                self.assertFalse(ok)
                self.assertIn(reason_hint, why)

    def test_entity_override_forces_resolution_and_marks_checks(self):
        tel_aviv = wiki_page_payload(
            "Tel Aviv", "Q33935", "City in Israel", "Tel Aviv is a city on the Israeli Mediterranean coastline.",
        )
        wd = wikidata_payload("Q33935", "Tel Aviv", "city in Israel", websites=[])
        web = FakeWeb([
            (is_wiki_page, make_response("", tel_aviv)),
            (is_wikidata, make_response("", wd)),
        ])
        with mock.patch.object(research, "_http_request", web):
            payload = research.research(
                "Tel Aviv protests December 2026", entity_override="Tel Aviv",
                env={"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"},
            )
        self.assertTrue(payload["entity"]["resolved"])
        self.assertEqual(payload["entity"]["name"], "Tel Aviv")
        self.assertEqual(payload["entity"]["query_type"], "entity")
        self.assertEqual(payload["entity"]["original_query_type"], "event")
        checks = payload["entity"]["resolution"]["checks"]
        self.assertEqual(checks["entity_override"], "Tel Aviv")
        self.assertEqual(checks["original_query_type"], "event")
        self.assertTrue(any(is_wiki_page(call["url"]) for call in web.calls))
        self.assertEqual(payload["options"]["entity_override"], "Tel Aviv")

    def test_probable_official_sites_are_reported_and_strictly_probed_only_when_requested(self):
        site = "https://www.nasa.gov"
        apollo = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.",
            extlinks=[site + "/mission_pages/apollo/1", site + "/mission_pages/apollo/2"],
        )
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])
        home = (
            "<html><head><title>NASA</title>"
            "<meta property=\"og:video\" content=\"https://cdn.nasa.gov/dragonfly.mp4\">"
            "</head><body><a href=\"/news/\">News</a></body></html>"
        )
        seed = (
            "<html><head><title>Apollo 11 Mission Overview</title></head><body>"
            "<video controls><source src=\"/media/apollo-11.mp4\" type=\"video/mp4\"></video>"
            "<a href=\"/apollo-11/updates\">Mission updates</a></body></html>"
        )

        def routes():
            return [
                (is_wiki_page, make_response("", apollo)),
                (is_wikidata, make_response("", wd)),
                (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
                (site + "/", make_response(site + "/", home, "text/html")),
                (site + "/mission_pages/apollo/1", make_response(site + "/mission_pages/apollo/1", seed, "text/html")),
            ]

        web = FakeWeb(routes())
        payload = self._run("Apollo 11", web, inspect_pages=2)
        self.assertTrue(payload["entity"]["resolved"])
        self.assertEqual(payload["entity"]["candidate_domains"], ["nasa.gov"])
        self.assertEqual(len(payload["sites"]), 1)
        site_record = payload["sites"][0]
        self.assertEqual(site_record["source"], "wikipedia_external_links")
        self.assertEqual(site_record["status"], "skipped")
        self.assertIn("not subject-relevant", site_record["short_circuit"])
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["download_candidates"], [])
        skipped = payload["skipped_sites"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["url"], site + "/")
        self.assertEqual(skipped[0]["source"], "wikipedia_external_links")
        self.assertEqual(skipped[0]["count"], 1)
        self.assertIn("not subject-relevant", skipped[0]["reason"])
        self.assertIn("--probe-probable-official", skipped[0]["reason"])
        self.assertEqual(payload["stats"]["sites_skipped"], 1)
        self.assertEqual(payload["stats"]["probable_official_skipped"], 1)
        self.assertEqual(payload["stats"]["probable_official_probed"], 0)
        self.assertFalse(any("/mission_pages/" in url for url in web.urls()))
        self.assertNotIn("dragonfly", json.dumps(payload))
        markdown = research.render_markdown(payload)
        self.assertIn("Sites skipped (1)", markdown)
        self.assertIn("--probe-probable-official", markdown)

        web2 = FakeWeb(routes())
        payload2 = self._run("Apollo 11", web2, inspect_pages=2, probe_probable_official=True)
        self.assertEqual(payload2["skipped_sites"], [])
        self.assertEqual(payload2["stats"]["probable_official_probed"], 1)
        self.assertEqual(payload2["stats"]["probable_official_skipped"], 0)
        site_record2 = payload2["sites"][0]
        self.assertEqual(site_record2["status"], "probed")
        self.assertTrue(site_record2["pages_inspected"])
        inspected_urls = [page["url"] for page in site_record2["pages_inspected"]]
        self.assertIn(site + "/mission_pages/apollo/1", inspected_urls)
        self.assertTrue(site_record2["pages_inspected"][0].get("seed"))
        self.assertNotIn(site + "/sitemap.xml", web2.urls())
        self.assertNotIn(site + "/news/", web2.urls())
        self.assertFalse(any("dragonfly" in url for url in web2.urls()))
        self.assertNotIn("dragonfly", json.dumps(payload2))
        by_url = {item["url"]: item for item in payload2["candidates"]}
        clip = by_url[site + "/media/apollo-11.mp4"]
        self.assertFalse(clip["official"])
        self.assertFalse(clip["auto_download"])
        self.assertEqual(clip["role"], "lead")
        self.assertIn(site + "/apollo-11/updates", by_url)
        self.assertEqual(payload2["download_candidates"], [])

        # Explicit opt-in allows subject-relevant media on probed probable-official
        # institutional hosts, keeping official=false and clear provenance.
        web3 = FakeWeb(routes())
        payload3 = self._run(
            "Apollo 11", web3, inspect_pages=2, probe_probable_official=True,
            allow_probable_official_downloads=True,
        )
        self.assertTrue(payload3["options"]["allow_probable_official_downloads"])
        download_urls = {item["url"] for item in payload3["download_candidates"]}
        self.assertIn(site + "/media/apollo-11.mp4", download_urls)
        media_candidate = next(item for item in payload3["download_candidates"] if item["url"] == site + "/media/apollo-11.mp4")
        self.assertFalse(media_candidate["official"])
        self.assertTrue(media_candidate["auto_download"])
        self.assertEqual(media_candidate["role"], "download_candidate")
        self.assertEqual(media_candidate["site_source"], "wikipedia_external_links")
        self.assertTrue(media_candidate["probable_official_download_opt_in"])
        provenance = media_candidate["download_provenance"]
        self.assertFalse(provenance["official"])
        self.assertEqual(provenance["host"], "www.nasa.gov")
        self.assertEqual(provenance["opt_in"], "--allow-probable-official-downloads")
        self.assertIn("NOT confirmed", provenance["note"])
        # Non-institutional probable-official hosts stay blocked even with the opt-in.
        demo_candidate = {
            "downloadable": True, "kind": "media", "official": False,
            "site_source": "wikipedia_external_links",
            "url": "https://example.org/apollo-11.mp4", "title": "Apollo 11 footage",
        }
        resolved_entity = {"resolved": True, "query_type": "entity", "subject": "Apollo 11", "name": "Apollo 11"}
        blocked, reasons = research.assess_auto_download(
            demo_candidate, resolved_entity, "Apollo 11", allow_probable_official_downloads=True
        )
        self.assertFalse(blocked)
        self.assertTrue(any("confirmed official" in reason for reason in reasons))

        # Blocklisted extlinks remain blocked even with the flag enabled.
        blocked_wiki = wiki_page_payload(
            "Kerch", "Q159", "City in Crimea", "Kerch is a city.",
            extlinks=["https://megalodon.jp/2022-1217-0000-00/example"] * 4,
        )
        blocked_wd = wikidata_payload("Q159", "Kerch", "city in Crimea", websites=[])
        blocked_web = FakeWeb([
            (is_wiki_page, make_response("", blocked_wiki)),
            (is_wikidata, make_response("", blocked_wd)),
        ])
        with mock.patch.object(research, "_http_request", blocked_web):
            blocked = research.research(
                "Kerch", env={"SOURCE_ANYTHING_SEARCH_PROVIDER": "none"}, probe_probable_official=True,
            )
        self.assertEqual(blocked["sites"], [])
        self.assertEqual(blocked["skipped_sites"], [])

    def test_probable_official_filters_nav_links_removes_404_seed_and_prioritizes_entity_seed(self):
        site = "https://www.nasa.gov"
        bad_seed = site + "/audience/forstudents/5-8/features/F_Apollo_35th_Anniversary.html"
        good_seed = site + "/mission_pages/apollo/missions/apollo11.html"
        self.assertGreater(
            research._seed_url_priority(good_seed, "Apollo 11"),
            research._seed_url_priority(bad_seed, "Apollo 11"),
        )
        apollo = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.",
            extlinks=[bad_seed, good_seed],
        )
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])
        home = (
            '<html><head><title>NASA</title></head><body>'
            '<nav><a href="/media-resources/">Media Resources</a>'
            '<a href="/news/">News &amp; Events</a><a href="/images/">Images</a></nav>'
            '</body></html>'
        )
        seed = (
            '<html><head><title>Apollo 11 Mission Overview</title></head><body>'
            '<nav><a href="/media-resources/">Media Resources</a>'
            '<a href="/news/">News &amp; Events</a><a href="/images/">Images</a></nav>'
            '<video controls><source src="/media/apollo-11.mp4" type="video/mp4"></video>'
            '<a href="/apollo-11/updates">Mission updates</a>'
            '<a href="/mission-updates">Apollo 11 mission updates</a>'
            '<a href="/careers">Careers</a>'
            '</body></html>'
        )
        routes = [
            (is_wiki_page, make_response("", apollo)),
            (is_wikidata, make_response("", wd)),
            (site + "/robots.txt", make_response(site + "/robots.txt", "User-agent: *\nAllow: /\n", "text/plain")),
            (site + "/", make_response(site + "/", home, "text/html")),
            (good_seed, make_response(good_seed, seed, "text/html")),
        ]
        web = FakeWeb(routes)
        payload = self._run("Apollo 11", web, inspect_pages=2, probe_probable_official=True)
        self.assertEqual(payload["skipped_sites"], [])
        site_record = payload["sites"][0]
        self.assertTrue(site_record["probable_official_probe"])
        self.assertEqual(site_record["seed_urls"], [good_seed, bad_seed])
        inspected = site_record["pages_inspected"]
        self.assertEqual([page["url"] for page in inspected], [good_seed, bad_seed])
        self.assertIsNone(inspected[0]["error"])
        self.assertIn("404", inspected[1]["error"])
        urls = {item["url"] for item in payload["candidates"]}
        self.assertNotIn(bad_seed, urls)  # 404 seed candidate removed after failed inspection
        self.assertNotIn(site + "/media-resources/", urls)
        self.assertNotIn(site + "/news/", urls)
        self.assertNotIn(site + "/images/", urls)
        self.assertNotIn(site + "/careers/", urls)
        self.assertIn(site + "/media/apollo-11.mp4", urls)
        self.assertIn(site + "/apollo-11/updates", urls)  # subject in URL
        self.assertIn(site + "/mission-updates", urls)  # subject in link text
        self.assertTrue(any("404" in str(error.get("message")) for error in payload["errors"]))
        # The bad seed was not enqueued as a candidate before inspection.
        with mock.patch.object(research, "_http_request", FakeWeb(routes)):
            site_candidates = research.probe_site(
                site + "/", research.Fetcher(), inspect_quota=2, source="wikipedia_external_links",
                subject="Apollo 11", entity={"subject": "Apollo 11", "query_type": "event"},
                seed_urls=[good_seed, bad_seed], probe_probable_official=True,
            )
        seeded = [c for c in site_candidates["candidates"] if c.get("source_type") == "seed"]
        self.assertEqual([c["url"] for c in seeded], [good_seed])

    def test_youtube_fallback_from_wikipedia_external_links_when_p2397_missing(self):
        wiki = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.",
            extlinks=[
                "https://www.youtube.com/watch?v=video123",
                "https://www.youtube.com/@NASA",
                "https://www.instagram.com/nasa/",
            ],
        )
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[], youtube=[])
        web = FakeWeb([
            (is_wiki_page, make_response("", wiki)),
            (is_wikidata, make_response("", wd)),
        ])
        payload = self._run("Apollo 11", web, inspect_pages=0)
        self.assertEqual(
            payload["entity"]["youtube"],
            {"channel_id": None, "handle": "@NASA", "url": "https://www.youtube.com/@NASA"},
        )
        yt_sources = [source for source in payload["sources"] if source["type"] == "youtube"]
        self.assertEqual(len(yt_sources), 1)
        self.assertEqual(yt_sources[0]["url"], "https://www.youtube.com/@NASA")
        self.assertFalse(yt_sources[0]["official"])
        self.assertIn("Wikipedia external links", yt_sources[0]["reason"])
        self.assertEqual(yt_sources[0]["confidence"], 0.72)
        self.assertFalse(any("youtube.com" in call["url"] for call in web.calls))

        channel_wiki = wiki_page_payload(
            "Marvel Studios", "Q1", "American film studio", "Marvel Studios is a film studio.",
            extlinks=["https://www.youtube.com/channel/UCmarvel123"],
        )
        channel_wd = wikidata_payload("Q1", "Marvel Studios", "American film studio", websites=[])
        channel_web = FakeWeb([
            (is_wiki_page, make_response("", channel_wiki)),
            (is_wikidata, make_response("", channel_wd)),
        ])
        channel_payload = self._run("Marvel Studios", channel_web, inspect_pages=0)
        self.assertEqual(
            channel_payload["entity"]["youtube"],
            {
                "channel_id": "UCmarvel123",
                "handle": None,
                "url": "https://www.youtube.com/channel/UCmarvel123",
            },
        )

        # Wikidata P2397 wins over Wikipedia external-link fallback.
        wiki2 = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing", "Apollo 11 was a spaceflight.",
            extlinks=["https://www.youtube.com/@OtherChannel"],
        )
        wd2 = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[], youtube=["UCwikidata"])
        web2 = FakeWeb([
            (is_wiki_page, make_response("", wiki2)),
            (is_wikidata, make_response("", wd2)),
        ])
        payload2 = self._run("Apollo 11", web2, inspect_pages=0)
        self.assertEqual(payload2["entity"]["youtube"]["channel_id"], "UCwikidata")
        self.assertEqual(payload2["entity"]["youtube"]["url"], "https://www.youtube.com/channel/UCwikidata")
        self.assertEqual(
            [source for source in payload2["sources"] if source["type"] == "youtube"][0]["reason"],
            "Wikidata P2397 (YouTube channel ID)",
        )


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

    def test_detect_extended_provider_configuration(self):
        self.assertEqual(
            research.detect_provider({
                "SOURCE_ANYTHING_GOOGLE_CSE_KEY": "gk", "SOURCE_ANYTHING_GOOGLE_CSE_CX": "cx",
            }),
            {"name": "google_cse", "api_key": "gk", "cx": "cx"},
        )
        partial = research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "google_cse", "GOOGLE_CSE_KEY": "gk"})
        self.assertEqual(partial["name"], "google_cse")
        self.assertIn("CX", partial["error"])
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_BING_API_KEY": "bk"})["name"], "bing"
        )
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_MOJEEK_API_KEY": "mk"})["name"], "mojeek"
        )
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_MARGINALIA_API_KEY": "mk"})["name"], "marginalia"
        )
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_COMMONCRAWL_INDEX": "CC-MAIN-TEST"})["name"], "commoncrawl"
        )
        self.assertEqual(research.detect_provider({"SOURCE_ANYTHING_GDELT": "1"})["name"], "gdelt")
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "gdelt"})["name"], "gdelt"
        )
        self.assertEqual(
            research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "aggressive"})["name"], "aggressive_html"
        )
        self.assertEqual(
            research.detect_provider({
                "SOURCE_ANYTHING_SEARXNG_URL": "https://s.example",
                "SOURCE_ANYTHING_BING_API_KEY": "bk",
            })["name"],
            "searxng",
        )
        missing = research.detect_provider({"SOURCE_ANYTHING_SEARCH_PROVIDER": "bing"})
        self.assertIn("SOURCE_ANYTHING_BING_API_KEY", missing["error"])

    def test_extended_provider_request_shapes_and_parsing(self):
        cases = [
            (
                {"name": "google_cse", "api_key": "secret-gk", "cx": "cx123"},
                "https://www.googleapis.com/customsearch/v1*",
                {"items": [{"title": "Google hit", "link": "https://example.org/g", "snippet": "Google snippet"}]},
                "https://www.googleapis.com/customsearch/v1",
                "google_cse",
            ),
            (
                {"name": "bing", "api_key": "secret-bk"},
                "https://api.bing.microsoft.com/v7.0/search*",
                {"webPages": {"value": [{"name": "Bing hit", "url": "https://example.org/b", "snippet": "Bing snippet"}]}},
                "https://api.bing.microsoft.com/v7.0/search",
                "bing",
            ),
            (
                {"name": "mojeek", "api_key": "secret-mk", "base_url": "https://www.mojeek.com/search"},
                "https://www.mojeek.com/search*",
                {"results": [{"title": "Mojeek hit", "url": "https://example.org/m", "desc": "Mojeek snippet"}]},
                "https://www.mojeek.com/search",
                "mojeek",
            ),
            (
                {"name": "marginalia", "api_key": "secret-mg", "base_url": "https://api.marginalia.nu/public/search"},
                "https://api.marginalia.nu/public/search*",
                {"results": [{"title": "Marginalia hit", "url": "https://example.org/mg", "description": "Marginalia snippet"}]},
                "https://api.marginalia.nu/public/search",
                "marginalia",
            ),
        ]
        for config, route, payload, expected_url_prefix, engine in cases:
            with self.subTest(engine=engine):
                web = FakeWeb([(route, make_response(route.rstrip("*"), payload, "application/json"))])
                with mock.patch.object(research, "_http_request", web):
                    result = research.run_search_provider(config, "demo query", 5, 5)
                self.assertIsNone(result["error"], result)
                self.assertEqual(len(result["results"]), 1)
                self.assertEqual(result["results"][0]["engine"], engine)
                self.assertEqual(result["results"][0]["url"], f"https://example.org/{dict(google_cse='g', bing='b', mojeek='m', marginalia='mg')[engine]}")
                self.assertIn("demo", web.calls[0]["url"])
                if engine == "bing":
                    self.assertEqual(web.calls[0]["headers"]["Ocp-Apim-Subscription-Key"], "secret-bk")
                self.assertNotIn("secret-", json.dumps(result))

        cc_lines = "\n".join(json.dumps(row) for row in [
            {"url": "https://example.org/files/rare-train-footage.mp4", "status": "200", "timestamp": "20250101000000", "mime": "video/mp4"},
            {"url": "https://example.org/files/missing.mp4", "status": "404", "timestamp": "20250101000000", "mime": "text/html"},
        ])
        web = FakeWeb([("https://index.commoncrawl.org/CC-MAIN-TEST-index*", make_response("https://index.commoncrawl.org/CC-MAIN-TEST-index", cc_lines, "application/json"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider({"name": "commoncrawl", "index": "CC-MAIN-TEST"}, "rare train", 5, 5)
        self.assertIsNone(result["error"], result)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["url"], "https://example.org/files/rare-train-footage.mp4")
        self.assertEqual(result["results"][0]["engine"], "commoncrawl")
        self.assertIn("status%3A200", web.calls[0]["url"])

        gdelt = {"articles": [{"title": "GDELT hit", "url": "https://example.org/news", "seendate": "20261221T100000Z", "domain": "example.org", "language": "English", "sourcecountry": "United States"}]}
        web = FakeWeb([("https://api.gdeltproject.org/api/v2/doc/doc*", make_response("https://api.gdeltproject.org/api/v2/doc/doc", gdelt, "application/json"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider({"name": "gdelt"}, "rare train", 5, 5)
        self.assertIsNone(result["error"], result)
        self.assertEqual(result["results"][0]["engine"], "gdelt")
        self.assertIn("example.org", result["results"][0]["snippet"])
        self.assertIn("query=rare+train", web.calls[0]["url"])

    def test_aggressive_html_search_parses_redirect_links_and_reports_errors(self):
        html_body = """<html><body>
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Frare-film">Rare film result</a>
        <a class="result__a" href="https://example.org/second">Second result</a>
        <a href="/settings">Internal</a>
        </body></html>"""
        web = FakeWeb([("https://search.example.test/html*", make_response("https://search.example.test/html", html_body, "text/html"))])
        with mock.patch.object(research, "_http_request", web):
            result = research.run_search_provider(
                {"name": "aggressive_html", "base_url": "https://search.example.test/html"}, "rare film", 5, 5
            )
        self.assertIsNone(result["error"], result)
        self.assertEqual([row["url"] for row in result["results"]], ["https://example.org/rare-film", "https://example.org/second"])
        self.assertEqual(result["results"][0]["title"], "Rare film result")
        self.assertTrue(all(row["engine"] == "aggressive_html" for row in result["results"]))
        anti_bot = make_response(
            "https://search.example.test/html", "<html><body>Anomaly detected</body></html>", "text/html", status=202,
        )
        web2 = FakeWeb([("https://search.example.test/html*", anti_bot)])
        with mock.patch.object(research, "_http_request", web2):
            blocked = research.run_search_provider(
                {"name": "aggressive_html", "base_url": "https://search.example.test/html"}, "rare film", 5, 5
            )
        self.assertEqual(blocked["results"], [])
        self.assertIn("anti-bot", blocked["error"])
        self.assertIn("not bypassed", blocked["error"])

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
        self.assertIsNone(defaults.entity_override)
        self.assertFalse(defaults.probe_probable_official)
        entity_args = parser.parse_args(["research", "Tel Aviv protests December 2026", "--entity", "Tel Aviv"])
        self.assertEqual(entity_args.entity_override, "Tel Aviv")
        self.assertEqual(entity_args.entity, "Tel Aviv")
        alias_args = parser.parse_args(["research", "Tel Aviv protests December 2026", "--as-entity", "Apollo 11"])
        self.assertEqual(alias_args.entity_override, "Apollo 11")
        self.assertEqual(alias_args.entity, "Apollo 11")
        probe_args = parser.parse_args(["research", "Apollo 11", "--probe-probable-official"])
        self.assertTrue(probe_args.probe_probable_official)
        find_args = parser.parse_args(["find", "Apollo 11", "--research", "--entity", "Apollo 11", "--probe-probable-official"])
        self.assertEqual(find_args.entity_override, "Apollo 11")
        self.assertTrue(find_args.probe_probable_official)
        find_alias = parser.parse_args(["find", "Apollo 11", "--research", "--as-entity", "Apollo 11"])
        self.assertEqual(find_alias.entity_override, "Apollo 11")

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
        # download_candidates is a list of candidate dicts (same schema as candidates),
        # not a list of bare URL strings.
        self.assertTrue(payload["download_candidates"])
        auto_urls = {cand["url"] for cand in payload["candidates"] if cand.get("auto_download")}
        for item in payload["download_candidates"]:
            self.assertIsInstance(item, dict)
            for key in ("url", "title", "confidence", "kind"):
                self.assertIn(key, item)
            self.assertIn(item["url"], auto_urls)
            self.assertTrue(item["auto_download"])
        self.assertEqual({item["url"] for item in payload["download_candidates"]}, auto_urls)
        self.assertEqual(err, "")

    def test_research_cli_entity_override_and_as_entity_alias_resolve_skipped_event(self):
        apollo = wiki_page_payload(
            "Apollo 11", "Q43653", "First crewed Moon landing",
            "Apollo 11 was the American spaceflight that landed humans on the Moon in 1969.",
        )
        wd = wikidata_payload("Q43653", "Apollo 11", "first Moon landing", websites=[])
        for flag in ("--entity", "--as-entity"):
            with self.subTest(flag=flag):
                web = FakeWeb([
                    (is_wiki_page, make_response("", apollo)),
                    (is_wikidata, make_response("", wd)),
                ])
                code, out, err = self._run_cli(
                    ["research", "Tel Aviv protests December 2026", flag, "Apollo 11", "--json"], web
                )
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                self.assertTrue(payload["entity"]["resolved"])
                self.assertEqual(payload["entity"]["name"], "Apollo 11")
                self.assertEqual(payload["entity"]["query_type"], "entity")
                self.assertEqual(payload["options"]["entity_override"], "Apollo 11")
                self.assertTrue(any(is_wiki_page(call["url"]) for call in web.calls))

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
        self.assertEqual(len(payload["research"]["candidates"]), 6)
        self.assertIn({"source": "research:wikidata", "message": "lookup timed out"}, payload["errors"])
        # Existing search results are still present and unchanged.
        self.assertEqual(payload["open"]["results"][0]["title"], "Apollo 11 launch.jpg")
        self.assertEqual(payload["angles"], [{"name": "general", "query": "Apollo 11", "candidates": []}])
        self.assertNotIn("out_dir", payload)

        markdown = sa.render_find_markdown(payload)
        self.assertIn("**6** research candidates", markdown)
        self.assertIn("### Research — Apollo 11", markdown)
        self.assertIn("#### Official sources (2)", markdown)
        self.assertIn("#### Page & media candidates (6)", markdown)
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

        def fake_resolve(candidate):
            url = candidate["url"]
            if url.endswith("/press-kit"):
                resolved = dict(candidate)
                resolved.update({
                    "url": "https://official.demo.example/media/press-kit-reel.mp4",
                    "kind": "media", "media_kind": "video", "download_mode": "auto",
                    "resolved_from_page": url, "extension": ".mp4",
                    "reason": "homepage link: matched press kit; resolved embedded media from page " + url,
                })
                return {"resolved": resolved, "reason": None}
            if url.endswith("/broken"):
                resolved = dict(candidate)
                resolved.update({
                    "url": "https://official.demo.example/media/broken-reel.mp4",
                    "kind": "media", "media_kind": "video", "download_mode": "auto",
                    "resolved_from_page": url, "extension": ".mp4",
                })
                return {"resolved": resolved, "reason": None}
            return {"resolved": None, "reason": "not a page fixture"}

        def fake_download_any(url, out_dir, **kwargs):
            calls.append({"url": url, "out_dir": str(out_dir), "kwargs": kwargs})
            if url.endswith("/broken-reel.mp4"):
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
                    "method": "direct" if kwargs.get("embedded") is False else "embedded-direct",
                    "downloaded_at": "2026-12-21T00:00:00Z",
                    "bytes": 100,
                },
                "path": str(Path(out_dir) / name),
            }]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "footage" / "apollo-11"
            with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
                sa.research, "research", return_value=fake
            ), mock.patch.object(sa, "download_any", side_effect=fake_download_any), mock.patch.object(
                sa, "_resolve_research_page_candidate", side_effect=fake_resolve
            ), mock.patch.object(
                sa, "_probe_remote_size", return_value={"bytes": 100, "source": "HTTP Content-Length header"}
            ):
                payload = sa.run_find(
                    "Apollo 11", sources=["wikimedia"], allow_install=False,
                    research_enabled=True, download_research_n=3, out_dir=str(out_dir),
                )
            # Priority order: direct media b-roll first, then page press-kit (resolved
            # to embedded media), then broken page (resolved, fails) -> 2 successes.
            self.assertEqual([call["url"] for call in calls], [
                "https://official.demo.example/media/b-roll.mp4",
                "https://official.demo.example/media/press-kit-reel.mp4",
                "https://official.demo.example/media/broken-reel.mp4",
            ])
            self.assertTrue(all(call["kwargs"]["embedded"] is False for call in calls))
            self.assertEqual(calls[0]["kwargs"]["limit"], 1)
            self.assertEqual(calls[0]["kwargs"]["allow_install"], False)
            self.assertEqual(len(payload["downloads"]), 2)
            self.assertEqual([d["angle"] for d in payload["downloads"]], ["research", "research"])
            self.assertEqual(
                payload["download_summary"],
                {
                    "youtube": 0, "open": 0, "research": 2, "total": 2,
                    "requested": {"youtube_per_angle": 0, "open": 0, "research": 3},
                },
            )
            research_errors = [item for item in payload["download_errors"] if item["source"] == "research"]
            self.assertEqual(len(research_errors), 1)
            err = research_errors[0]
            self.assertEqual(err["url"], "https://official.demo.example/media/broken-reel.mp4")
            self.assertIn("403", err["message"])
            manifest_path = Path(payload["manifest"])
            self.assertTrue(manifest_path.exists())
            self.assertTrue(Path(payload["credits"]).exists())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 2)
            first, second = manifest["assets"]
            self.assertEqual(first["angle"], "research")
            self.assertEqual(first["file"], "b-roll.mp4")
            self.assertEqual(first["research"]["subject"], "Apollo 11")
            self.assertEqual(first["research"]["entity"], "Apollo 11")
            self.assertEqual(first["research"]["kind"], "media")
            self.assertEqual(first["research"]["confidence"], 0.86)
            self.assertTrue(first["research"]["official"])
            self.assertEqual(second["file"], "press-kit-reel.mp4")
            self.assertEqual(second["research"]["kind"], "media")
            self.assertEqual(second["research"]["resolved_from_page"], "https://official.demo.example/press-kit")
            self.assertIn("resolved embedded media from page", second["research"]["reason"])
            self.assertIn("research", Path(payload["credits"]).read_text(encoding="utf-8"))
            self.assertEqual(payload["out_dir"], str(out_dir.resolve()))
            markdown = sa.render_find_markdown(payload)
            self.assertIn("### Downloaded (2)", markdown)
            self.assertIn("[research]", markdown)
            self.assertIn("research: embedded candidates failed: HTTP 403", markdown)

    def test_find_research_dry_run_resolves_pages_prioritizes_media_and_probes_sizes(self):
        def candidate(kind, media_kind, url, title, category="video", **extra):
            data = {
                "kind": kind, "category": category, "title": title, "url": url,
                "confidence": 0.80, "score": 4.0, "reason": "fixture",
                "found_on": "https://official.demo.example/", "source_type": "official_site",
                "official": True, "downloadable": True, "download_mode": "auto" if kind != "page" else "embedded",
                "media_kind": media_kind, "license_url": None, "note": None,
                "site_source": "wikidata_p856", "page_title": "Apollo 11 Official Site",
                "auto_download": True, "role": "download_candidate", "auto_download_reason": None,
                "relevance": {"relevant": True, "matched_tokens": ["apollo"], "basis": "fixture"},
            }
            data.update(extra)
            return data

        fake = fake_research_payload()
        main_url = "https://official.demo.example/media/main.mov"
        image_url = "https://official.demo.example/media/insignia.jpg"
        mission_url = "https://official.demo.example/mission"
        duplicate_url = "https://official.demo.example/hd-videos"
        gallery_url = "https://official.demo.example/gallery"
        resolved_url = "https://official.demo.example/media/resolved.mp4"
        fake["candidates"] = [
            candidate("page", None, gallery_url, "Apollo 11 gallery page", category="gallery"),
            candidate("page", None, duplicate_url, "Apollo 11 HD videos page", category="web"),
            candidate("media", "image", image_url, "Apollo 11 image", category="image"),
            candidate("page", None, mission_url, "Apollo 11 mission page", category="web"),
            candidate("media", "video", main_url, "Apollo 11 Main .mov", category="video"),
        ]
        resolutions = {
            mission_url: {
                "resolved": candidate(
                    "media", "video", resolved_url, "Apollo 11 mission page",
                    resolved_from_page=mission_url,
                    reason="fixture; resolved embedded media from page " + mission_url,
                ),
                "reason": None,
            },
            duplicate_url: {
                "resolved": candidate(
                    "media", "video", main_url, "Apollo 11 HD videos page",
                    resolved_from_page=duplicate_url,
                    reason="fixture; resolved duplicate media",
                ),
                "reason": None,
            },
            gallery_url: {"resolved": None, "reason": "no direct/stream embedded media found in page HTML"},
        }
        sizes = {
            main_url: {"bytes": 30_000_000, "source": "HTTP Content-Length header"},
            image_url: {"bytes": 1_000_000, "source": "HTTP Content-Length header"},
            resolved_url: {"bytes": 5_000_000, "source": "HTTP-CR total"},
        }

        def run_plan(total_mb):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                sa.scout, "scout", return_value=dict(OPEN_RESULT)
            ), mock.patch.object(sa.research, "research", return_value=copy.deepcopy(fake)), mock.patch.object(
                sa, "_resolve_research_page_candidate", side_effect=lambda cand: resolutions[cand["url"]]
            ) as resolver, mock.patch.object(
                sa, "_probe_remote_size", side_effect=lambda url: sizes.get(url, {"bytes": None, "source": None})
            ) as size_probe, mock.patch.object(sa, "download_any") as downloader:
                payload = sa.run_find(
                    "Apollo 11", sources=["wikimedia"], allow_install=False,
                    research_enabled=True, download_research_n=5, dry_run=True,
                    total_mb=total_mb, out_dir=str(Path(tmp) / "out"),
                )
            downloader.assert_not_called()
            return payload, resolver, size_probe

        payload, resolver, size_probe = run_plan(500)
        plan = payload["plan"]
        self.assertEqual([item["url"] for item in plan], [main_url, image_url, resolved_url])
        self.assertEqual([item["projected_bytes"] for item in plan], [30_000_000, 1_000_000, 5_000_000])
        self.assertEqual([item["estimated_size_source"] for item in plan], [
            "HTTP Content-Length header", "HTTP Content-Length header", "HTTP-CR total",
        ])
        self.assertEqual(plan[0]["kind"], "media")
        self.assertEqual(plan[2]["kind"], "media")
        self.assertEqual(plan[2]["resolved_from_page"], mission_url)
        self.assertEqual(plan[2]["original_kind"], "page")
        self.assertEqual(payload["projected_total_bytes"], 36_000_000)
        self.assertTrue(size_probe.called)
        # Gallery page yield no embedded media; duplicate page resolved to already-listed main.mov.
        unresolved = [item for item in payload["download_skips"] if item.get("reason") == "unresolved_page"]
        self.assertEqual([item["url"] for item in unresolved], [gallery_url])
        notes = " ".join(item.get("note") or "" for item in payload.get("download_notes") or [])
        self.assertIn("skipped duplicate", notes)
        self.assertIn("skipped for auto-download", notes)

        # A small budget pre-skips the 30 MB .mov using the probed size and plans smaller media.
        payload2, _resolver2, _probe2 = run_plan(10)
        self.assertEqual([item["url"] for item in payload2["plan"]], [image_url, resolved_url])
        self.assertEqual([item["projected_bytes"] for item in payload2["plan"]], [1_000_000, 5_000_000])
        budget_skips = [item for item in payload2["download_skips"] if item.get("reason") == "total_budget"]
        self.assertEqual(len(budget_skips), 1)
        self.assertEqual(budget_skips[0]["url"], main_url)
        self.assertEqual(budget_skips[0]["projected_bytes"], 30_000_000)

    def test_find_research_download_with_no_downloadable_candidates(self):
        fake = fake_research_payload()
        fake["candidates"] = [c for c in fake["candidates"] if not c.get("auto_download")]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=dict(OPEN_RESULT)
        ), mock.patch.object(sa.research, "research", return_value=fake), mock.patch.object(sa, "download_any") as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["wikimedia"], allow_install=False,
                research_enabled=True, download_research_n=2, out_dir=str(Path(tmp) / "out"),
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertEqual(payload["download_summary"]["research"], 0)
        self.assertEqual(payload["download_summary"]["requested"]["research"], 2)
        self.assertTrue(any(
            item["source"] == "research" and "no auto-download research candidates" in item["message"]
            for item in payload["download_errors"]
        ))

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

    def test_download_n_does_not_trigger_research_downloads(self):
        fake = fake_research_payload()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=dict(OPEN_RESULT)
        ), mock.patch.object(sa.research, "research", return_value=fake), mock.patch.object(
            sa, "download_any"
        ) as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["wikimedia"], allow_install=False,
                research_enabled=True, download_n=1, out_dir=str(Path(tmp) / "out"),
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertEqual(payload["download_summary"]["research"], 0)
        self.assertEqual(payload["download_summary"]["youtube"], 0)
        self.assertEqual(
            [item for item in payload["download_errors"] if item["source"] == "youtube"],
            [{"source": "youtube", "message": "download skipped: YouTube is not in --sources"}],
        )
        self.assertFalse(any(item["source"] == "research" for item in payload["download_errors"]))
        self.assertIn("Download split:", sa.render_find_markdown(payload))

    def test_download_research_requires_research_flag(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=dict(OPEN_RESULT)
        ), mock.patch.object(sa, "download_any") as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["wikimedia"], allow_install=False,
                download_research_n=1, out_dir=str(Path(tmp) / "out"),
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertIn(
            {"source": "research", "message": "download skipped: --download-research requires --research"},
            payload["download_errors"],
        )
        self.assertEqual(payload["download_summary"]["research"], 0)
        self.assertEqual(payload["download_summary"]["requested"]["research"], 1)

    def test_research_download_selection_ignores_leads_even_in_legacy_payloads(self):
        fake = fake_research_payload()
        for cand in fake["candidates"]:
            cand.pop("auto_download", None)
        # Even without the explicit field, an unrelated title/URL is not auto-downloaded.
        legacy_unrelated = {
            "kind": "media", "category": "video", "title": "Dragonfly rotorcraft",
            "url": "https://official.demo.example/media/dragonfly.mp4", "confidence": 0.85, "score": 4.5,
            "reason": "embedded media on homepage (og:video)", "found_on": "https://official.demo.example/",
            "source_type": "homepage_embed", "official": True, "downloadable": True,
            "download_mode": "auto", "media_kind": "video", "license_url": None, "note": None,
            "site_source": "wikidata_p856", "page_title": "NASA",
        }
        fake["candidates"] = [legacy_unrelated]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=dict(OPEN_RESULT)
        ), mock.patch.object(sa.research, "research", return_value=fake), mock.patch.object(
            sa, "download_any"
        ) as downloader:
            payload = sa.run_find(
                "Apollo 11", sources=["wikimedia"], allow_install=False,
                research_enabled=True, download_research_n=1, out_dir=str(Path(tmp) / "out"),
            )
        downloader.assert_not_called()
        self.assertTrue(any(
            item["source"] == "research" and "no auto-download research candidates" in item["message"]
            for item in payload["download_errors"]
        ))

    def test_find_research_with_cli_parser_and_cmd_find(self):
        parser = sa.build_parser()
        args = parser.parse_args([
            "find", "Apollo 11", "--research", "--download", "2", "--download-research", "1",
            "--research-limit", "5", "--json",
        ])
        self.assertTrue(args.research)
        self.assertEqual(args.download, 2)
        self.assertEqual(args.download_research, 1)
        self.assertEqual(args.research_limit, 5)
        defaults = parser.parse_args(["find", "Apollo 11", "--research"])
        self.assertEqual(defaults.download_research, 0)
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
        self.assertEqual(mocked.call_args.kwargs["download_research_n"], 1)
        self.assertEqual(json.loads(stdout.getvalue())["research"]["subject"], "Apollo 11")

    def test_find_research_passes_entity_override_and_probe_flag_to_research(self):
        fake = fake_research_payload()
        with mock.patch.object(sa.scout, "scout", return_value=dict(OPEN_RESULT)), mock.patch.object(
            sa.research, "research", return_value=fake
        ) as mocked:
            sa.run_find(
                "Tel Aviv protests December 2026", sources=["wikimedia"], allow_install=False,
                research_enabled=True, entity_override="Tel Aviv", probe_probable_official=True,
            )
        mocked.assert_called_once_with(
            "Tel Aviv protests December 2026", limit=12,
            entity_override="Tel Aviv", probe_probable_official=True,
        )
        parser = sa.build_parser()
        args = parser.parse_args([
            "find", "Apollo 11", "--research", "--entity", "Apollo 11", "--probe-probable-official",
        ])
        args.sources = ["wikimedia"]
        minimal = {
            "subject": "Apollo 11", "pack": None, "sources": ["wikimedia"], "youtube_searched": False,
            "open_searched": True, "angles": [{"name": "general", "query": "Apollo 11", "candidates": []}],
            "open": {"results": [], "errors": []}, "errors": [], "downloads": [], "download_errors": [],
            "research": fake,
        }
        stdout = io.StringIO()
        with mock.patch.object(sa, "run_find", return_value=minimal) as run_mock, contextlib.redirect_stdout(stdout):
            code = sa.cmd_find(args)
        self.assertEqual(code, 0)
        self.assertEqual(run_mock.call_args.kwargs["entity_override"], "Apollo 11")
        self.assertTrue(run_mock.call_args.kwargs["probe_probable_official"])
        self.assertFalse(run_mock.call_args.kwargs["allow_probable_official_downloads"])
        args_opt = parser.parse_args([
            "find", "Apollo 11", "--research", "--probe-probable-official",
            "--allow-probable-official-downloads", "--json",
        ])
        args_opt.sources = ["wikimedia"]
        with mock.patch.object(sa, "run_find", return_value=minimal) as run_mock2, contextlib.redirect_stdout(io.StringIO()):
            code = sa.cmd_find(args_opt)
        self.assertEqual(code, 0)
        self.assertTrue(run_mock2.call_args.kwargs["allow_probable_official_downloads"])
        research_parser = sa.build_parser()
        args_research = research_parser.parse_args([
            "research", "Apollo 11", "--probe-probable-official",
            "--allow-probable-official-downloads", "--json",
        ])
        fake_payload = {"subject": "Apollo 11", "entity": {}, "sources": [], "sites": [], "candidates": [], "download_candidates": [], "errors": [], "leads": [], "stats": {}}
        with mock.patch.object(sa.research, "research", return_value=fake_payload) as research_mock, contextlib.redirect_stdout(io.StringIO()):
            code = sa.cmd_research(args_research)
        self.assertEqual(code, 0)
        self.assertTrue(research_mock.call_args.kwargs["probe_probable_official"])
        self.assertTrue(research_mock.call_args.kwargs["allow_probable_official_downloads"])

    def test_render_find_markdown_research_only_payload(self):
        payload = {
            "subject": "Apollo 11", "pack": None, "youtube_searched": False, "open_searched": False,
            "angles": [{"name": "general", "query": "Apollo 11", "candidates": []}], "open": None,
            "research": fake_research_payload(), "errors": [], "downloads": [], "download_errors": [],
        }
        text = sa.render_find_markdown(payload)
        self.assertIn("Found **6** research candidates.", text)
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
            # --download N alone must not trigger research downloads when YouTube is not selected.
            no_research = sa.run_find(
                self.base + "/", sources=["wikimedia"], research_enabled=True, download_n=1,
                out_dir=str(out_dir), allow_install=False, timeout=30,
            )
            self.assertEqual(no_research["downloads"], [])
            self.assertEqual(no_research["download_summary"]["research"], 0)
            self.assertFalse(out_dir.exists())
            payload = sa.run_find(
                self.base + "/", sources=["wikimedia"], research_enabled=True, download_research_n=1,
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
            self.assertEqual(payload["download_summary"]["research"], 1)
            self.assertEqual(payload["download_summary"]["youtube"], 0)
            self.assertEqual(payload["download_summary"]["requested"]["research"], 1)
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

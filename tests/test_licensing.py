#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Tests for the structured licence-signal layer (stdlib only, localhost fixtures)."""
from __future__ import annotations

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
sys.path.insert(0, str(SCRIPTS))

import embed  # noqa: E402
import licensing  # noqa: E402
import sa  # noqa: E402

requires_posix_fake_ytdlp = unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")

CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"

HTML_EXPLICIT_LINK = (
    '<!doctype html><html><head><title>Explicit licence page</title>'
    f'<link rel="license" href="{CC_BY_4}"></head>'
    '<body><video controls src="/clip.mp4"></video></body></html>'
)

HTML_FOOTER_TEXT = (
    '<!doctype html><html><head><title>Footer text page</title></head>'
    '<body><p>Watch the clip</p><video controls src="/clip.mp4"></video>'
    f'<footer>Licensed under CC BY 4.0 — {CC_BY_4}</footer></body></html>'
)

HTML_SCRIPT_ONLY = (
    '<!doctype html><html><head><title>Script only page</title>'
    f'<script>window.cfg = {{"license": "{CC_BY_4}"}};</script>'
    f'<style>/* {CC_BY_4} */</style>'
    f'<meta property="og:image" content="{CC_BY_4}pixel.png"></head>'
    '<body><!-- ' + CC_BY_4 + ' -->'
    '<noscript>CC BY 4.0 https://creativecommons.org/licenses/by/4.0/</noscript>'
    f'<template><a rel="license" href="{CC_BY_4}">CC BY 4.0</a></template>'
    f'<img src="{CC_BY_4}pixel.gif" alt="">'
    '<video controls src="/clip.mp4"></video></body></html>'
)

HTML_YOUTUBE_ON_CC_PAGE = (
    '<!doctype html><html><head><title>Launch page</title>'
    f'<link rel="license" href="{CC_BY_4}"></head>'
    '<body><h1>Keynote</h1>'
    '<iframe src="https://www.youtube.com/embed/abc123"></iframe></body></html>'
)

HTML_JSONLD_VIDEO = (
    '<!doctype html><html><head><title>Video JSON-LD</title>'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"VideoObject","name":"Clip",'
    '"contentUrl":"https://cdn.example.org/clip.mp4",'
    '"license":"https://creativecommons.org/licenses/by-sa/4.0/"}'
    '</script></head><body></body></html>'
)

HTML_JSONLD_PAGE = (
    '<!doctype html><html><head><title>Page JSON-LD</title>'
    '<script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"WebPage","name":"Article",'
    '"license":{"@type":"CreativeWork","name":"CC BY 4.0","url":"' + CC_BY_4 + '"}}'
    '</script></head><body><p>Text</p></body></html>'
)


class LicenseNormalizationTests(unittest.TestCase):
    def test_cc_url_variants(self) -> None:
        cases = {
            "https://creativecommons.org/licenses/by/4.0/": "CC-BY-4.0",
            "http://creativecommons.org/licenses/by/4.0/deed.en": "CC-BY-4.0",
            "https://creativecommons.org/licenses/by/4.0/legalcode": "CC-BY-4.0",
            "//creativecommons.org/licenses/by-sa/4.0/": "CC-BY-SA-4.0",
            "https://creativecommons.org/licenses/by-nc/4.0/": "CC-BY-NC-4.0",
            "https://creativecommons.org/licenses/by-nd/4.0/": "CC-BY-ND-4.0",
            "https://creativecommons.org/licenses/by-nc-sa/4.0/": "CC-BY-NC-SA-4.0",
            "https://creativecommons.org/licenses/by-nc-nd/4.0/": "CC-BY-NC-ND-4.0",
            "https://creativecommons.org/licenses/by-sa-nc/4.0/": "CC-BY-NC-SA-4.0",
            "http://creativecommons.org/licenses/by-sa/2.0/uk/": "CC-BY-SA-2.0",
            "https://creativecommons.org/publicdomain/zero/1.0/": "CC0-1.0",
            "https://creativecommons.org/publicdomain/mark/1.0/": "PDM-1.0",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(licensing.normalize_spdx(url), expected)

    def test_cc_url_without_version_is_marked_unspecified(self) -> None:
        match = licensing.normalize_license_url("https://creativecommons.org/licenses/by/")
        self.assertIsNotNone(match)
        self.assertEqual(match["spdx"], "CC-BY")
        self.assertIsNone(match["version"])
        self.assertEqual(match["display"], "CC-BY (version unspecified)")
        self.assertEqual(licensing.normalize_spdx("https://creativecommons.org/licenses/by-sa/"), "CC-BY-SA")

    def test_unknown_version_url_keeps_base_and_notes_it(self) -> None:
        match = licensing.normalize_license_url("https://creativecommons.org/licenses/by/9.9/")
        self.assertEqual(match["spdx"], "CC-BY")
        self.assertIsNone(match["version"])
        self.assertIn("9.9", match["version_note"])

    def test_non_cc_url_is_not_normalized(self) -> None:
        for url in (
            "https://example.org/license",
            "https://creativecommons.org/about/",
            "https://creativecommons.org/licenses/sampling/1.0/",
            "",
            None,
        ):
            with self.subTest(url=url):
                self.assertIsNone(licensing.normalize_license_url(url))

    def test_license_text_forms(self) -> None:
        cases = {
            "CC BY 4.0": "CC-BY-4.0",
            "cc-by-nc-sa 4.0": "CC-BY-NC-SA-4.0",
            "CC BY-NC-ND 3.0": "CC-BY-NC-ND-3.0",
            "CC BY-ND 4.0": "CC-BY-ND-4.0",
            "CC BY-NC 4.0": "CC-BY-NC-4.0",
            "Creative Commons Attribution 4.0 International": "CC-BY-4.0",
            "Creative Commons Attribution-ShareAlike 4.0 International License": "CC-BY-SA-4.0",
            "Creative Commons Attribution-NonCommercial-NoDerivatives 4.0": "CC-BY-NC-ND-4.0",
            "Creative Commons Attribution license (reuse allowed)": "CC-BY",
            "CC BY": "CC-BY",
            "CC BY-SA": "CC-BY-SA",
            "CC0 1.0 Universal": "CC0-1.0",
            "Public Domain Mark 1.0": "PDM-1.0",
            "Licensed under https://creativecommons.org/licenses/by-sa/4.0/.": "CC-BY-SA-4.0",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(licensing.normalize_spdx(text), expected)

    def test_ambiguous_or_unrecognized_text_is_not_normalized(self) -> None:
        for text in (
            "Standard YouTube License",
            "All rights reserved",
            "Creative Commons by Jane Doe",
            "Copyright 2024 Example Corp",
            "unknown — check the source page",
            "",
            None,
        ):
            with self.subTest(text=text):
                self.assertIsNone(licensing.normalize_license_text(text))

    def test_standard_youtube_detection(self) -> None:
        self.assertTrue(licensing.is_standard_youtube_license("Standard YouTube License"))
        self.assertTrue(licensing.is_standard_youtube_license("Standard YouTube licence"))
        self.assertFalse(licensing.is_standard_youtube_license("Creative Commons Attribution license"))


class YtdlpSignalTests(unittest.TestCase):
    def test_cc_by_string_normalized_with_version_unspecified(self) -> None:
        signal = licensing.from_ytdlp(
            {"license": "Creative Commons Attribution license (reuse allowed)", "extractor_key": "Youtube"}
        )
        self.assertEqual(signal["spdx"], "CC-BY")
        self.assertEqual(signal["display"], "CC-BY (version unspecified)")
        self.assertEqual(signal["scope"], "platform-metadata")
        self.assertEqual(signal["confidence"], "medium")
        self.assertEqual(signal["source"], "yt-dlp")
        self.assertEqual(signal["raw"], "Creative Commons Attribution license (reuse allowed)")
        self.assertIn("not verified", signal["reason"])

    def test_standard_youtube_text_is_not_a_reuse_licence(self) -> None:
        signal = licensing.from_ytdlp({"license": "Standard YouTube License"})
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["label"], "standard YouTube licence / not detected")
        self.assertEqual(signal["scope"], "platform-metadata")
        self.assertEqual(signal["confidence"], "medium")
        self.assertEqual(signal["source"], "yt-dlp")
        self.assertIn("not a reuse licence", signal["reason"])

    def test_youtube_without_license_field_is_standard_not_detected(self) -> None:
        signal = licensing.from_ytdlp({"license": None, "extractor_key": "Youtube"})
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["label"], "standard YouTube licence / not detected")
        self.assertEqual(signal["scope"], "platform-metadata")

    def test_non_youtube_without_license_is_no_signal(self) -> None:
        signal = licensing.from_ytdlp({"license": None, "extractor_key": "Vimeo"})
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["scope"], "unknown")
        self.assertEqual(signal["source"], "none")
        self.assertIn("No licence metadata", signal["reason"])

    def test_license_url_can_supply_version(self) -> None:
        signal = licensing.from_ytdlp(
            {"license": "Creative Commons Attribution", "license_url": CC_BY_4}
        )
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["url"], CC_BY_4)
        self.assertEqual(signal["raw"], "Creative Commons Attribution")

    def test_unrecognized_string_preserves_raw_and_stays_low(self) -> None:
        signal = licensing.from_ytdlp({"license": "All rights reserved"})
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["scope"], "platform-metadata")
        self.assertEqual(signal["confidence"], "low")
        self.assertEqual(signal["raw"], "All rights reserved")

    def test_conflicting_license_and_url_lowers_confidence(self) -> None:
        signal = licensing.from_ytdlp(
            {"license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/"}
        )
        self.assertEqual(signal["spdx"], "CC-BY-SA-4.0")
        self.assertEqual(signal["confidence"], "low")
        self.assertIn("conflicts", signal["reason"])


class OpenSourceSignalTests(unittest.TestCase):
    def test_wikimedia_and_openverse_are_media_level(self) -> None:
        wiki = licensing.from_open_source("wikimedia", "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(wiki["spdx"], "CC-BY-SA-4.0")
        self.assertEqual(wiki["scope"], "media-level")
        self.assertEqual(wiki["confidence"], "high")
        self.assertEqual(wiki["source"], "open-source:wikimedia")
        openverse = licensing.from_open_source("openverse", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/")
        self.assertEqual(openverse["spdx"], "CC0-1.0")
        self.assertEqual(openverse["scope"], "media-level")
        self.assertEqual(openverse["confidence"], "high")

    def test_archive_public_domain_claim_is_not_pdm(self) -> None:
        signal = licensing.from_open_source("archive", "Public domain", None)
        self.assertIsNone(signal["spdx"])
        self.assertIn("Public domain", signal["label"])
        self.assertEqual(signal["confidence"], "low")

    def test_nasa_guidelines_are_generic(self) -> None:
        signal = licensing.from_open_source(
            "nasa", "NASA media usage guidelines (usually not copyrighted; check item)", "https://example.org/nasa"
        )
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["scope"], "platform-metadata")
        self.assertEqual(signal["confidence"], "low")


class HtmlLicenseTests(unittest.TestCase):
    def test_explicit_cc_link_is_page_level_medium(self) -> None:
        result = licensing.analyze_html(HTML_EXPLICIT_LINK, "https://example.org/page")
        signal = result["license"]
        self.assertEqual(result["license_url"], CC_BY_4)
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "medium")
        self.assertEqual(signal["source"], "link:rel=license")
        self.assertEqual(signal["url"], CC_BY_4)
        self.assertIn("not proof", signal["reason"])
        self.assertEqual(len(result["signals"]), 1)

    def test_anchor_rel_license_and_meta_license(self) -> None:
        anchor_html = (
            f'<html><body><a rel="license" href="{CC_BY_4}">CC BY 4.0</a></body></html>'
        )
        anchor = licensing.analyze_html(anchor_html, "https://example.org/")["license"]
        self.assertEqual(anchor["spdx"], "CC-BY-4.0")
        self.assertEqual(anchor["scope"], "page-level")
        self.assertEqual(anchor["confidence"], "medium")
        self.assertEqual(anchor["source"], "a:rel=license")

        meta_html = '<html><head><meta name="license" content="https://creativecommons.org/licenses/by-nc/4.0/"></head><body></body></html>'
        meta = licensing.analyze_html(meta_html, "https://example.org/")["license"]
        self.assertEqual(meta["spdx"], "CC-BY-NC-4.0")
        self.assertEqual(meta["scope"], "page-level")
        self.assertEqual(meta["confidence"], "medium")
        self.assertEqual(meta["source"], "meta:name=license")
        self.assertEqual(meta["url"], "https://creativecommons.org/licenses/by-nc/4.0/")

    def test_meta_license_text_without_url(self) -> None:
        meta_html = '<html><head><meta name="license" content="CC BY 4.0"></head><body></body></html>'
        result = licensing.analyze_html(meta_html, "https://example.org/")
        self.assertEqual(result["license"]["spdx"], "CC-BY-4.0")
        self.assertIsNone(result["license_url"])

    def test_jsonld_on_video_object_is_media_level_high(self) -> None:
        result = licensing.analyze_html(HTML_JSONLD_VIDEO, "https://example.org/")
        signal = result["license"]
        self.assertEqual(signal["spdx"], "CC-BY-SA-4.0")
        self.assertEqual(signal["scope"], "media-level")
        self.assertEqual(signal["confidence"], "high")
        self.assertEqual(signal["source"], "json-ld:video")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")

    def test_jsonld_on_webpage_is_page_level_medium(self) -> None:
        signal = licensing.analyze_html(HTML_JSONLD_PAGE, "https://example.org/")["license"]
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "medium")
        self.assertEqual(signal["source"], "json-ld:page")

    def test_schemeless_creativecommons_url_is_resolved(self) -> None:
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"VideoObject","contentUrl":"https://cdn.example.org/v.mp4",'
            '"license":"creativecommons.org/licenses/by/4.0/"}'
            '</script></head><body></body></html>'
        )
        result = licensing.analyze_html(html, "https://example.org/")
        self.assertEqual(result["license"]["spdx"], "CC-BY-4.0")
        self.assertEqual(result["license"]["scope"], "media-level")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by/4.0/")

    def test_jsonld_graph_prefers_video_node_and_keeps_page_signal(self) -> None:
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":"https://schema.org","@graph":['
            '{"@type":"WebPage","license":"https://creativecommons.org/licenses/by/4.0/"},'
            '{"@type":"VideoObject","contentUrl":"https://cdn.example.org/v.mp4",'
            '"license":{"@type":"CreativeWork","name":"CC BY-SA 4.0",'
            '"url":"https://creativecommons.org/licenses/by-sa/4.0/"}}]}'
            '</script></head><body></body></html>'
        )
        result = licensing.analyze_html(html, "https://example.org/")
        self.assertEqual(result["license"]["spdx"], "CC-BY-SA-4.0")
        self.assertEqual(result["license"]["scope"], "media-level")
        self.assertEqual(result["license"]["confidence"], "high")
        self.assertEqual([s["spdx"] for s in result["signals"]], ["CC-BY-SA-4.0", "CC-BY-4.0"])
        self.assertEqual(result["signals"][1]["scope"], "page-level")

    def test_footer_text_fallback_is_page_level_low(self) -> None:
        result = licensing.analyze_html(HTML_FOOTER_TEXT, "https://example.org/")
        signal = result["license"]
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "low")
        self.assertEqual(signal["source"], "page-text")
        self.assertIn("footer", signal["reason"])
        self.assertIn("not proof", signal["reason"])
        self.assertEqual(result["license_url"], CC_BY_4)

    def test_footer_role_with_nested_elements_is_still_footer(self) -> None:
        html = (
            '<html><body><div role="contentinfo"><div class="inner">'
            f'<a href="{CC_BY_4}">CC BY 4.0</a>'
            '</div><p>More footer text</p></div><p>Body text</p></body></html>'
        )
        signal = licensing.analyze_html(html, "https://example.org/")["license"]
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["confidence"], "low")
        self.assertIn("footer", signal["reason"])
        # Text after the footer element is not treated as footer text.
        later = (
            '<html><body><footer><div>site</div></footer>'
            f'<p>Licensed under {CC_BY_4}</p></body></html>'
        )
        later_signal = licensing.analyze_html(later, "https://example.org/")["license"]
        self.assertEqual(later_signal["spdx"], "CC-BY-4.0")
        self.assertIn("visible page text", later_signal["reason"])
        self.assertNotIn("footer text", later_signal["reason"])

    def test_plain_footer_link_without_rel_is_low_fallback(self) -> None:
        html = f'<html><body><footer><a href="{CC_BY_4}">CC BY 4.0</a></footer></body></html>'
        signal = licensing.analyze_html(html, "https://example.org/")["license"]
        self.assertEqual(signal["spdx"], "CC-BY-4.0")
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "low")
        self.assertEqual(signal["source"], "page-link")
        self.assertIn("footer", signal["reason"])

    def test_script_style_tracker_and_template_mentions_are_ignored(self) -> None:
        result = licensing.analyze_html(HTML_SCRIPT_ONLY, "https://example.org/")
        self.assertIsNone(result["license"])
        self.assertIsNone(result["license_url"])
        self.assertEqual(result["signals"], [])

    def test_explicit_beats_text_fallback_and_records_both(self) -> None:
        html = (
            '<html><body>'
            f'<footer><a href="{CC_BY_4}">CC BY 4.0</a></footer>'
            '<script type="application/ld+json">'
            '{"@type":"VideoObject","contentUrl":"https://cdn.example.org/v.mp4",'
            '"license":"https://creativecommons.org/licenses/by-sa/4.0/"}'
            '</script></body></html>'
        )
        result = licensing.analyze_html(html, "https://example.org/")
        self.assertEqual(result["license"]["spdx"], "CC-BY-SA-4.0")
        self.assertEqual(result["license"]["scope"], "media-level")
        self.assertEqual(result["license"]["confidence"], "high")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(len(result["signals"]), 2)
        self.assertEqual(result["signals"][1]["spdx"], "CC-BY-4.0")
        self.assertEqual(result["signals"][1]["scope"], "page-level")
        self.assertEqual(result["signals"][1]["confidence"], "low")

    def test_embedded_player_flag_adds_caution_to_page_signal(self) -> None:
        html = (
            f'<html><head><link rel="license" href="{CC_BY_4}"></head>'
            '<body><iframe src="https://www.youtube.com/embed/abc"></iframe></body></html>'
        )
        result = licensing.analyze_html(html, "https://example.org/", embedded_player=True)
        signal = result["license"]
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "medium")
        self.assertIn("embedded", signal["reason"])
        self.assertIn("not", signal["reason"].lower())

    def test_malformed_jsonld_and_no_license(self) -> None:
        html = '<html><head><script type="application/ld+json">{broken json</script></head><body>No licence here</body></html>'
        result = licensing.analyze_html(html, "https://example.org/")
        self.assertIsNone(result["license"])
        self.assertIsNone(result["license_url"])

    def test_explicit_non_cc_link_is_recorded_without_identifier(self) -> None:
        html = '<html><head><link rel="license" href="https://example.org/terms"></head><body></body></html>'
        result = licensing.analyze_html(html, "https://example.org/")
        signal = result["license"]
        self.assertIsNone(signal["spdx"])
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "medium")
        self.assertEqual(signal["url"], "https://example.org/terms")
        self.assertEqual(result["license_url"], "https://example.org/terms")


CLIP_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200


class LocalEndpointTests(unittest.TestCase):
    """Exercise embedded pages, yt-dlp wrapping and manifests against localhost."""

    @classmethod
    def setUpClass(cls) -> None:
        routes = {
            "/clip.mp4": (200, "video/mp4", CLIP_BYTES),
            "/cc-page": (200, "text/html", HTML_EXPLICIT_LINK.encode("utf-8")),
            "/footer-page": (200, "text/html", HTML_FOOTER_TEXT.encode("utf-8")),
            "/script-page": (200, "text/html", HTML_SCRIPT_ONLY.encode("utf-8")),
            "/yt-page": (200, "text/html", HTML_YOUTUBE_ON_CC_PAGE.encode("utf-8")),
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

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._probe = mock.patch.object(sa, "_probe_duration", return_value=None)
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    # -- embed.extract_embedded ------------------------------------------------

    def test_extract_embedded_returns_existing_url_and_structured_license(self) -> None:
        result = embed.extract_embedded(HTML_EXPLICIT_LINK, "https://example.org/page")
        self.assertEqual(result["license_url"], CC_BY_4)
        self.assertEqual(result["license"]["spdx"], "CC-BY-4.0")
        self.assertEqual(result["license"]["scope"], "page-level")
        self.assertEqual(result["license"]["confidence"], "medium")
        self.assertEqual(result["license"]["source"], "link:rel=license")
        self.assertEqual(len(result["license_signals"]), 1)
        self.assertEqual([c["url"] for c in result["candidates"]], ["https://example.org/clip.mp4"])

    def test_extract_embedded_script_only_has_no_license(self) -> None:
        result = embed.extract_embedded(HTML_SCRIPT_ONLY, "https://example.org/page")
        self.assertIsNone(result["license_url"])
        self.assertIsNone(result["license"])
        self.assertEqual(result["license_signals"], [])

    def test_extract_embedded_youtube_on_cc_page_flags_page_level_only(self) -> None:
        result = embed.extract_embedded(HTML_YOUTUBE_ON_CC_PAGE, self.base + "/yt-page")
        self.assertEqual(result["license"]["spdx"], "CC-BY-4.0")
        self.assertEqual(result["license"]["scope"], "page-level")
        self.assertEqual(result["license"]["confidence"], "medium")
        self.assertIn("embedded", result["license"]["reason"])
        kinds = {c["kind"] for c in result["candidates"]}
        self.assertIn("iframe", kinds)

    # -- embedded page downloads ----------------------------------------------

    def test_embedded_direct_cc_link_records_structured_fields_and_credits(self) -> None:
        out = self.tmp / "direct-out"
        records = sa.download_embedded_page(self.base + "/cc-page", out, allow_install=False)
        entry = records[0]["entry"]
        self.assertEqual(entry["method"], "embedded-direct")
        self.assertEqual(entry["license_url"], CC_BY_4)
        self.assertEqual(entry["license_spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_label"], "CC BY 4.0")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "medium")
        self.assertEqual(entry["license_source"], "link:rel=license")
        self.assertIn("page-level", entry["license"])
        self.assertIn("not proof", entry["license_reason"])
        self.assertEqual(len(entry["license_signals"]), 1)

        manifest_path, credits_path = sa.write_manifest(out, [entry])
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        asset = saved["assets"][0]
        for key in (
            "license_spdx",
            "license_scope",
            "license_confidence",
            "license_source",
            "license_reason",
            "license_signals",
        ):
            self.assertIn(key, asset)
        self.assertEqual(asset["license_spdx"], "CC-BY-4.0")
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("CC-BY-4.0 (CC BY 4.0) — scope: page-level; confidence: medium", credits)
        self.assertIn("**Licence evidence:**", credits)
        self.assertIn(f"**Licence URL:** {CC_BY_4}", credits)
        self.assertIn("not legal clearance", credits)
        self.assertIn("not permission", credits)

    def test_embedded_footer_text_is_low_confidence_page_signal(self) -> None:
        out = self.tmp / "footer-out"
        records = sa.download_embedded_page(self.base + "/footer-page", out, allow_install=False)
        entry = records[0]["entry"]
        self.assertEqual(entry["license_spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "low")
        self.assertEqual(entry["license_source"], "page-text")
        self.assertIn("footer", entry["license_reason"])
        self.assertEqual(entry["license_url"], CC_BY_4)

    def test_embedded_script_only_page_records_no_signal(self) -> None:
        out = self.tmp / "script-out"
        records = sa.download_embedded_page(self.base + "/script-page", out, allow_install=False)
        entry = records[0]["entry"]
        self.assertEqual(entry["license"], sa.NO_LICENSE)
        self.assertIsNone(entry["license_url"])
        self.assertIsNone(entry["license_spdx"])
        self.assertEqual(entry["license_scope"], "unknown")
        self.assertEqual(entry["license_confidence"], "low")
        self.assertEqual(entry["license_source"], "none")
        self.assertEqual(entry["license_signals"], [])

    def test_plain_direct_download_has_no_signal_fields(self) -> None:
        out = self.tmp / "direct-plain"
        record = sa.download_direct(self.base + "/clip.mp4", out)
        entry = record["entry"]
        self.assertEqual(entry["license"], sa.NO_LICENSE)
        self.assertIsNone(entry["license_url"])
        self.assertIsNone(entry["license_spdx"])
        self.assertEqual(entry["license_scope"], "unknown")
        self.assertEqual(entry["license_confidence"], "low")
        self.assertEqual(entry["license_source"], "none")
        self.assertEqual(entry["license_signals"], [])
        _, credits_path = sa.write_manifest(out, [entry])
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("**Licence signal:** not detected — scope: unknown; confidence: low", credits)
        self.assertIn("not clearance", credits)

    def test_page_hosted_stream_keeps_page_scope_when_ytdlp_has_no_signal(self) -> None:
        html = (
            f'<html><head><link rel="license" href="{CC_BY_4}"></head>'
            '<body><video src="/live/master.m3u8"></video></body></html>'
        )
        extracted = embed.extract_embedded(html, self.base + "/stream-page")
        self.assertEqual(extracted["candidates"][0]["kind"], "stream")
        fake_entry = {
            "file": "stream.mp4",
            "source_url": self.base + "/stream-page",
            "title": "Stream",
            "publisher": "127.0.0.1",
            "creator": "127.0.0.1",
            "license": sa.NO_LICENSE,
            "license_url": None,
            "method": "yt-dlp",
        }
        fake_entry.update(licensing.entry_fields(licensing.from_ytdlp({})))
        fake_record = {"entry": fake_entry, "path": str(self.tmp / "stream.mp4")}
        with mock.patch.object(sa.embed, "fetch_html", return_value=(self.base + "/stream-page", html)), \
                mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), \
                mock.patch.object(sa, "download_via_ytdlp", return_value=fake_record):
            records = sa.download_embedded_page(self.base + "/stream-page", self.tmp / "stream-out", allow_install=False)
        entry = records[0]["entry"]
        self.assertEqual(entry["method"], "embedded-ytdlp")
        self.assertEqual(entry["license_spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "medium")
        self.assertEqual(entry["license_source"], "link:rel=license")
        self.assertEqual(entry["license_url"], CC_BY_4)
        self.assertIn("page-level", entry["license"])
        self.assertEqual(len(entry["license_signals"]), 1)

    def test_ytdlp_probe_reports_structured_signal(self) -> None:
        class FakeProc:
            returncode = 0
            stdout = json.dumps(
                {"title": "Probe clip", "license": "Creative Commons Attribution license (reuse allowed)", "extractor_key": "Youtube"}
            ) + "\n"
            stderr = ""

        with mock.patch.object(sa.subprocess, "run", return_value=FakeProc()):
            probe = sa.ytdlp_probe("/fake/yt-dlp", "https://www.youtube.com/watch?v=abc")
        self.assertEqual(probe["license_signal"]["spdx"], "CC-BY")
        self.assertEqual(probe["license_signal"]["scope"], "platform-metadata")
        report = {
            "url": "https://www.youtube.com/watch?v=abc",
            "title": "Probe clip",
            "license_url": None,
            "license": None,
            "license_signals": [],
            "candidates": [],
            "yt_dlp": probe,
        }
        markdown = sa.render_inspect_markdown([report])
        self.assertIn("signal: CC-BY (version unspecified) — scope: platform-metadata; confidence: medium", markdown)

    def _fake_ytdlp(self) -> Path:
        script = self.tmp / "fake-yt-dlp"
        script.write_text(
            r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if "--version" in sys.argv:
    print("fake-yt-dlp 1.0"); sys.exit(0)
mode = os.environ.get("FAKE_LICENSE_MODE", "standard")
tmpl = sys.argv[sys.argv.index("-o") + 1]
out = Path(tmpl.split("%(title", 1)[0])
out.mkdir(parents=True, exist_ok=True)
if mode == "standard":
    info = {"license": "Standard YouTube License", "license_url": None, "extractor_key": "Youtube"}
elif mode == "none_youtube":
    info = {"license": None, "license_url": None, "extractor_key": "Youtube"}
elif mode == "cc":
    info = {"license": "Creative Commons Attribution license (reuse allowed)", "license_url": None,
            "extractor_key": "Youtube"}
else:
    info = {"license": None, "license_url": None, "extractor_key": "Vimeo"}
info.update({"title": "Embedded Clip", "uploader": "Uploader", "channel": "Channel", "id": "abc123",
             "duration": 12.5, "webpage_url": "https://www.youtube.com/watch?v=abc123"})
final = out / "Embedded Clip [abc123].mp4"
final.write_bytes(b"\x00" * 100)
final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
print(str(final))
''',
            encoding="utf-8",
        )
        script.chmod(0o755)
        return script

    def _download_yt_page(self, mode: str, name: str) -> dict:
        fake = self._fake_ytdlp()
        out = self.tmp / name
        with mock.patch.dict(os.environ, {"FAKE_LICENSE_MODE": mode}), mock.patch.object(
            sa, "find_ytdlp", return_value=str(fake)
        ):
            records = sa.download_embedded_page(
                self.base + "/yt-page", out, allow_install=False
            )
        self.assertEqual(len(records), 1)
        return records[0]["entry"]

    @requires_posix_fake_ytdlp
    def test_embedded_youtube_on_cc_page_does_not_inherit_page_license(self) -> None:
        for mode in ("standard", "none_youtube"):
            with self.subTest(mode=mode):
                entry = self._download_yt_page(mode, "yt-" + mode)
                self.assertEqual(entry["method"], "embedded-ytdlp")
                self.assertEqual(entry["license_spdx"], None)
                self.assertEqual(entry["license_label"], "standard YouTube licence / not detected")
                self.assertEqual(entry["license_scope"], "platform-metadata")
                self.assertEqual(entry["license_source"], "yt-dlp")
                self.assertIsNone(entry["license_url"])
                self.assertIn("standard YouTube licence / not detected", entry["license"])
                self.assertEqual(len(entry["license_signals"]), 2)
                self.assertEqual(entry["license_signals"][0]["source"], "yt-dlp")
                page_signal = entry["license_signals"][1]
                self.assertEqual(page_signal["spdx"], "CC-BY-4.0")
                self.assertEqual(page_signal["scope"], "page-level")
                self.assertEqual(page_signal["source"], "link:rel=license")
                self.assertIn("embedded", page_signal["reason"])
                self.assertIn("not", page_signal["reason"].lower())

    @requires_posix_fake_ytdlp
    def test_embedded_youtube_cc_metadata_keeps_page_signal_secondary(self) -> None:
        entry = self._download_yt_page("cc", "yt-cc")
        self.assertEqual(entry["license_spdx"], "CC-BY")
        self.assertEqual(entry["license_display"], "CC-BY (version unspecified)")
        self.assertEqual(entry["license_scope"], "platform-metadata")
        self.assertEqual(entry["license_confidence"], "medium")
        self.assertEqual(entry["license_source"], "yt-dlp")
        self.assertIsNone(entry["license_url"])
        self.assertIn("Creative Commons Attribution", entry["license"])
        self.assertIn("CC-BY (version unspecified)", entry["license"])
        scopes = [(s["spdx"], s["scope"], s["source"]) for s in entry["license_signals"]]
        self.assertEqual(
            scopes,
            [("CC-BY", "platform-metadata", "yt-dlp"), ("CC-BY-4.0", "page-level", "link:rel=license")],
        )

    @requires_posix_fake_ytdlp
    def test_non_youtube_iframe_without_metadata_keeps_page_signal_secondary(self) -> None:
        # A non-YouTube iframe whose yt-dlp metadata has no licence at all: the page-level
        # signal is recorded separately and never becomes the embedded video's licence.
        html = (
            f'<html><head><link rel="license" href="{CC_BY_4}"></head>'
            '<body><iframe src="https://player.vimeo.com/video/123"></iframe></body></html>'
        )
        fake = self._fake_ytdlp()
        out = self.tmp / "vimeo-out"
        with mock.patch.object(sa.embed, "fetch_html", return_value=(self.base + "/vimeo-page", html)), \
                mock.patch.object(sa, "find_ytdlp", return_value=str(fake)), \
                mock.patch.dict(os.environ, {"FAKE_LICENSE_MODE": "none_other"}):
            records = sa.download_embedded_page(self.base + "/vimeo-page", out, allow_install=False)
        entry = records[0]["entry"]
        self.assertIsNone(entry["license_spdx"])
        self.assertIsNone(entry["license_url"])
        self.assertEqual(entry["license_scope"], "unknown")
        self.assertEqual(entry["license_source"], "none")
        self.assertIn("embedded player", entry["license_reason"])
        self.assertEqual(len(entry["license_signals"]), 1)
        self.assertEqual(entry["license_signals"][0]["spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_signals"][0]["scope"], "page-level")
        self.assertIn("embedded", entry["license_signals"][0]["reason"])

    # -- inspect and enrichment ------------------------------------------------

    def test_inspect_urls_reports_structured_license(self) -> None:
        reports = sa.inspect_urls([self.base + "/cc-page"], probe_ytdlp=False)
        report = reports[0]
        self.assertEqual(report["license_url"], CC_BY_4)
        self.assertEqual(report["license"]["spdx"], "CC-BY-4.0")
        self.assertEqual(report["license"]["scope"], "page-level")
        self.assertEqual(report["license"]["confidence"], "medium")
        markdown = sa.render_inspect_markdown(reports)
        self.assertIn("Licence link detected:", markdown)
        self.assertIn("Licence signal: CC-BY-4.0 (CC BY 4.0) — scope: page-level; confidence: medium", markdown)
        self.assertIn("Evidence:", markdown)

    def test_enrich_page_license_does_not_override_youtube_signal(self) -> None:
        entry = {
            "license": "standard YouTube licence / not detected (yt-dlp metadata; platform default is not a reuse licence; verify on source page)",
            "license_url": None,
            "extractor": "HTML5MediaEmbed",
        }
        base_signal = licensing.from_ytdlp({"license": "Standard YouTube License"})
        entry.update(licensing.entry_fields(base_signal))
        with mock.patch.object(
            sa.embed, "fetch_html", return_value=(self.base + "/cc-page", HTML_EXPLICIT_LINK)
        ):
            sa._enrich_page_license(entry, self.base + "/cc-page")
        self.assertIsNone(entry["license_url"])
        self.assertEqual(entry["license_label"], "standard YouTube licence / not detected")
        self.assertEqual(entry["license_scope"], "platform-metadata")
        self.assertEqual(len(entry["license_signals"]), 2)
        self.assertEqual(entry["license_signals"][1]["scope"], "page-level")

    def test_enrich_page_license_uses_page_signal_when_entry_has_none(self) -> None:
        entry = {"license": sa.NO_LICENSE, "license_url": None, "extractor": "HTML5MediaEmbed"}
        entry.update(licensing.entry_fields(licensing.from_ytdlp({})))
        with mock.patch.object(
            sa.embed, "fetch_html", return_value=(self.base + "/cc-page", HTML_EXPLICIT_LINK)
        ):
            sa._enrich_page_license(entry, self.base + "/cc-page")
        self.assertEqual(entry["license_url"], CC_BY_4)
        self.assertEqual(entry["license_spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "medium")
        self.assertEqual(entry["license_source"], "link:rel=license")
        self.assertEqual(entry["license_checked_on"], self.base + "/cc-page")

    # -- yt-dlp wrapper and open source ---------------------------------------

    @requires_posix_fake_ytdlp
    def test_download_via_ytdlp_normalizes_cc_string(self) -> None:
        fake = self._fake_ytdlp()
        out = self.tmp / "ytdlp-out"
        with mock.patch.dict(os.environ, {"FAKE_LICENSE_MODE": "cc"}):
            record = sa.download_via_ytdlp(
                "https://www.youtube.com/watch?v=abc123",
                out,
                ytdlp=str(fake),
                allow_install=False,
            )
        entry = record["entry"]
        self.assertEqual(entry["license_spdx"], "CC-BY")
        self.assertEqual(entry["license_display"], "CC-BY (version unspecified)")
        self.assertEqual(entry["license_scope"], "platform-metadata")
        self.assertEqual(entry["license_confidence"], "medium")
        self.assertEqual(entry["license_source"], "yt-dlp")
        self.assertIn("Creative Commons Attribution", entry["license"])
        self.assertIn("→ CC-BY (version unspecified)", entry["license"])
        self.assertIn("not verified", entry["license_reason"])

    def test_open_source_download_records_media_level_signal(self) -> None:
        out = self.tmp / "open-out"
        result = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Open clip",
            "page_url": self.base + "/wiki-page",
            "media_url": self.base + "/clip.mp4",
            "author": "Someone",
            "license": "CC BY-SA 4.0",
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "provider": "Wikimedia Commons",
        }
        record = sa.download_open_result(result, out)
        entry = record["entry"]
        self.assertEqual(entry["method"], "open-direct")
        self.assertEqual(entry["license"], "CC BY-SA 4.0")
        self.assertEqual(entry["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(entry["license_spdx"], "CC-BY-SA-4.0")
        self.assertEqual(entry["license_scope"], "media-level")
        self.assertEqual(entry["license_confidence"], "high")
        self.assertEqual(entry["license_source"], "open-source:wikimedia")
        self.assertEqual(entry["open_source"], "wikimedia")

    # -- manifest and CREDITS --------------------------------------------------

    @requires_posix_fake_ytdlp
    def test_credits_renders_secondary_signals_and_keeps_legacy_entries(self) -> None:
        out = self.tmp / "credits-out"
        entry = self._download_yt_page("standard", "credits-yt")
        legacy = {
            "file": "legacy.mp4",
            "title": "Legacy clip",
            "publisher": "Example",
            "creator": "Example",
            "license": "CC BY 4.0",
            "license_url": CC_BY_4,
            "downloaded_at": "2026-12-21T00:00:00Z",
            "method": "direct",
        }
        _, credits_path = sa.write_manifest(out, [entry, legacy])
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("**Licence signal:** standard YouTube licence / not detected — scope: platform-metadata; confidence: medium", credits)
        self.assertIn("**Also recorded (secondary signal):** CC-BY-4.0 (CC BY 4.0) — scope: page-level; confidence: medium", credits)
        self.assertIn("not legal clearance", credits)
        # Legacy-style entries still render with their recorded string unchanged.
        self.assertIn("**Licence signal:** CC BY 4.0 — https://creativecommons.org/licenses/by/4.0/", credits)

    def test_credits_for_no_signal_entry_is_explicit(self) -> None:
        out = self.tmp / "no-signal-out"
        entry = {"file": "none.mp4", "title": "No licence clip", "publisher": "Example", "creator": "Example"}
        entry.update(licensing.entry_fields(None))
        entry.update(
            {
                "source_url": "https://example.org/none",
                "downloaded_at": "2026-12-21T00:00:00Z",
                "method": "direct",
                "license": sa.NO_LICENSE,
                "license_url": None,
            }
        )
        _, credits_path = sa.write_manifest(out, [entry])
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("**Licence signal:** not detected — scope: unknown; confidence: low", credits)
        self.assertIn("not clearance", credits)
        self.assertNotIn("CC-BY", credits)

    def test_entry_fields_and_secondary_reconstruction(self) -> None:
        primary = licensing.from_ytdlp({"license": "Standard YouTube License"})
        page = licensing.analyze_html(HTML_YOUTUBE_ON_CC_PAGE, "https://example.org/", embedded_player=True)["license"]
        fields = licensing.entry_fields(primary, [page])
        self.assertEqual(fields["license_spdx"], None)
        self.assertEqual(fields["license_scope"], "platform-metadata")
        self.assertEqual(len(fields["license_signals"]), 2)
        entry = dict(fields, license_url=None, license="standard YouTube licence / not detected")
        secondary = licensing.secondary_signals_for_entry(entry)
        self.assertEqual(len(secondary), 1)
        self.assertEqual(secondary[0]["spdx"], "CC-BY-4.0")
        self.assertEqual(secondary[0]["scope"], "page-level")
        rebuilt = licensing.signal_from_entry(entry)
        self.assertEqual(rebuilt["label"], "standard YouTube licence / not detected")
        self.assertEqual(rebuilt["scope"], "platform-metadata")


if __name__ == "__main__":
    unittest.main()

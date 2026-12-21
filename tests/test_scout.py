#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the keyless scout helpers (stdlib only, no network)."""
from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import scout  # noqa: E402


class ScoutTests(unittest.TestCase):
    def test_archive_query_plain_text_targets_title(self) -> None:
        query = scout._archive_query("cricket highlights", "movies")
        self.assertEqual(query, "title:(cricket highlights) AND mediatype:(movies)")

    def test_archive_query_passes_through_lucene_syntax(self) -> None:
        query = scout._archive_query("collection:(prelinger) AND title:(factory)", "movies")
        self.assertEqual(
            query,
            "(collection:(prelinger) AND title:(factory)) AND mediatype:(movies)",
        )
        query_with_media = scout._archive_query("title:(cricket) AND mediatype:(image)", "movies")
        self.assertEqual(query_with_media, "(title:(cricket) AND mediatype:(image))")

    def test_archive_query_handles_long_natural_language_queries(self) -> None:
        query = scout._archive_query("India vs Australia 2023 World Cup final", "movies")
        self.assertEqual(
            query,
            "title:(India Australia 2023 World Cup final) AND mediatype:(movies)",
        )

    def test_scout_preserves_partial_errors_and_forwards_retries(self) -> None:
        seen = []

        def fake_wikimedia(query, kind, limit, timeout, retries):
            seen.append(("wikimedia", kind, retries))
            if kind == "video":
                return [{"source": "wikimedia", "kind": "video", "title": "ok", "url": "u"}]
            raise RuntimeError("image search busy")

        def fake_nasa(query, kind, limit, timeout, retries):
            seen.append(("nasa", kind, retries))
            return [{"source": "nasa", "kind": kind, "title": "nasa-" + kind}]

        with mock.patch.dict(scout.RUNNERS, {"wikimedia": fake_wikimedia, "nasa": fake_nasa}, clear=True):
            payload = scout.scout("test subject", "all", ["wikimedia", "nasa"], 2, 5, 0)
        self.assertEqual(len(payload["results"]), 3)
        self.assertEqual(
            payload["errors"],
            [{"source": "wikimedia", "kind": "image", "message": "image search busy"}],
        )
        self.assertIn(("wikimedia", "video", 0), seen)
        self.assertIn(("wikimedia", "image", 0), seen)
        self.assertIn(("nasa", "image", 0), seen)
        # Openverse has no video endpoint, so an image-only task is created for kind="all".
        with mock.patch.dict(scout.RUNNERS, {"openverse": fake_nasa}, clear=True):
            only_images = scout.scout("test", "all", ["openverse"], 2, 5, 1)
        self.assertEqual(len(only_images["results"]), 1)
        self.assertEqual(only_images["results"][0]["kind"], "image")
        self.assertEqual(only_images["errors"], [])

    def test_openverse_licence_formatting(self) -> None:
        self.assertEqual(
            scout._openverse_licence({"license": "by-nc-nd", "license_version": "2.0"}),
            "CC BY-NC-ND 2.0",
        )
        self.assertEqual(scout._openverse_licence({"license": "cc0", "license_version": "1.0"}), "CC0 1.0")
        self.assertEqual(
            scout._openverse_licence({"license": "pdm", "license_version": "1.0"}),
            "Public Domain Mark 1.0",
        )
        self.assertEqual(scout._openverse_licence({}), "unknown — check the source page")

    def test_clean_text_strips_html_and_entities(self) -> None:
        self.assertEqual(scout.clean_text("<b>Jane &amp; Co</b> <a href='#'>Photo</a>"), "Jane & Co Photo")
        self.assertEqual(scout.clean_text(["A", "B"]), "A, B")
        self.assertEqual(scout.clean_text({"value": "<i>C</i>"}), "C")
        self.assertIsNone(scout.clean_text("   <br> "))

    def test_interleave(self) -> None:
        groups = [[{"id": "v1"}, {"id": "v2"}], [{"id": "i1"}]]
        self.assertEqual(
            [item["id"] for item in scout.interleave(groups, 3)],
            ["v1", "i1", "v2"],
        )
        self.assertEqual([item["id"] for item in scout.interleave(groups, 2)], ["v1", "i1"])

    def test_parse_sources(self) -> None:
        self.assertEqual(scout.parse_sources("all"), list(scout.SOURCES))
        self.assertEqual(scout.parse_sources("commons,ia,nasa"), ["wikimedia", "archive", "nasa"])
        with self.assertRaises(argparse.ArgumentTypeError):
            scout.parse_sources("bogus")

    def test_render_markdown_groups_by_source(self) -> None:
        payload = {
            "query": "cricket",
            "kind": "image",
            "results": [
                {
                    "source": "wikimedia",
                    "kind": "image",
                    "title": "Cricket match",
                    "page_url": "https://commons.wikimedia.org/wiki/File:Cricket.jpg",
                    "media_url": "https://upload.wikimedia.org/cricket.jpg",
                    "license": "CC BY-SA 4.0",
                    "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                    "author": "Someone",
                }
            ],
            "errors": [{"source": "nasa", "message": "timeout"}],
        }
        text = scout.render_markdown(payload)
        self.assertIn("### Wikimedia Commons (1)", text)
        self.assertIn("Cricket match", text)
        self.assertIn("### Source errors", text)
        self.assertIn("Open each candidate page and confirm the licence", text)
        self.assertTrue(text.rstrip().endswith("not clearances."))

    def test_result_has_stable_keys(self) -> None:
        item = scout.result(source="wikimedia", kind="image", title="X")
        for key in ("source", "kind", "title", "page_url", "media_url", "author", "license", "license_url", "provider", "date"):
            self.assertIn(key, item)
        self.assertEqual(item["license"], "unknown — check the source page")
        json.dumps(item)  # serializable by construction


if __name__ == "__main__":
    unittest.main()

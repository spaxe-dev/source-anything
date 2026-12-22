#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the keyless scout helpers (stdlib only, no network)."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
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

    def test_plan_queries_variants_dedupe_and_pipes(self) -> None:
        self.assertEqual(
            scout.plan_queries("main query", ["alias| alias ", "MAIN QUERY", "  other   alias "]),
            ["main query", "alias", "other alias"],
        )
        self.assertEqual(scout.plan_queries(["a|b", "c"]), ["a", "b", "c"])
        self.assertEqual(scout.plan_queries("", None), [])
        self.assertEqual(scout.plan_queries("  a   b  "), ["a b"])

    def test_dedupe_results_prefers_media_then_page_then_title(self) -> None:
        first = {"source": "wikimedia", "kind": "image", "title": "A", "media_url": "https://upload.example/A.jpg"}
        dup = dict(first, page_url="https://commons.example/File:A.jpg")
        same_page_other_media = {
            "source": "openverse",
            "kind": "image",
            "title": "B",
            "page_url": "https://source.example/gallery",
            "media_url": "https://cdn.example/one.jpg",
        }
        same_page_other_media_2 = {
            "source": "openverse",
            "kind": "image",
            "title": "C",
            "page_url": "https://source.example/gallery#top",
            "media_url": "https://cdn.example/two.jpg",
        }
        no_url_a = {"source": "archive", "kind": "image", "title": "Same   Title"}
        no_url_b = {"source": "archive", "kind": "image", "title": "same title"}
        out = scout.dedupe_results([first, dup, same_page_other_media, same_page_other_media_2, no_url_a, no_url_b])
        self.assertEqual(out, [first, same_page_other_media, same_page_other_media_2, no_url_a])
        self.assertIs(out[0], first)

    def test_rank_open_results_relevance_source_metadata_and_gate(self) -> None:
        results = [
            {"source": "archive", "kind": "image", "title": "World Cup cricket 2023", "page_url": "u1"},
            {"source": "nasa", "kind": "image", "title": "Space station", "page_url": "u2"},
            {"source": "wikimedia", "kind": "image", "title": "World Cup cricket 2023", "page_url": "u3"},
            {"source": "wikimedia", "kind": "image", "title": "Cricket World Cup final highlights", "page_url": "u4"},
            {
                "source": "archive",
                "kind": "image",
                "title": "Random title",
                "description": "Cricket World Cup final match",
                "page_url": "u5",
            },
        ]
        ranked = scout.rank_open_results(results, "cricket world cup final")
        self.assertEqual([item["page_url"] for item in ranked], ["u4", "u3", "u1", "u5", "u2"])
        # No extra fields or mutation: scoring never changes the result schema.
        self.assertEqual(
            set(ranked[0]),
            {"source", "kind", "title", "page_url"},
        )
        self.assertEqual(ranked[0], results[3])

        gated = scout.rank_open_results(results, "cricket world cup final", min_coverage=0.6)
        self.assertEqual([item["page_url"] for item in gated], ["u4", "u3", "u1"])
        self.assertEqual(scout.rank_open_results(results, "cricket world cup final", limit=2), ranked[:2])

        # Alias/translation variants: each result is scored against its best variant.
        variants = [
            {"source": "wikimedia", "kind": "image", "title": "Finale de la Coupe du monde 1998", "page_url": "fr"},
            {"source": "wikimedia", "kind": "image", "title": "Final de la Copa del Mundo 2014", "page_url": "es"},
            {"source": "wikimedia", "kind": "image", "title": "Copa 2014", "page_url": "partial"},
        ]
        ranked_multi = scout.rank_open_results(
            variants, ["Coupe du monde 1998 finale", "Copa del Mundo 2014 final"], min_coverage=0.6
        )
        self.assertEqual(sorted(item["page_url"] for item in ranked_multi), ["es", "fr"])

    def test_tokenize_multilingual_stopwords_accents_and_cjk(self) -> None:
        self.assertEqual(scout.tokenize("Coupe du monde 1998 finale"), ["coupe", "monde", "1998", "finale"])
        self.assertEqual(scout.tokenize("Copa do Mundo 2014 final"), ["copa", "mundo", "2014", "final"])
        self.assertEqual(
            scout.tokenize("Finale de la Coupe du Monde 1998"), ["finale", "coupe", "monde", "1998"]
        )
        self.assertEqual(scout.tokenize("Atlético Café"), ["atletico", "cafe"])
        self.assertEqual(scout.tokenize("the of and vs"), [])
        self.assertEqual(scout.tokenize("世界杯 决赛"), ["世界杯", "决赛"])
        # CJK titles without spaces still match query tokens as substrings.
        ranked = scout.rank_open_results(
            [
                {"source": "wikimedia", "kind": "image", "title": "Unrelated stadium", "page_url": "no"},
                {"source": "wikimedia", "kind": "image", "title": "2022年世界杯决赛", "page_url": "yes"},
            ],
            "世界杯 决赛",
            min_coverage=0.6,
        )
        self.assertEqual([item["page_url"] for item in ranked], ["yes"])
        self.assertEqual(scout._archive_query("Coupe du monde 1998 finale", "movies"), "title:(Coupe monde 1998 finale) AND mediatype:(movies)")

    def test_scout_multi_query_merges_dedupes_and_ranks(self) -> None:
        calls = []

        def fake_wikimedia(query, kind, limit, timeout, retries):
            calls.append((query, kind, limit, timeout, retries))
            if kind != "image":
                return []
            if query == "India vs Australia 2023 World Cup final":
                return [
                    scout.result(
                        source="wikimedia",
                        kind="image",
                        title="Cricket World Cup 2023 Final Australia v India",
                        page_url="https://commons.example/File:A.jpg",
                        media_url="https://upload.example/A.jpg",
                    ),
                    scout.result(
                        source="wikimedia",
                        kind="image",
                        title="Unrelated stadium crowd",
                        page_url="https://commons.example/File:B.jpg",
                        media_url="https://upload.example/B.jpg",
                    ),
                ]
            return [
                scout.result(
                    source="wikimedia",
                    kind="image",
                    title="Cricket World Cup 2023 Final Australia v India",
                    page_url="https://commons.example/File:A.jpg",
                    media_url="https://upload.example/A.jpg",
                ),
                scout.result(
                    source="wikimedia",
                    kind="image",
                    title="Cricket World Cup 2023 trophy",
                    page_url="https://commons.example/File:C.jpg",
                    media_url="https://upload.example/C.jpg",
                ),
            ]

        with mock.patch.dict(scout.RUNNERS, {"wikimedia": fake_wikimedia}, clear=True):
            payload = scout.scout(
                "India vs Australia 2023 World Cup final",
                "image",
                ["wikimedia"],
                2,
                5,
                0,
                extra_queries=["2023 Cricket World Cup final"],
            )
        self.assertEqual(calls, [
            ("India vs Australia 2023 World Cup final", "image", 2, 5, 0),
            ("2023 Cricket World Cup final", "image", 2, 5, 0),
        ])
        self.assertEqual(payload["query"], "India vs Australia 2023 World Cup final")
        self.assertEqual(
            payload["queries"],
            ["India vs Australia 2023 World Cup final", "2023 Cricket World Cup final"],
        )
        self.assertEqual(
            [item["page_url"] for item in payload["results"]],
            ["https://commons.example/File:A.jpg", "https://commons.example/File:C.jpg"],
        )
        self.assertEqual(payload["errors"], [])

    def test_scout_kind_all_partial_errors_with_variants(self) -> None:
        def fake_archive(query, kind, limit, timeout, retries):
            if kind == "video":
                if query == "main query":
                    raise RuntimeError("video search busy")
                return [
                    scout.result(
                        source="archive",
                        kind="video",
                        title="Variant video hit",
                        page_url="https://archive.example/variant-video",
                    )
                ]
            return [
                scout.result(
                    source="archive",
                    kind="image",
                    title="Image hit",
                    page_url="https://archive.example/image",
                )
            ]

        with mock.patch.dict(scout.RUNNERS, {"archive": fake_archive}, clear=True):
            payload = scout.scout("main query", "all", ["archive"], 2, 5, 0, extra_queries=["variant"])
        self.assertEqual(
            payload["errors"],
            [{"source": "archive", "kind": "video", "message": "video search busy"}],
        )
        self.assertEqual(
            [(item["kind"], item["page_url"]) for item in payload["results"]],
            [("video", "https://archive.example/variant-video"), ("image", "https://archive.example/image")],
        )
        # Identical failures across variants are reported once.
        def always_fail(query, kind, limit, timeout, retries):
            raise RuntimeError("down")

        with mock.patch.dict(scout.RUNNERS, {"archive": always_fail}, clear=True):
            failed = scout.scout("main query", "all", ["archive"], 2, 5, 0, extra_queries=["variant"])
        self.assertEqual(
            failed["errors"],
            [
                {"source": "archive", "kind": "video", "message": "down"},
                {"source": "archive", "kind": "image", "message": "down"},
            ],
        )

    def test_get_json_retries_429_retry_after_and_bounded_wait(self) -> None:
        class FakeResponse:
            def __init__(self, body: bytes) -> None:
                self._body = io.BytesIO(body)

            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *exc) -> bool:
                return False

            def read(self) -> bytes:
                return self._body.read()

        url = "https://api.openverse.org/v1/images/?q=x"
        throttle = urllib.error.HTTPError(
            url, 429, "Too Many Requests", {"Retry-After": "0.5"}, io.BytesIO(b'{"detail":"slow down"}')
        )
        with mock.patch.object(
            scout.urllib.request, "urlopen", side_effect=[throttle, FakeResponse(b'{"results": []}')]
        ) as opener, mock.patch.object(scout.time, "sleep") as sleeper:
            payload = scout.get_json(url, timeout=5, retries=1)
        self.assertEqual(payload, {"results": []})
        self.assertEqual(opener.call_count, 2)
        sleeper.assert_called_once_with(0.5)

        # A server asking for a very long wait stops immediately with a clear error.
        long_wait = urllib.error.HTTPError(
            url,
            429,
            "Too Many Requests",
            {"Retry-After": "81808"},
            io.BytesIO(b'{"detail":"Request was throttled."}'),
        )
        with mock.patch.object(scout.urllib.request, "urlopen", side_effect=long_wait) as opener, mock.patch.object(
            scout.time, "sleep"
        ) as sleeper:
            with self.assertRaises(RuntimeError) as ctx:
                scout.get_json(url, timeout=5, retries=2)
        self.assertEqual(opener.call_count, 1)
        sleeper.assert_not_called()
        message = str(ctx.exception)
        self.assertIn("HTTP 429 from api.openverse.org", message)
        self.assertIn("Request was throttled.", message)
        self.assertIn("retry after 81808s", message)

    def test_get_json_backoff_for_5xx_and_timeouts(self) -> None:
        class FakeResponse:
            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *exc) -> bool:
                return False

            def read(self) -> bytes:
                return b'{"ok": true}'

        url = "https://archive.org/advancedsearch.php?q=x"
        error = urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b"busy"))
        with mock.patch.object(
            scout.urllib.request, "urlopen", side_effect=[error, FakeResponse()]
        ) as opener, mock.patch.object(scout.time, "sleep") as sleeper:
            self.assertEqual(scout.get_json(url, timeout=5, retries=1), {"ok": True})
        self.assertEqual(opener.call_count, 2)
        sleeper.assert_called_once_with(2.0)

        with mock.patch.object(
            scout.urllib.request, "urlopen", side_effect=[TimeoutError("timed out"), FakeResponse()]
        ) as opener, mock.patch.object(scout.time, "sleep") as sleeper:
            self.assertEqual(scout.get_json(url, timeout=5, retries=1), {"ok": True})
        self.assertEqual(opener.call_count, 2)
        sleeper.assert_called_once_with(1.5)

        failing = urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b""))
        with mock.patch.object(scout.urllib.request, "urlopen", side_effect=failing), mock.patch.object(
            scout.time, "sleep"
        ):
            with self.assertRaises(RuntimeError) as ctx:
                scout.get_json(url, timeout=5, retries=0)
        self.assertIn("HTTP 503 from archive.org", str(ctx.exception))

    def test_openverse_license_type_filter_and_video_short_circuit(self) -> None:
        with mock.patch.object(scout, "get_json", return_value={"results": []}) as getter:
            self.assertEqual(
                scout.search_openverse("cricket", "image", 5, 5, 1, license_type="commercial,modification"),
                [],
            )
        url = getter.call_args[0][0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(query["q"], ["cricket"])
        self.assertEqual(query["license_type"], ["commercial,modification"])
        self.assertEqual(query["page_size"], ["5"])
        with mock.patch.object(scout, "get_json") as getter:
            self.assertEqual(scout.search_openverse("cricket", "video", 5, 5, 1, license_type="commercial"), [])
            getter.assert_not_called()
        self.assertEqual(scout.parse_license_type("commercial,modification,commercial"), "commercial,modification")
        with self.assertRaises(argparse.ArgumentTypeError):
            scout.parse_license_type("commercial,bogus")

    def test_archive_fallback_query_and_result_merge(self) -> None:
        fallbacks = scout._archive_fallbacks("India vs Australia 2023 World Cup final", "movies")
        self.assertEqual(
            fallbacks,
            [
                "title:(India Australia 2023 World) AND mediatype:(movies)",
                "(title:(India Australia 2023 World) OR subject:(India Australia 2023 World) OR description:(India Australia 2023 World)) AND mediatype:(movies)",
            ],
        )
        # The field OR is never a token OR: every field still ANDs the same core words.
        self.assertNotIn(" OR ", fallbacks[0])
        self.assertEqual(fallbacks[1].count(" OR "), 2)
        self.assertEqual(scout._archive_fallbacks("collection:(prelinger) AND title:(factory)", "movies"), [])
        self.assertEqual(scout._archive_fallbacks("cricket", "movies"), [])
        self.assertEqual(
            scout._archive_fallbacks("cricket highlights", "movies"),
            ["(title:(cricket highlights) OR subject:(cricket highlights) OR description:(cricket highlights)) AND mediatype:(movies)"],
        )

        seen = []

        def fake_get_json(url, timeout=20, retries=1):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
            seen.append(q)
            if len(seen) == 1:
                return {"response": {"docs": []}}
            return {
                "response": {
                    "docs": [
                        {
                            "identifier": "cricket-world-cup-2023-final",
                            "title": "Cricket World Cup 2023 Final Australia V India Match Highlights",
                            "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                            "creator": "Uploader",
                        }
                    ]
                }
            }

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            items = scout.search_archive("India vs Australia 2023 World Cup final", "video", 5, 5, 1)
        self.assertEqual(seen, [
            "title:(India Australia 2023 World Cup final) AND mediatype:(movies)",
            "title:(India Australia 2023 World) AND mediatype:(movies)",
        ])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "archive")
        self.assertEqual(items[0]["kind"], "video")
        self.assertEqual(items[0]["page_url"], "https://archive.org/details/cricket-world-cup-2023-final")

        # Explicit Lucene is never rewritten or relaxed.
        lucene_seen = []

        def empty_get_json(url, timeout=20, retries=1):
            lucene_seen.append(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0])
            return {"response": {"docs": []}}

        with mock.patch.object(scout, "get_json", side_effect=empty_get_json):
            self.assertEqual(
                scout.search_archive("collection:(prelinger) AND title:(factory)", "video", 5, 5, 1), []
            )
        self.assertEqual(len(lucene_seen), 1)

    def test_wikimedia_search_term_and_busy_retry(self) -> None:
        self.assertEqual(scout._wikimedia_search_term("cricket highlights", "video"), "cricket highlights filetype:video")
        self.assertEqual(scout._wikimedia_search_term("cricket", "image"), "cricket filetype:bitmap")
        self.assertEqual(
            scout._wikimedia_search_term('category:"Videos of cricket"', "video"),
            'incategory:"Videos of cricket" filetype:video',
        )
        self.assertEqual(
            scout._wikimedia_search_term("cat:Videos of football", "image"),
            'incategory:"Videos of football" filetype:bitmap',
        )
        self.assertEqual(
            scout._wikimedia_search_term('incategory:"Videos of cricket" filetype:webm', "video"),
            'incategory:"Videos of cricket" filetype:webm',
        )

        scout.clear_wikimedia_cache()
        captured = []
        replies = [
            {"error": {"code": "cirrussearch-too-busy-error"}},
            {"query": {"pages": []}},
        ]

        def fake_get_json(url, timeout=20, retries=1):
            captured.append(url)
            return replies.pop(0)

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper, mock.patch.object(scout.random, "uniform", return_value=0.0):
            self.assertEqual(
                scout.search_wikimedia('category:"Videos of cricket"', "video", 3, 5, 1), []
            )
        self.assertEqual(len(captured), 2)
        sleeper.assert_called_once_with(2.0)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(captured[0]).query)
        self.assertEqual(params["gsrsearch"], ['incategory:"Videos of cricket" filetype:video'])
        self.assertEqual(params["gsrnamespace"], ["6"])
        scout.clear_wikimedia_cache()

    def test_nasa_filters_noise_dedupes_and_ranks(self) -> None:
        def row(nasa_id, title, media_type="image", date="1969-07-20T00:00:00Z", desc="", keywords=None):
            return {
                "data": [
                    {
                        "nasa_id": nasa_id,
                        "title": title,
                        "media_type": media_type,
                        "date_created": date,
                        "description": desc,
                        "keywords": keywords or [],
                    }
                ],
                "links": [{"href": f"https://images-assets.nasa.gov/{nasa_id}/thumb.jpg"}],
            }

        payload = {
            "collection": {
                "items": [
                    row("dup1", "NASA Uses Colorado Mountains for Simulated Artemis Moon Landing Course", date="2025-09-12T00:00:00Z"),
                    row("dup2", "NASA Uses Colorado Mountains for Simulated Artemis Moon Landing Course", date="2025-09-12T00:00:00Z"),
                    row("noise", "STEMonstrations: Distribution of Mass", desc="Classroom demonstration of mass.", keywords=["physics"]),
                    row("apollo", "Apollo 11 Moon Landing", desc="Moon landing sequence.", keywords=["moon", "landing"]),
                    row("meta-only", "Artemis II launch", desc="Moon landing preparation and rehearsal.", keywords=["moon landing"]),
                    row("video-only", "Apollo 11 Moon Landing", media_type="video"),
                ]
            }
        }
        captured = []

        def fake_get_json(url, timeout=20, retries=1):
            captured.append(url)
            return payload

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            items = scout.search_nasa("moon landing", "image", 5, 5, 1)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(captured[0]).query)
        self.assertEqual(params["media_type"], ["image"])
        self.assertEqual(params["page_size"], ["15"])
        titles = [item["title"] for item in items]
        self.assertEqual(titles.count("NASA Uses Colorado Mountains for Simulated Artemis Moon Landing Course"), 1)
        self.assertNotIn("STEMonstrations: Distribution of Mass", titles)
        self.assertNotIn("video-only", titles)
        self.assertEqual(titles[0], "Apollo 11 Moon Landing")
        self.assertEqual(len(items), 3)  # apollo, duplicate-collapsed NASA item, metadata-only match
        self.assertEqual(items[0]["source"], "nasa")
        self.assertEqual(items[0]["assets_url"], "https://images-api.nasa.gov/asset/apollo")
        self.assertTrue(items[0]["assets_url"].endswith("/apollo"))
        self.assertEqual(items[0]["page_url"], "https://images.nasa.gov/details/apollo")

    def test_expand_query_langs_via_wikipedia_langlinks(self) -> None:
        calls = []

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if params.get("list") == ["search"]:
                return {"query": {"search": [{"title": "1998 FIFA World Cup"}]}}
            lang = params.get("lllang", [""])[0]
            if lang == "fr":
                return {"query": {"pages": [{"langlinks": [{"title": "Coupe du monde de football 1998"}]}]}}
            raise RuntimeError("langlink endpoint failed")

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            titles = scout.expand_query_langs("Coupe du monde 1998 finale", ["fr", "es"])
        self.assertEqual(titles, ["Coupe du monde de football 1998"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(scout.parse_langs("fr,es,pt,de,it"), ["fr", "es", "pt", "de"])
        self.assertEqual(scout.parse_langs("fr; not-a-lang; es"), ["fr", "es"])

    def test_scout_expand_langs_opt_in_and_error_surfacing(self) -> None:
        calls = []

        def fake_runner(query, kind, limit, timeout, retries):
            calls.append(query)
            return [
                scout.result(
                    source="archive",
                    kind=kind,
                    title="Coupe du monde 1998 finale",
                    page_url=f"https://archive.example/{len(calls)}",
                )
            ]

        with mock.patch.dict(scout.RUNNERS, {"archive": fake_runner}, clear=True), mock.patch.object(
            scout, "expand_query_langs", return_value=["Coupe du monde de football 1998"]
        ) as expander:
            payload = scout.scout(
                "Coupe du monde 1998 finale", "image", ["archive"], 2, 5, 0, expand_langs=["fr"]
            )
        expander.assert_called_once()
        self.assertEqual(calls, ["Coupe du monde 1998 finale", "Coupe du monde de football 1998"])
        self.assertEqual(
            payload["queries"], ["Coupe du monde 1998 finale", "Coupe du monde de football 1998"]
        )
        self.assertEqual(payload["errors"], [])

        calls.clear()
        with mock.patch.dict(scout.RUNNERS, {"archive": fake_runner}, clear=True), mock.patch.object(
            scout, "expand_query_langs", side_effect=RuntimeError("wikipedia unavailable")
        ):
            fallback = scout.scout(
                "Coupe du monde 1998 finale", "image", ["archive"], 2, 5, 0, expand_langs=["fr"]
            )
        self.assertEqual(calls, ["Coupe du monde 1998 finale"])
        self.assertEqual(
            fallback["errors"], [{"source": "wikipedia", "message": "wikipedia unavailable"}]
        )
        self.assertEqual(len(fallback["results"]), 1)

    def test_cli_accepts_repeated_query_pipe_queries_and_lang_flags(self) -> None:
        fake_payload = {
            "query": "main query",
            "queries": ["main query", "alias", "pipe one", "pipe two"],
            "kind": "video",
            "results": [],
            "errors": [],
        }
        stdout = io.StringIO()
        with mock.patch.object(scout, "scout", return_value=fake_payload) as mocked, contextlib.redirect_stdout(stdout):
            code = scout.main(
                [
                    "main query",
                    "--query",
                    "alias",
                    "--queries",
                    "pipe one|pipe two",
                    "--kind",
                    "video",
                    "--source",
                    "archive",
                    "--license-type",
                    "commercial,modification",
                    "--lang",
                    "fr,es",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["queries"], fake_payload["queries"])
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], "main query")
        self.assertEqual(args[1], "video")
        self.assertEqual(args[2], ["archive"])
        self.assertEqual(kwargs["extra_queries"], ["alias", "pipe one", "pipe two"])
        self.assertEqual(kwargs["license_type"], "commercial,modification")
        self.assertEqual(kwargs["expand_langs"], ["fr", "es"])

        no_positional = dict(fake_payload, query="foo", queries=["foo", "bar"])
        stdout = io.StringIO()
        with mock.patch.object(scout, "scout", return_value=no_positional) as mocked, contextlib.redirect_stdout(stdout):
            code = scout.main(["--queries", "foo|bar", "--source", "archive", "--json"])
        self.assertEqual(code, 0)
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], "foo")
        self.assertEqual(kwargs["extra_queries"], ["bar"])

    def test_render_markdown_lists_multiple_queries(self) -> None:
        text = scout.render_markdown(
            {"query": "a", "queries": ["a", "b"], "kind": "image", "results": [], "errors": []}
        )
        self.assertIn('## Source Anything scout — "a" | "b" (image)', text)


class LicenceQualityRankingTests(unittest.TestCase):
    def test_rank_prefers_known_open_licence_over_unknown_archive(self) -> None:
        sf1906 = [
            scout.result(
                source="archive",
                kind="video",
                title="1906 San Francisco earthquake survivors reunite in San Diego 1978",
                page_url="https://archive.org/details/reunion",
                media_url="https://archive.org/download/reunion/reunion.mp4",
                license="unknown — check the item page",
                width=854,
                height=480,
                duration=78,
            ),
            scout.result(
                source="wikimedia",
                kind="video",
                title="San Francisco Earthquake aftermath, 1906.ogv",
                page_url="https://commons.wikimedia.org/wiki/File:Aftermath.ogv",
                media_url="https://upload.wikimedia.org/aftermath.ogv",
                license="Public Domain",
                width=640,
                height=480,
                duration=75,
            ),
            scout.result(
                source="wikimedia",
                kind="video",
                title="San Francisco earthquake and fire, April 18, 1906.webm",
                page_url="https://commons.wikimedia.org/wiki/File:Fire.webm",
                media_url="https://upload.wikimedia.org/fire.webm",
                license="CC BY-SA 4.0",
                width=1280,
                height=720,
                duration=120,
            ),
            scout.result(
                source="archive",
                kind="video",
                title="San Francisco earthquake and fire, April 18, 1906",
                page_url="https://archive.org/details/loc-film",
                media_url="https://archive.org/download/loc-film/film_512kb.mp4",
                license="Public domain. American film first published before 1926.",
                license_url="https://creativecommons.org/publicdomain/mark/1.0/",
                width=640,
                height=480,
                duration=600,
            ),
        ]
        ranked = scout.rank_open_results(sf1906, "1906 San Francisco earthquake")
        self.assertEqual(
            [item["license_tier"] for item in ranked],
            ["open", "open", "open", "unknown"],
        )
        self.assertEqual(ranked[-1]["page_url"], "https://archive.org/details/reunion")
        # The unknown-licence Archive reupload must not win auto-selection.
        self.assertEqual(ranked[0]["source"], "wikimedia")
        self.assertEqual(scout._item_license_tier(sf1906[0]), "unknown")
        self.assertEqual(scout._item_license_tier(sf1906[1]), "open")
        self.assertEqual(sf1906[3]["license_spdx"], "PDM-1.0")

    def test_rank_quality_prefers_higher_resolution_and_explains_reason(self) -> None:
        low = scout.result(
            source="wikimedia",
            kind="video",
            title="Apollo 11 lunar landing",
            page_url="https://commons.example/low",
            license="CC BY-SA 4.0",
            width=640,
            height=360,
            duration=30,
        )
        high = scout.result(
            source="wikimedia",
            kind="video",
            title="Apollo 11 lunar landing",
            page_url="https://commons.example/high",
            license="CC BY-SA 4.0",
            width=1920,
            height=1080,
            duration=30,
        )
        archive_hd_unknown = scout.result(
            source="archive",
            kind="video",
            title="Apollo 11 lunar landing",
            page_url="https://archive.example/unknown",
            license="unknown — check the item page",
            width=1920,
            height=1080,
            duration=30,
        )
        ranked = scout.rank_open_results(
            [low, archive_hd_unknown, high], "Apollo 11 lunar landing"
        )
        self.assertEqual(
            [item["page_url"] for item in ranked],
            ["https://commons.example/high", "https://commons.example/low", "https://archive.example/unknown"],
        )
        evidence = scout.explain_open_result(high, "Apollo 11 lunar landing")
        self.assertEqual(evidence["license_tier"], "open")
        self.assertEqual(evidence["width"], 1920)
        self.assertEqual(evidence["height"], 1080)
        self.assertGreater(evidence["quality_score"], 0.3)
        self.assertIn("open licence", evidence["reason"])
        self.assertIn("1920x1080", evidence["reason"])
        self.assertIn("0:30", evidence["reason"])
        unknown_evidence = scout.explain_open_result(archive_hd_unknown, "Apollo 11 lunar landing")
        self.assertEqual(unknown_evidence["license_tier"], "unknown")
        self.assertIn("licence unknown", unknown_evidence["reason"])
        # Ranking still returns the same dicts, unmutated.
        self.assertEqual(set(high), set(scout.result()))

    def test_user_agent_is_descriptive_and_contact_overridable(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            ua = scout.current_user_agent()
            self.assertIn("source-anything/0.3.0", ua)
            self.assertIn("github.com/spaxe-dev/source-anything", ua)
            self.assertNotIn("Mozilla", ua)
            self.assertNotIn("Chrome", ua)
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_CONTACT": "ops@example.org"}, clear=True):
            self.assertIn("ops@example.org", scout.current_user_agent())
        with mock.patch.dict(os.environ, {"SOURCE_ANYTHING_UA": "custom/1.0 (ops@example.org)"}, clear=True):
            self.assertEqual(scout.current_user_agent(), "custom/1.0 (ops@example.org)")

    def test_license_profile_tiers(self) -> None:
        self.assertEqual(scout.license_profile("CC BY-SA 4.0")["tier"], "open")
        self.assertEqual(scout.license_profile("CC0 1.0")["tier"], "open")
        self.assertEqual(scout.license_profile("Public domain")["tier"], "open")
        self.assertEqual(scout.license_profile("CC BY-NC-ND 4.0")["tier"], "conditional")
        self.assertEqual(scout.license_profile("unknown — check the item page")["tier"], "unknown")
        self.assertEqual(scout.license_profile(None, None)["tier"], "unknown")
        self.assertEqual(scout.license_profile("Pexels License")["tier"], "open")
        self.assertEqual(
            scout.license_profile("See license URL", "https://creativecommons.org/publicdomain/mark/1.0/")["tier"],
            "open",
        )

    def test_wikimedia_and_openverse_results_include_resolution_and_license_tier(self) -> None:
        wiki_payload = {
            "query": {
                "pages": [
                    {
                        "index": 1,
                        "title": "File:Apollo 11 lunar landing.webm",
                        "imageinfo": [
                            {
                                "mime": "video/webm",
                                "url": "https://upload.wikimedia.org/apollo.webm",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Apollo_11_lunar_landing.webm",
                                "width": 1920,
                                "height": 1080,
                                "duration": 12.5,
                                "size": 1234567,
                                "extmetadata": {
                                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"},
                                    "Artist": {"value": "NASA"},
                                },
                            }
                        ],
                    }
                ]
            }
        }
        with mock.patch.object(scout, "get_json", return_value=wiki_payload):
            items = scout.search_wikimedia("Apollo 11", "video", 5, 5, 0)
        item = items[0]
        self.assertEqual((item["width"], item["height"], item["duration"]), (1920, 1080, 12.5))
        self.assertEqual(item["size_bytes"], 1234567)
        self.assertEqual(item["license_tier"], "open")
        self.assertEqual(item["license_spdx"], "CC-BY-SA-4.0")

        openverse_payload = {
            "results": [
                {
                    "title": "Rainy street",
                    "foreign_landing_url": "https://example.org/rain",
                    "url": "https://cdn.example.org/rain.jpg",
                    "width": 1600,
                    "height": 900,
                    "filesize": 222222,
                    "license": "by-nc",
                    "license_version": "4.0",
                    "creator": "Photographer",
                    "source": "Flickr",
                }
            ]
        }
        with mock.patch.object(scout, "get_json", return_value=openverse_payload):
            images = scout.search_openverse("rainy street", "image", 5, 5, 0)
        self.assertEqual((images[0]["width"], images[0]["height"]), (1600, 900))
        self.assertEqual(images[0]["license_tier"], "conditional")
        self.assertEqual(images[0]["license_spdx"], "CC-BY-NC-4.0")


class ArchiveEnrichmentAndDedupeTests(unittest.TestCase):
    def test_search_archive_enriches_media_quality_and_licence_tier(self) -> None:
        docs = [
            {
                "identifier": "loc-film",
                "title": "San Francisco earthquake and fire, April 18, 1906",
                "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                "rights": "Public domain. American film first published before 1926.",
                "creator": "Library of Congress",
                "date": "1906-01-01",
            },
            {
                "identifier": "reunion",
                "title": "1906 San Francisco earthquake survivors reunite in San Diego 1978",
                "creator": "CBS 8",
                "date": "2019-04-19",
            },
        ]
        metadata = {
            "loc-film": {
                "files": [
                    {
                        "name": "film_512kb.mp4",
                        "format": "512Kb MPEG4",
                        "width": "640",
                        "height": "480",
                        "length": "600.5",
                        "size": "1000000",
                    }
                ]
            },
            "reunion": {
                "files": [
                    {
                        "name": "reunion.mp4",
                        "format": "MPEG4",
                        "width": "854",
                        "height": "480",
                        "length": "78.2",
                        "size": "2000000",
                    }
                ]
            },
        }

        def fake_get_json(url, timeout=20, retries=1, **kwargs):
            if "advancedsearch.php" in url:
                return {"response": {"docs": docs}}
            identifier = urllib.parse.unquote(url.rsplit("/", 1)[-1])
            return metadata[identifier]

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            items = scout.search_archive("1906 San Francisco earthquake", "video", 5, 5, 1)
        by_id = {item["identifier"]: item for item in items}
        self.assertEqual(by_id["loc-film"]["license_tier"], "open")
        self.assertEqual(by_id["reunion"]["license_tier"], "unknown")
        self.assertEqual(by_id["loc-film"]["width"], 640)
        self.assertEqual(by_id["loc-film"]["height"], 480)
        self.assertEqual(by_id["loc-film"]["duration"], 600.5)
        self.assertTrue(by_id["loc-film"]["media_url"].startswith("https://archive.org/download/loc-film/"))
        self.assertTrue(by_id["reunion"]["media_url"].endswith("/reunion.mp4"))
        ranked = scout.rank_open_results(items, "1906 San Francisco earthquake")
        self.assertEqual(ranked[0]["identifier"], "loc-film")
        self.assertEqual(ranked[-1]["identifier"], "reunion")

    def test_archive_item_without_video_marked_not_auto_downloadable(self) -> None:
        docs = [
            {
                "identifier": "audio-only",
                "title": "Audio leak Doomsday",
                "rights": None,
                "licenseurl": None,
            }
        ]

        def fake_get_json(url, timeout=20, retries=1, **kwargs):
            if "advancedsearch.php" in url:
                return {"response": {"docs": docs}}
            return {"files": [{"name": "track.mp3", "format": "MP3"}]}

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            items = scout.search_archive("Audio leak Doomsday", "video", 5, 5, 1)
        self.assertEqual(items[0]["media_url"], None)
        self.assertIs(items[0]["auto_downloadable"], False)
        self.assertIn("no downloadable video", items[0]["media_error"])

    def test_dedupe_by_identifier_url_and_normalized_title(self) -> None:
        same_identifier = {
            "source": "archive",
            "kind": "video",
            "identifier": "apollo-11-9379",
            "title": "Apollo 11 row A",
            "page_url": "https://archive.org/details/apollo-11-9379",
            "media_url": None,
        }
        same_identifier_other_url = {
            "source": "archive",
            "kind": "video",
            "identifier": "apollo-11-9379",
            "title": "Apollo 11 row B",
            "page_url": "https://archive.org/details/mirror-row",
            "media_url": None,
        }
        same_title_one = {
            "source": "archive",
            "kind": "image",
            "title": "APOLLO 11 LUNAR LANDING & NEIL ARMSTRONG... 9379",
            "page_url": "https://archive.org/details/one",
        }
        same_title_two = {
            "source": "archive",
            "kind": "image",
            "title": "apollo 11 lunar landing neil armstrong 9379",
            "page_url": "https://archive.org/details/two",
        }
        other_source = {
            "source": "wikimedia",
            "kind": "image",
            "title": "APOLLO 11 LUNAR LANDING & NEIL ARMSTRONG... 9379",
            "page_url": "https://commons.wikimedia.org/wiki/File:Apollo.jpg",
        }
        out = scout.dedupe_results(
            [same_identifier, same_identifier_other_url, same_title_one, same_title_two, other_source]
        )
        self.assertEqual(out, [same_identifier, same_title_one, other_source])

    def test_wikimedia_busy_retries_exhausted_surfaces_error_code(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            if "gsrsearch" in url and "commons.wikimedia.org" in url:
                return {"error": {"code": "cirrussearch-too-busy-error"}}
            if "/rest.php/v1/search/page" in url:
                raise RuntimeError("HTTP 503 from commons.wikimedia.org: media search unavailable")
            if "en.wikipedia.org" in url:
                raise RuntimeError("HTTP 503 from en.wikipedia.org: lookup unavailable")
            raise AssertionError(f"unexpected Wikimedia fallback URL: {url}")

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper, mock.patch.object(scout.random, "uniform", return_value=0.0):
            with self.assertRaises(RuntimeError) as ctx:
                scout.search_wikimedia("robots", "video", 3, 5, 1)
        primary_calls = [url for url in calls if "gsrsearch" in url and "commons.wikimedia.org" in url]
        self.assertEqual(len(primary_calls), 5)
        self.assertEqual(len(calls), 7)  # 5 primary + MediaSearch REST + Wikipedia lookup
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [2.0, 4.0, 8.0, 16.0])
        message = str(ctx.exception)
        self.assertIn("cirrussearch-too-busy-error", message)
        self.assertIn("5 attempts", message)
        self.assertIn("MediaSearch REST", message)
        self.assertIn("Wikipedia/Wikidata Commons files", message)
        self.assertIn("fallback failed", message)
        scout.clear_wikimedia_cache()

    def test_wikimedia_busy_retry_after_and_cap(self) -> None:
        scout.clear_wikimedia_cache()
        replies = [
            {"error": {"code": "maxlag", "retry-after": "7"}},
            {"query": {"pages": []}},
        ]

        def fake_get_json(url, timeout=20, retries=1):
            return replies.pop(0)

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper, mock.patch.object(scout.random, "uniform", return_value=0.0):
            self.assertEqual(scout.search_wikimedia("robots", "video", 3, 5, 1), [])
            sleeper.assert_called_once_with(7.0)
            self.assertEqual(scout._wikimedia_busy_delay(10, {"retry-after": "120"}), 30.0)
            self.assertEqual(scout._wikimedia_busy_delay(0, None), 2.0)
            self.assertEqual(scout._wikimedia_busy_delay(1, None), 4.0)
            self.assertEqual(scout._wikimedia_busy_delay(2, None), 8.0)
            self.assertEqual(scout._wikimedia_busy_delay(3, None), 16.0)
        scout.clear_wikimedia_cache()

    def test_wikimedia_http_retry_after_is_honoured_and_long_wait_not_retried(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            if len(calls) == 1:
                raise RuntimeError(
                    "HTTP 429 from commons.wikimedia.org: slow down (retry after 12s)"
                )
            return {"query": {"pages": []}}

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper, mock.patch.object(scout.random, "uniform", return_value=0.0):
            self.assertEqual(scout.search_wikimedia("retry after subject", "video", 3, 5, 1), [])
        self.assertEqual(len(calls), 2)
        sleeper.assert_called_once_with(12.0)
        scout.clear_wikimedia_cache()

        long_wait_calls = []

        def long_wait(url, timeout=20, retries=1):
            long_wait_calls.append(url)
            raise RuntimeError("HTTP 429 from commons.wikimedia.org: slow (retry after 120s)")

        with mock.patch.object(scout, "get_json", side_effect=long_wait), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper:
            with self.assertRaises(RuntimeError) as ctx:
                scout.search_wikimedia("long wait subject", "video", 3, 5, 1)
        self.assertEqual(len(long_wait_calls), 1)
        sleeper.assert_not_called()
        self.assertIn("retry after 120s", str(ctx.exception))
        scout.clear_wikimedia_cache()

    def test_wikimedia_busy_falls_back_to_mediasearch_and_title_lookup(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []
        imageinfo_payload = {
            "query": {
                "pages": [
                    {
                        "title": "File:Apollo 11 landing.webm",
                        "imageinfo": [
                            {
                                "mime": "video/webm",
                                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Apollo_11_landing.webm",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Apollo_11_landing.webm",
                                "width": 1280,
                                "height": 720,
                                "size": 12345,
                                "extmetadata": {
                                    "LicenseShortName": {"value": "Public domain"},
                                    "Artist": {"value": "NASA"},
                                },
                            }
                        ],
                    }
                ]
            }
        }

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "gsrsearch" in params:
                return {"error": {"code": "cirrussearch-too-busy-error"}}
            if "/rest.php/v1/search/page" in url:
                self.assertIn("Apollo 11 filetype:video", params["q"][0])
                return {"pages": [{"title": "File:Apollo 11 landing.webm"}]}
            if params.get("titles") == ["File:Apollo 11 landing.webm"]:
                self.assertEqual(params.get("action"), ["query"])
                self.assertEqual(params.get("prop"), ["imageinfo"])
                return imageinfo_payload
            raise AssertionError(f"unexpected URL: {url}")

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ) as sleeper, mock.patch.object(scout.random, "uniform", return_value=0.0):
            payload = scout.scout("Apollo 11", "video", ["wikimedia"], 3, 5, 1)
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(payload["results"][0]["title"], "Apollo 11 landing.webm")
        self.assertEqual(payload["results"][0]["author"], "NASA")
        self.assertEqual(len([url for url in calls if "gsrsearch" in url]), 5)
        self.assertEqual([call.args[0] for call in sleeper.call_args_list], [2.0, 4.0, 8.0, 16.0])
        self.assertTrue(
            any(
                error["source"] == "wikimedia"
                and "fallback" in error["message"]
                and "MediaSearch REST" in error["message"]
                for error in payload["errors"]
            ),
            payload["errors"],
        )
        scout.clear_wikimedia_cache()

    def test_wikimedia_busy_falls_back_to_wikidata_after_mediasearch_error(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []
        imageinfo_payload = {
            "query": {
                "pages": [
                    {
                        "title": "File:Apollo 11 moonwalk.webm",
                        "imageinfo": [
                            {
                                "mime": "video/webm",
                                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Apollo_11_moonwalk.webm",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Apollo_11_moonwalk.webm",
                                "extmetadata": {"LicenseShortName": {"value": "Public domain"}},
                            }
                        ],
                    }
                ]
            }
        }

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "en.wikipedia.org" in url:
                return {"query": {"pages": [{"pageprops": {"wikibase_item": "Q43653"}}]}}
            if "gsrsearch" in params and "commons.wikimedia.org" in url:
                return {"error": {"code": "cirrussearch-too-busy-error"}}
            if "/rest.php/v1/search/page" in url:
                raise RuntimeError("HTTP 503 from commons.wikimedia.org: media search down")
            if "wikidata.org" in url:
                self.assertEqual(params.get("ids"), ["Q43653"])
                return {
                    "entities": {
                        "Q43653": {
                            "claims": {
                                "P10": [
                                    {
                                        "mainsnak": {
                                            "datavalue": {"value": "Apollo 11 moonwalk.webm"}
                                        }
                                    }
                                ]
                            }
                        }
                    }
                }
            if params.get("titles") == ["File:Apollo 11 moonwalk.webm"]:
                return imageinfo_payload
            raise AssertionError(f"unexpected URL: {url}")

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ), mock.patch.object(scout.random, "uniform", return_value=0.0):
            items = scout.search_wikimedia("Apollo 11", "video", 3, 5, 1)
        self.assertEqual([item["title"] for item in items], ["Apollo 11 moonwalk.webm"])
        self.assertTrue(any("Wikipedia/Wikidata Commons files" in warning for warning in items.warnings))
        self.assertTrue(any("MediaSearch REST" in warning for warning in items.warnings))
        self.assertTrue(any("en.wikipedia.org" in url or "wikidata.org" in url for url in calls))
        scout.clear_wikimedia_cache()

    def test_wikimedia_category_busy_falls_back_to_category_members(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []
        category_payload = {
            "query": {
                "pages": [
                    {
                        "title": "File:Cricket shot.webm",
                        "imageinfo": [
                            {
                                "mime": "video/webm",
                                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Cricket_shot.webm",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Cricket_shot.webm",
                                "extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}},
                            }
                        ],
                    }
                ]
            }
        }

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if params.get("gsrsearch"):
                return {"error": {"code": "cirrussearch-too-busy-error"}}
            if params.get("generator") == ["categorymembers"]:
                self.assertEqual(params.get("gcmtitle"), ["Category:Videos of cricket"])
                return category_payload
            raise AssertionError(f"unexpected URL: {url}")

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json), mock.patch.object(
            scout.time, "sleep"
        ), mock.patch.object(scout.random, "uniform", return_value=0.0):
            items = scout.search_wikimedia('category:"Videos of cricket"', "video", 3, 5, 1)
        self.assertEqual([item["title"] for item in items], ["Cricket shot.webm"])
        self.assertTrue(any("Commons category members" in warning for warning in items.warnings))
        self.assertTrue(any("generator=categorymembers" in url for url in calls))
        scout.clear_wikimedia_cache()

    def test_wikimedia_direct_file_title_lookup_skips_cirrussearch(self) -> None:
        scout.clear_wikimedia_cache()
        calls = []
        payload = {
            "query": {
                "pages": [
                    {
                        "title": "File:Apollo 11 crew.jpg",
                        "imageinfo": [
                            {
                                "mime": "image/jpeg",
                                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Apollo_11_crew.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Apollo_11_crew.jpg",
                                "width": 400,
                                "height": 300,
                                "extmetadata": {"LicenseShortName": {"value": "Public domain"}},
                            }
                        ],
                    }
                ]
            }
        }

        def fake_get_json(url, timeout=20, retries=1):
            calls.append(url)
            return payload

        with mock.patch.object(scout, "get_json", side_effect=fake_get_json):
            items = scout.search_wikimedia("File:Apollo 11 crew.jpg", "image", 3, 5, 1)
        self.assertEqual([item["title"] for item in items], ["Apollo 11 crew.jpg"])
        self.assertEqual(len(calls), 1)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]).query)
        self.assertEqual(params.get("titles"), ["File:Apollo 11 crew.jpg"])
        self.assertNotIn("gsrsearch", params)
        self.assertEqual(params.get("prop"), ["imageinfo"])
        scout.clear_wikimedia_cache()

    def test_wikimedia_search_cache_hit_and_copy_isolation(self) -> None:
        scout.clear_wikimedia_cache()
        payload = {
            "query": {
                "pages": [
                    {
                        "index": 1,
                        "title": "File:Cached image.jpg",
                        "imageinfo": [
                            {
                                "mime": "image/jpeg",
                                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Cached_image.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Cached_image.jpg",
                                "extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}},
                            }
                        ],
                    }
                ]
            }
        }
        with mock.patch.object(scout, "get_json", return_value=payload) as getter:
            first = scout.search_wikimedia("Cached image subject", "image", 3, 5, 0)
            second = scout.search_wikimedia("Cached image subject", "image", 3, 5, 0)
            self.assertEqual(getter.call_count, 1)
            self.assertEqual([item["title"] for item in second], ["Cached image.jpg"])
            first[0]["title"] = "Mutated"
            third = scout.search_wikimedia("Cached image subject", "image", 3, 5, 0)
            self.assertEqual([item["title"] for item in third], ["Cached image.jpg"])
            self.assertEqual(getter.call_count, 1)
        scout.clear_wikimedia_cache()

    def test_archive_search_respects_retry_after(self) -> None:
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"response": {"docs": []}}'

        url = "https://archive.org/advancedsearch.php?q=test"
        throttle = urllib.error.HTTPError(
            url, 429, "Too Many Requests", {"Retry-After": "0.25"}, io.BytesIO(b"slow down")
        )
        with mock.patch.object(
            scout.urllib.request, "urlopen", side_effect=[throttle, FakeResponse()]
        ) as opener, mock.patch.object(scout.time, "sleep") as sleeper:
            items = scout.search_archive("cricket", "image", 5, 5, 1)
        self.assertEqual(items, [])
        self.assertEqual(opener.call_count, 2)
        sleeper.assert_called_once_with(0.25)

    def test_scout_surfaces_busy_error_at_top_level(self) -> None:
        def busy_wikimedia(query, kind, limit, timeout, retries):
            raise RuntimeError("Wikimedia API error: cirrussearch-too-busy-error (search stayed busy after 4 attempts)")

        with mock.patch.dict(scout.RUNNERS, {"wikimedia": busy_wikimedia}, clear=True):
            payload = scout.scout("robots", "video", ["wikimedia"], 3, 5, 1)
        self.assertEqual(payload["results"], [])
        self.assertEqual(
            payload["errors"],
            [
                {
                    "source": "wikimedia",
                    "kind": "video",
                    "message": "Wikimedia API error: cirrussearch-too-busy-error (search stayed busy after 4 attempts)",
                }
            ],
        )


class StockLaneTests(unittest.TestCase):
    PEXELS_VIDEO_PAYLOAD = {
        "videos": [
            {
                "id": 12345,
                "url": "https://www.pexels.com/video/city-street-in-the-rain-12345/",
                "image": "https://images.pexels.com/videos/12345.jpg",
                "duration": 12,
                "width": 1920,
                "height": 1080,
                "user": {"name": "Alice"},
                "video_files": [
                    {
                        "link": "https://cdn.pexels.com/sd.mp4",
                        "width": 640,
                        "height": 360,
                        "file_type": "video/mp4",
                        "size": 100,
                    },
                    {
                        "link": "https://cdn.pexels.com/hd.mp4",
                        "width": 1920,
                        "height": 1080,
                        "file_type": "video/mp4",
                        "size": 500,
                    },
                ],
            }
        ]
    }
    PEXELS_PHOTO_PAYLOAD = {
        "photos": [
            {
                "id": 777,
                "url": "https://www.pexels.com/photo/rainy-street-777/",
                "photographer": "Bob",
                "width": 4000,
                "height": 3000,
                "alt": "Rainy street at night",
                "src": {
                    "original": "https://images.pexels.com/photos/777/original.jpg",
                    "large2x": "https://images.pexels.com/photos/777/large.jpg",
                    "medium": "https://images.pexels.com/photos/777/medium.jpg",
                },
            }
        ]
    }

    def test_pexels_video_and_photo_mapping_with_key_redaction(self) -> None:
        payloads = [self.PEXELS_VIDEO_PAYLOAD, self.PEXELS_PHOTO_PAYLOAD]
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "secret-pexels-key"}, clear=False):
            with mock.patch.object(scout, "get_json", side_effect=payloads) as getter:
                videos = scout.search_pexels("city street rain", "video", 3, 5, 0)
                photos = scout.search_pexels("city street rain", "image", 3, 5, 0)
        self.assertEqual(len(videos), 1)
        video = videos[0]
        self.assertEqual(video["source"], "pexels")
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["media_url"], "https://cdn.pexels.com/hd.mp4")
        self.assertEqual((video["width"], video["height"], video["duration"]), (1920, 1080, 12))
        self.assertEqual(video["author"], "Alice")
        self.assertEqual(video["license"], "Pexels License")
        self.assertEqual(video["license_tier"], "open")
        self.assertIn("city street in the rain", video["title"])
        self.assertEqual(photos[0]["media_url"], "https://images.pexels.com/photos/777/original.jpg")
        self.assertEqual(photos[0]["author"], "Bob")
        self.assertEqual(photos[0]["license_tier"], "open")
        first_call = getter.call_args_list[0]
        first_url = first_call.args[0]
        first_kwargs = first_call.kwargs
        self.assertIn("api.pexels.com/videos/search", first_url)
        self.assertEqual(first_kwargs["headers"], {"Authorization": "secret-pexels-key"})
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(first_url).query)
        self.assertEqual(query["query"], ["city street rain"])
        self.assertNotIn("secret-pexels-key", json.dumps(videos))
        self.assertNotIn("secret-pexels-key", first_url)

    def test_pexels_missing_key_is_clean_error(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                scout.search_pexels("rain", "video", 2, 5, 0)
        self.assertIn("PEXELS_API_KEY", str(ctx.exception))
        self.assertFalse(scout.stock_configured("pexels"))

    def test_pixabay_video_and_image_mapping(self) -> None:
        video_payload = {
            "hits": [
                {
                    "id": 42,
                    "pageURL": "https://pixabay.com/videos/id-42/",
                    "tags": "rain, city, street",
                    "duration": 9,
                    "user": "Carol",
                    "videos": {
                        "large": {
                            "url": "https://cdn.pixabay.com/video/42/large.mp4",
                            "width": 1920,
                            "height": 1080,
                            "size": 12345,
                        },
                        "medium": {"url": "https://cdn.pixabay.com/video/42/medium.mp4"},
                    },
                }
            ]
        }
        image_payload = {
            "hits": [
                {
                    "id": 43,
                    "pageURL": "https://pixabay.com/photos/id-43/",
                    "tags": "rain, window",
                    "user": "Dan",
                    "imageWidth": 3000,
                    "imageHeight": 2000,
                    "largeImageURL": "https://cdn.pixabay.com/photo/43/large.jpg",
                    "previewURL": "https://cdn.pixabay.com/photo/43/preview.jpg",
                }
            ]
        }
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "secret-pixabay"}, clear=False):
            with mock.patch.object(scout, "get_json", side_effect=[video_payload, image_payload]) as getter:
                videos = scout.search_pixabay("rain city", "video", 2, 5, 0)
                images = scout.search_pixabay("rain window", "image", 2, 5, 0)
        self.assertEqual(videos[0]["media_url"], "https://cdn.pixabay.com/video/42/large.mp4")
        self.assertEqual((videos[0]["width"], videos[0]["height"], videos[0]["duration"]), (1920, 1080, 9))
        self.assertEqual(videos[0]["license"], "Pixabay Content License")
        self.assertEqual(videos[0]["license_tier"], "open")
        self.assertEqual(images[0]["media_url"], "https://cdn.pixabay.com/photo/43/large.jpg")
        self.assertEqual((images[0]["width"], images[0]["height"]), (3000, 2000))
        url = getter.call_args_list[0][0][0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(query["q"], ["rain city"])
        self.assertEqual(query["per_page"], ["3"])
        self.assertEqual(query["key"], ["secret-pixabay"])

    def test_unsplash_photos_only_mapping(self) -> None:
        payload = {
            "results": [
                {
                    "id": "abc",
                    "width": 4000,
                    "height": 3000,
                    "alt_description": "wet street at night",
                    "urls": {
                        "raw": "https://images.unsplash.com/photo-abc?raw",
                        "regular": "https://images.unsplash.com/photo-abc?regular",
                        "small": "https://images.unsplash.com/photo-abc?small",
                    },
                    "links": {"html": "https://unsplash.com/photos/abc"},
                    "user": {"name": "Eve"},
                }
            ]
        }
        with mock.patch.dict(os.environ, {"UNSPLASH_ACCESS_KEY": "secret-unsplash"}, clear=False):
            with mock.patch.object(scout, "get_json", return_value=payload) as getter:
                self.assertEqual(scout.search_unsplash("rain", "video", 2, 5, 0), [])
                getter.assert_not_called()
                photos = scout.search_unsplash("rain", "image", 2, 5, 0)
        self.assertEqual(photos[0]["source"], "unsplash")
        self.assertEqual(photos[0]["media_url"], "https://images.unsplash.com/photo-abc?raw")
        self.assertEqual(photos[0]["license"], "Unsplash License")
        self.assertEqual(photos[0]["author"], "Eve")
        _url, kwargs = getter.call_args
        self.assertEqual(kwargs["headers"]["Authorization"], "Client-ID secret-unsplash")

    def test_dotenv_parser_and_project_env_loader(self) -> None:
        parsed = scout.parse_dotenv(
            "# comment\n"
            "\n"
            "PEXELS_API_KEY=plain-value\n"
            "export PIXABAY_API_KEY='quoted # value'\n"
            "UNSPLASH_ACCESS_KEY=\"double-quoted\" # trailing comment\n"
            "UNSPLASH_API_KEY=inline-comment # comment\n"
            "NOT_A_STOCK_KEY=ignored-value\n"
            "bad key=value\n"
            "NO_EQUALS\n"
        )
        self.assertEqual(parsed["PEXELS_API_KEY"], "plain-value")
        self.assertEqual(parsed["PIXABAY_API_KEY"], "quoted # value")
        self.assertEqual(parsed["UNSPLASH_ACCESS_KEY"], "double-quoted")
        self.assertEqual(parsed["UNSPLASH_API_KEY"], "inline-comment")
        self.assertEqual(parsed["NOT_A_STOCK_KEY"], "ignored-value")
        self.assertNotIn("bad key", parsed)
        self.assertNotIn("NO_EQUALS", parsed)

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "PEXELS_API_KEY=file-pexels\n"
                "PIXABAY_API_KEY=file-pixabay\n"
                "UNSPLASH_ACCESS_KEY=file-unsplash\n"
                "SOME_OTHER_VAR=do-not-import\n",
                encoding="utf-8",
            )
            environ = {"PEXELS_API_KEY": "env-pexels"}
            info = scout.load_project_env(env_file, environ=environ)
            self.assertTrue(info["exists"])
            self.assertEqual(sorted(info["loaded"]), ["PIXABAY_API_KEY", "UNSPLASH_ACCESS_KEY"])
            self.assertEqual(environ["PEXELS_API_KEY"], "env-pexels")
            self.assertEqual(environ["PIXABAY_API_KEY"], "file-pixabay")
            self.assertEqual(environ["UNSPLASH_ACCESS_KEY"], "file-unsplash")
            self.assertNotIn("SOME_OTHER_VAR", environ)
            # metadata never contains key values
            self.assertNotIn("file-pexels", json.dumps(info))
            self.assertNotIn("file-pixabay", json.dumps(info))

            missing = scout.load_project_env(Path(tmp) / "missing.env", environ={})
            self.assertFalse(missing["exists"])
            self.assertEqual(missing["loaded"], [])

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(scout.stock_api_key("pexels", env={}), None)
            self.assertTrue(scout.stock_guidance("rain", env={})["unconfigured"])
            guidance = scout.stock_guidance(
                "rain", env={"PEXELS_API_KEY": "key-value", "PIXABAY_API_KEY": "key-two"}
            )
            self.assertEqual(guidance["configured"], ["pexels", "pixabay"])
            self.assertNotIn("key-value", json.dumps(guidance))
            self.assertIn("doctor --check-stock", guidance["note"])

    def test_stock_guidance_prompt_and_scout_integration(self) -> None:
        guidance = scout.stock_guidance("rainy city street", env={})
        self.assertIn("lanes 2 and 4", guidance["note"])
        self.assertIn("cite the item page URL", guidance["prompt"])
        self.assertIn("Pexels License", guidance["prompt"])
        self.assertIn("search_urls", guidance["providers"]["pexels"])
        self.assertEqual(guidance["configured"], [])
        self.assertEqual(guidance["unconfigured"], list(scout.STOCK_SOURCES))

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(scout.parse_sources("stock"), list(scout.STOCK_SOURCES))
            payload = scout.scout("rainy city street", "video", ["pexels"], 2, 5, 0)
            markdown = scout.render_markdown(payload)
        self.assertEqual(payload["results"], [])
        self.assertEqual(payload["errors"][0]["source"], "pexels")
        self.assertIn("PEXELS_API_KEY", payload["errors"][0]["message"])
        self.assertIn("### Stock lane", markdown)
        self.assertIn("lanes 2 and 4", markdown)
        self.assertIn("cite the item page URL", markdown)
        self.assertTrue(markdown.rstrip().endswith("not clearances."))

        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}, clear=False), mock.patch.object(
            scout, "get_json", return_value=self.PEXELS_VIDEO_PAYLOAD
        ):
            self.assertEqual(scout.parse_sources("stock"), ["pexels"])
            payload = scout.scout("city street rain", "video", ["pexels"], 2, 5, 0)
            markdown = scout.render_markdown(payload)
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["results"][0]["source"], "pexels")
        self.assertEqual(payload["stock"]["configured"], ["pexels"])
        self.assertIn("### Pexels", markdown)
        self.assertIn("1920x1080", markdown)
        self.assertIn("open tier", markdown)


class OpenArchiveResolutionAndLicenceOrderTests(unittest.TestCase):
    def test_sd_archive_cc_by_cannot_outrank_hd_public_domain_originals(self) -> None:
        sd_reupload = scout.result(
            source="archive",
            kind="video",
            title="After theThe San Francisco Earthquake 1906",
            page_url="https://archive.org/details/afterthe",
            media_url="https://archive.org/download/afterthe/film.mp4",
            license="CC BY 3.0",
            license_url="https://creativecommons.org/licenses/by/3.0/",
            width=320,
            height=240,
            duration=129,
        )
        wikimedia_hd = scout.result(
            source="wikimedia",
            kind="video",
            title="San Francisco earthquake and fire, April 18, 1906.webm",
            page_url="https://commons.wikimedia.org/wiki/File:Fire.webm",
            media_url="https://upload.wikimedia.org/fire.webm",
            license="Public domain",
            width=1920,
            height=1080,
            duration=757,
        )
        archive_pdm_hd = scout.result(
            source="archive",
            kind="video",
            title="San Francisco earthquake and fire, April 18, 1906",
            page_url="https://archive.org/details/loc-film",
            media_url="https://archive.org/download/loc-film/film.mp4",
            license="Public domain. American film first published before 1926. Library of Congress catalog.",
            license_url="https://creativecommons.org/publicdomain/mark/1.0/",
            width=1440,
            height=1080,
            duration=759,
        )
        ranked = scout.rank_open_results(
            [sd_reupload, archive_pdm_hd, wikimedia_hd], "1906 San Francisco earthquake"
        )
        self.assertEqual(
            [item["page_url"] for item in ranked],
            [
                "https://commons.wikimedia.org/wiki/File:Fire.webm",
                "https://archive.org/details/loc-film",
                "https://archive.org/details/afterthe",
            ],
        )
        sd_evidence = scout.explain_open_result(sd_reupload, "1906 San Francisco earthquake")
        hd_evidence = scout.explain_open_result(wikimedia_hd, "1906 San Francisco earthquake")
        self.assertEqual(hd_evidence["license_tier"], "open")
        self.assertEqual(hd_evidence["license_subtier"], "public_domain")
        self.assertEqual(sd_evidence["license_subtier"], "cc_by")
        self.assertEqual(hd_evidence["resolution_tier"], "1080p")
        self.assertEqual(sd_evidence["resolution_tier"], "sd")
        self.assertGreater(sd_evidence["resolution_penalty"], 0.0)
        self.assertTrue(sd_evidence["archive_reupload"])
        self.assertIn("1920x1080 (1080p)", hd_evidence["reason"])
        self.assertIn("quality", hd_evidence["reason"])
        self.assertIn("low-resolution penalty", sd_evidence["reason"])
        # The Library of Congress film on Archive is treated as an original, not a reupload.
        pdm_evidence = scout.explain_open_result(archive_pdm_hd, "1906 San Francisco earthquake")
        self.assertTrue(pdm_evidence["original_source"])
        self.assertFalse(pdm_evidence["archive_reupload"])

    def test_licence_subtier_order_public_domain_over_cc_by_over_other_open(self) -> None:
        pd_item = scout.result(
            source="wikimedia", kind="video", title="1906 San Francisco earthquake",
            page_url="https://commons.example/pd", license="Public domain",
            width=1920, height=1080,
        )
        cc_item = scout.result(
            source="wikimedia", kind="video", title="1906 San Francisco earthquake",
            page_url="https://commons.example/cc", license="CC BY-SA 4.0",
            width=1920, height=1080,
        )
        stock_like = scout.result(
            source="wikimedia", kind="video", title="1906 San Francisco earthquake",
            page_url="https://commons.example/other", license="NASA media usage guidelines",
            width=1920, height=1080,
        )
        ranked = scout.rank_open_results(
            [stock_like, cc_item, pd_item], "1906 San Francisco earthquake"
        )
        self.assertEqual(
            [item["page_url"] for item in ranked],
            ["https://commons.example/pd", "https://commons.example/cc", "https://commons.example/other"],
        )
        self.assertEqual(scout._item_license_subtier(pd_item), "public_domain")
        self.assertEqual(scout._item_license_subtier(cc_item), "cc_by")
        self.assertEqual(scout._item_license_subtier(stock_like), "open_other")
        # license_tier values stay backward compatible.
        self.assertEqual([item["license_tier"] for item in ranked], ["open", "open", "open"])


if __name__ == "__main__":
    unittest.main()

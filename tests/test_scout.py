#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the keyless scout helpers (stdlib only, no network)."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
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
        ) as sleeper:
            self.assertEqual(
                scout.search_wikimedia('category:"Videos of cricket"', "video", 3, 5, 1), []
            )
        self.assertEqual(len(captured), 2)
        sleeper.assert_called_once_with(1.5)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(captured[0]).query)
        self.assertEqual(params["gsrsearch"], ['incategory:"Videos of cricket" filetype:video'])
        self.assertEqual(params["gsrnamespace"], ["6"])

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


if __name__ == "__main__":
    unittest.main()

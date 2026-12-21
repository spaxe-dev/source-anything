#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Source Anything toolkit (stdlib only, no network)."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import embed  # noqa: E402
import sa  # noqa: E402

SAMPLE_HTML = """<!doctype html>
<html>
<head>
  <title>Demo &amp; Match Page</title>
  <base href="https://media.example.org/watch/">
  <meta property="og:title" content="Demo &amp; Match Page">
  <meta property="og:video" content="/media/og-video.mp4?token=abc">
  <link rel="license" href="https://creativecommons.org/licenses/by/4.0/">
  <script type="application/ld+json">
  {"@context":"https://schema.org","@type":"VideoObject","name":"Demo",
   "contentUrl":"https://cdn.example.org/vod/primary.mp4",
   "embedUrl":"https://player.example.org/embed/123"}
  </script>
</head>
<body>
  <video controls><source src="clips/tag-clip.webm" type="video/webm"></video>
  <video src="clip2.mp4"></video>
  <iframe src="https://www.youtube.com/embed/abc123"></iframe>
  <iframe src="https://ads.example.net/frame"></iframe>
  <iframe src="/embed/local-player"></iframe>
  <iframe src="https://ad2.example.net/frame"></iframe>
  <iframe src="https://ad3.example.net/frame"></iframe>
  <iframe src="https://ad4.example.net/frame"></iframe>
  <script>
    var player = {"file": "https:\\/\\/cdn.example.org\\/stream\\/from-js.mp4?x=1\\u0026y=2"};
    var hls = {src: "https:\\/\\/cdn.example.org\\/live\\/master.m3u8"};
    var relative = {src: "/videos/relative-inline.webm"};
    var duplicate = {src: "https:\\/\\/cdn.example.org\\/vod\\/primary.mp4"};
  </script>
  <a href="/downloads/direct-link.mov">download</a>
</body>
</html>
"""


class EmbedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.result = embed.extract_embedded(SAMPLE_HTML, "https://media.example.org/watch/page")
        self.candidates = self.result["candidates"]
        self.urls = [item["url"] for item in self.candidates]
        self.by_url = {item["url"]: item for item in self.candidates}

    def test_title_and_license_link(self) -> None:
        self.assertEqual(self.result["title"], "Demo & Match Page")
        self.assertEqual(self.result["license_url"], "https://creativecommons.org/licenses/by/4.0/")

    def test_direct_candidates_order_and_resolution(self) -> None:
        directs = [item["url"] for item in self.candidates if item["kind"] == "direct"]
        self.assertEqual(
            directs,
            [
                "https://media.example.org/media/og-video.mp4?token=abc",
                "https://cdn.example.org/vod/primary.mp4",
                "https://media.example.org/watch/clip2.mp4",
                "https://media.example.org/watch/clips/tag-clip.webm",
                "https://cdn.example.org/stream/from-js.mp4?x=1&y=2",
                "https://media.example.org/videos/relative-inline.webm",
                "https://media.example.org/downloads/direct-link.mov",
            ],
        )

    def test_duplicate_is_collapsed_to_best_priority(self) -> None:
        self.assertEqual(self.urls.count("https://cdn.example.org/vod/primary.mp4"), 1)
        self.assertEqual(self.by_url["https://cdn.example.org/vod/primary.mp4"]["source"], "json-ld:contentUrl")

    def test_stream_and_iframes_order(self) -> None:
        streams = [item["url"] for item in self.candidates if item["kind"] == "stream"]
        self.assertEqual(streams, ["https://cdn.example.org/live/master.m3u8"])
        iframes = [item["url"] for item in self.candidates if item["kind"] == "iframe"]
        self.assertEqual(iframes[:2], ["https://player.example.org/embed/123", "https://www.youtube.com/embed/abc123"])
        # Unknown iframes are capped at three and always come after known players.
        unknowns = [url for url in iframes if not embed.is_known_player(url)]
        self.assertLessEqual(len(unknowns), 3)
        self.assertTrue(iframes[-1].startswith("https://ad2.example.net/"))

    def test_relative_and_protocol_relative_urls(self) -> None:
        html = (
            '<video src="//cdn.example.org/a.mp4"></video>'
            '<video src="b.webm"></video>'
            '<iframe src="//player.vimeo.com/video/123"></iframe>'
        )
        result = embed.extract_embedded(html, "https://example.org/path/page.html")
        urls = [item["url"] for item in result["candidates"]]
        self.assertIn("https://cdn.example.org/a.mp4", urls)
        self.assertIn("https://example.org/path/b.webm", urls)
        self.assertIn("https://player.vimeo.com/video/123", urls)

    def test_license_regex_fallback_and_none(self) -> None:
        html = '<html><body>Licensed under https://creativecommons.org/licenses/by-sa/4.0/.</body></html>'
        result = embed.extract_embedded(html, "https://example.org/")
        self.assertEqual(result["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        self.assertIsNone(embed.extract_embedded("<html><body>no media</body></html>", "https://example.org/")["license_url"])

    def test_no_media_returns_empty_candidates(self) -> None:
        result = embed.extract_embedded("<html><head><title>Empty</title></head><body>hi</body></html>", "https://example.org/")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["title"], "Empty")
        og_only = '<html><head><meta property="og:title" content="Open Graph title"></head><body></body></html>'
        self.assertEqual(embed.extract_embedded(og_only, "https://example.org/")["title"], "Open Graph title")

    def test_audio_sources_are_ignored(self) -> None:
        html = (
            '<video><source src="movie.mp4" type="video/mp4">'
            '<source src="movie.ogg" type="video/ogg"></video>'
        )
        urls = [item["url"] for item in embed.extract_embedded(html, "https://example.org/")["candidates"]]
        self.assertEqual(urls, ["https://example.org/movie.mp4"])

    def test_suspicious_inline_media_ignored_and_embed_preferred(self) -> None:
        html = (
            '<link rel="icon" href="/favicon.webm">'
            '<meta property="og:video" content="https://www.youtube.com/embed/abc">'
            '<iframe src="https://www.youtube.com/embed/abc"></iframe>'
            '<script>var f = "/favicon.webm"; var s = "https://cdn.example.org/site.webm";</script>'
        )
        result = embed.extract_embedded(html, "https://example.org/page")
        self.assertEqual(
            [(item["url"], item["kind"]) for item in result["candidates"]],
            [("https://www.youtube.com/embed/abc", "iframe")],
        )


class HelperTests(unittest.TestCase):
    def test_classify_media_url(self) -> None:
        self.assertEqual(embed.classify_media_url("https://x.test/a.mp4?x=1"), "direct")
        self.assertEqual(embed.classify_media_url("https://x.test/a.M3U8"), "stream")
        self.assertEqual(embed.classify_media_url("https://x.test/embed/abc"), "iframe")

    def test_known_player(self) -> None:
        self.assertTrue(embed.is_known_player("https://www.youtube.com/embed/abc"))
        self.assertTrue(embed.is_known_player("https://player.vimeo.com/video/1"))
        self.assertFalse(embed.is_known_player("https://random.example.net/embed/abc"))

    def test_resolve_angles(self) -> None:
        self.assertEqual(sa.resolve_angles("motorsport", None, False)[0], "motorsport")
        self.assertIn("onboard", sa.resolve_angles("motorsport", None, False)[1])
        name, angles = sa.resolve_angles("motorsport", "onboard, overtakes , onboard", False)
        self.assertEqual(name, "custom")
        self.assertEqual(angles, ["onboard", "overtakes"])
        self.assertEqual(sa.resolve_angles(None, None, True), ("generic", sa.PACKS["generic"]))
        self.assertEqual(sa.resolve_angles(None, None, False), (None, []))
        with self.assertRaises(ValueError):
            sa.resolve_angles("not-a-pack", None, False)
        with self.assertRaises(ValueError):
            sa.resolve_angles(None, " , ", True)

    def test_split_best_shots_subject(self) -> None:
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton's best shots"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton’s top moments"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton top highlights"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton"), ("Lewis Hamilton", False))
        self.assertEqual(sa.split_best_shots_subject("best shots"), ("best shots", False))

    def test_normalize_section(self) -> None:
        self.assertEqual(sa.normalize_section("00:04:25-00:04:43"), "00:04:25-00:04:43")
        self.assertEqual(sa.normalize_section("4:25–4:43"), "4:25-4:43")
        self.assertEqual(sa.normalize_section("265-283"), "265-283")
        self.assertIsNone(sa.normalize_section(None))
        for bad in ("00:04:25", "abc-def", "00:99-01:00", "1:2:3:4-1:2:3:5", "10-20-30"):
            with self.assertRaises(ValueError, msg=bad):
                sa.normalize_section(bad)

    def test_parse_find_sources(self) -> None:
        self.assertEqual(sa.parse_find_sources("all"), list(sa.ALL_FIND_SOURCES))
        self.assertEqual(sa.parse_find_sources(""), list(sa.ALL_FIND_SOURCES))
        self.assertEqual(sa.parse_find_sources("commons,ia,yt"), ["youtube", "wikimedia", "archive"])
        self.assertEqual(sa.parse_find_sources("nasa,openverse"), ["openverse", "nasa"])
        with self.assertRaises(argparse.ArgumentTypeError):
            sa.parse_find_sources("bogus")

    def test_ranking_prefers_matching_title_and_dedupes(self) -> None:
        entries = [
            {"id": "a", "title": "Random unrelated video", "views": 100000, "duration": 300, "url": "u-a"},
            {"id": "b", "title": "Lewis Hamilton onboard pole lap", "views": 1000, "duration": 300, "url": "u-b"},
            {"id": "c", "title": "Lewis Hamilton interview", "views": 2000, "duration": 600, "url": "u-c"},
        ]
        scored_b = sa.score_candidate(entries[1], "Lewis Hamilton", "onboard")
        scored_a = sa.score_candidate(entries[0], "Lewis Hamilton", "onboard")
        self.assertGreater(scored_b, scored_a)
        seen: set[str] = set()
        picked = sa.rank_candidates(entries, "Lewis Hamilton", "onboard", 2, seen)
        self.assertEqual([item["id"] for item in picked], ["b", "c"])
        self.assertIn("b", seen)
        picked_again = sa.rank_candidates(entries, "Lewis Hamilton", "onboard", 2, seen)
        self.assertEqual([item["id"] for item in picked_again], ["a"])

    def test_path_from_ytdlp_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            file_path = out_dir / "clip [id].mp4"
            file_path.write_bytes(b"x")
            stdout = "[youtube] extracting\n" + str(file_path) + "\n"
            self.assertEqual(sa._path_from_ytdlp_stdout(stdout, out_dir), file_path.resolve())
            self.assertIsNone(sa._path_from_ytdlp_stdout("no path here\n", out_dir))

    def test_slugify(self) -> None:
        self.assertEqual(sa.slugify("Lewis Hamilton's best shots!"), "lewis-hamilton-s-best-shots")
        self.assertEqual(sa.slugify("  "), "media")

    def test_filter_open_results(self) -> None:
        results = [
            {"title": "Lewis Hamilton wins at Silverstone"},
            {"title": "Turboprop model in a wind tunnel"},
            {"title": "Hamilton and Mercedes"},
            {"title": "Chic Chicas footage, 1959.mpg"},
        ]
        kept = sa._filter_open_results(results, "Lewis Hamilton")
        self.assertEqual([item["title"] for item in kept], ["Lewis Hamilton wins at Silverstone"])
        cup = [
            {"title": "Cricket World Cup final highlights"},
            {"title": "World Cup cricket 2023"},
            {"title": "Cricket highlights"},
        ]
        self.assertEqual(len(sa._filter_open_results(cup, "cricket world cup final")), 2)

    def test_direct_download_detection_includes_images(self) -> None:
        self.assertTrue(sa._looks_direct("https://example.org/photo.jpg"))
        self.assertTrue(sa._looks_direct("https://example.org/clip.mp4?token=1"))
        self.assertFalse(sa._looks_direct("https://example.org/article"))
        self.assertIn("image/jpeg", sa.CONTENT_TYPE_EXT)


class OpenResolverTests(unittest.TestCase):
    def test_pick_nasa_file_prefers_large_rendition(self) -> None:
        manifest = {
            "collection": {
                "items": [
                    {"href": "https://images-assets.nasa.gov/video/X/X~orig.mp4"},
                    {"href": "https://images-assets.nasa.gov/video/X/X~large.mp4"},
                    {"href": "https://images-assets.nasa.gov/video/X/X~medium.mp4"},
                    {"href": "https://images-assets.nasa.gov/video/X/X~thumb.jpg"},
                ]
            }
        }
        with mock.patch.object(sa.scout, "get_json", return_value=manifest):
            self.assertEqual(
                sa._pick_nasa_file("https://images-api.nasa.gov/asset/X", "video"),
                "https://images-assets.nasa.gov/video/X/X~large.mp4",
            )
        image_manifest = {
            "collection": {
                "items": [
                    {"href": "https://images-assets.nasa.gov/image/Y/Y~orig.jpg"},
                    {"href": "https://images-assets.nasa.gov/image/Y/Y~large.jpg"},
                    {"href": "https://images-assets.nasa.gov/image/Y/Y~thumb.jpg"},
                ]
            }
        }
        with mock.patch.object(sa.scout, "get_json", return_value=image_manifest):
            self.assertEqual(
                sa._pick_nasa_file("https://images-api.nasa.gov/asset/Y", "image"),
                "https://images-assets.nasa.gov/image/Y/Y~large.jpg",
            )

    def test_pick_archive_video_prefers_small_derivative(self) -> None:
        metadata = {
            "files": [
                {"name": "film_512kb.mp4", "format": "512Kb MPEG4"},
                {"name": "film.mp4", "format": "MPEG4"},
                {"name": "film.ogv", "format": "Ogg Video"},
                {"name": "film.info.json", "format": "Metadata"},
            ]
        }
        with mock.patch.object(sa.scout, "get_json", return_value=metadata):
            url = sa._pick_archive_video("sample_item")
        self.assertEqual(url, "https://archive.org/download/sample_item/film_512kb.mp4")

    def test_resolve_open_media_url_rejects_unresolvable(self) -> None:
        with self.assertRaises(RuntimeError):
            sa.resolve_open_media_url({"source": "openverse", "kind": "image", "media_url": None})
        with self.assertRaises(RuntimeError):
            sa.resolve_open_media_url({"source": "archive", "kind": "image", "media_url": None, "page_url": "https://archive.org/details/x"})


class ManifestTests(unittest.TestCase):
    def test_write_manifest_appends_and_writes_credits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "footage"
            first = {
                "file": "a.mp4",
                "source_url": "https://example.org/a",
                "direct_url": "https://cdn.example.org/a.mp4",
                "title": "First clip",
                "publisher": "Example",
                "creator": "Example",
                "license": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "downloaded_at": "2026-12-21T00:00:00Z",
                "method": "yt-dlp",
                "bytes": 123,
                "angle": "onboard",
            }
            manifest_path, credits_path = sa.write_manifest(out_dir, [first])
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["assets"]), 1)
            self.assertIn("disclaimer", data)
            self.assertIn("not legal clearance", data["disclaimer"])
            credits = credits_path.read_text(encoding="utf-8")
            self.assertIn("a.mp4", credits)
            self.assertIn("CC BY 4.0", credits)
            self.assertIn("onboard", credits)

            second = dict(first, file="b.mp4", title="Second clip")
            sa.write_manifest(out_dir, [second])
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual([asset["file"] for asset in data["assets"]], ["a.mp4", "b.mp4"])
            credits = credits_path.read_text(encoding="utf-8")
            self.assertIn("Second clip", credits)
            self.assertIn("First clip", credits)

    def test_write_manifest_recovers_from_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "sources.json").write_text("{broken", encoding="utf-8")
            manifest_path, _ = sa.write_manifest(
                out_dir,
                [{"file": "x.mp4", "title": "X", "license": sa.NO_LICENSE, "downloaded_at": "now", "method": "direct"}],
            )
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["assets"]), 1)
            self.assertTrue((out_dir / "sources.json.bak").exists())


if __name__ == "__main__":
    unittest.main()

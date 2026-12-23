#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Source Anything toolkit (stdlib only, no network)."""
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
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

    def test_spaces_are_encoded_and_script_license_is_ignored(self) -> None:
        html = (
            '<script>var t = "https://creativecommons.org/licenses/by/4.0/";</script>'
            '<video src="https://cdn.example.org/my video.mp4"></video>'
        )
        result = embed.extract_embedded(html, "https://example.org/")
        self.assertIsNone(result["license_url"])
        self.assertIn("https://cdn.example.org/my%20video.mp4", [c["url"] for c in result["candidates"]])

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
        broll_name, broll_angles = sa.resolve_angles("broll", None, False)
        self.assertEqual(broll_name, "broll")
        self.assertEqual(broll_angles, sa.PACKS["broll"])
        for angle in ("city street", "rain", "neon", "crowd", "hands"):
            self.assertIn(angle, broll_angles)
        with self.assertRaises(ValueError):
            sa.resolve_angles("not-a-pack", None, False)
        with self.assertRaises(ValueError):
            sa.resolve_angles(None, " , ", True)

    def test_pack_broll_parser_and_generic_intent(self) -> None:
        parser = sa.build_parser()
        args = parser.parse_args(["find", "city street at night", "--pack", "broll"])
        self.assertEqual(args.pack, "broll")
        self.assertIsNone(args.min_confidence)
        intent = sa.verify.parse_intent("city street at night", "rain", pack="broll")
        self.assertEqual(intent.kind, "generic")
        self.assertEqual(intent.subject_tokens, ["city", "street", "night"])
        self.assertEqual(intent.duration.label, "shots")

    def test_split_best_shots_subject(self) -> None:
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton's best shots"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton’s top moments"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton top highlights"), ("Lewis Hamilton", True))
        self.assertEqual(sa.split_best_shots_subject("Lewis Hamilton"), ("Lewis Hamilton", False))
        self.assertEqual(sa.split_best_shots_subject("best shots"), ("best shots", False))

    def test_group_research_errors_preserves_existing_research_prefix(self) -> None:
        grouped = sa._group_research_errors([
            {
                "source": "research:robots:marvel.com",
                "message": "https://www.marvel.com/robots.txt: HTTP 403 access blocked; not bypassed",
            },
            {
                "source": "research:inspect:marvel.com",
                "message": "https://www.marvel.com/a: HTTP 403 access blocked; not bypassed",
            },
            {
                "source": "inspect",
                "message": "https://example.test/a: no media found",
            },
            {
                "source": "wikidata",
                "message": "lookup timed out",
            },
        ])
        sources = [item["source"] for item in grouped]
        self.assertEqual(
            sources,
            ["research:robots:marvel.com", "research:inspect:marvel.com", "research:inspect", "research:wikidata"],
        )
        self.assertNotIn("research:research:", json.dumps(grouped))
        self.assertEqual(grouped[0]["source"], "research:robots:marvel.com")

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

    def test_validate_media_response_rejects_html_and_text(self) -> None:
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa._validate_media_response(b"<!doctype html><html>error</html>", "text/plain")
        self.assertTrue(ctx.exception.fallback)
        with self.assertRaises(sa.DirectDownloadError):
            sa._validate_media_response(b"<html>oops</html>", "application/octet-stream")
        with self.assertRaises(sa.DirectDownloadError):
            sa._validate_media_response(b'{"error": "nope"}', "application/octet-stream")
        with self.assertRaises(sa.DirectDownloadError):
            sa._validate_media_response(b'{"error": "nope"}', "video/mp4")
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa._validate_media_response(b"", "video/mp4")
        self.assertFalse(ctx.exception.fallback)
        # Real media headers and SVG pass.
        sa._validate_media_response(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40, "video/mp4")
        sa._validate_media_response(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "image/svg+xml")

    def test_ytdlp_output_template_escapes_percent_and_tags_sections(self) -> None:
        escaped = sa._ytdlp_output_template(Path("/tmp/100%(x) done"), None)
        self.assertIn("100%%(x) done", escaped)
        self.assertNotIn("100%(x) done", escaped)
        tagged = sa._ytdlp_output_template(Path("/tmp/out"), "00:04:25-00:04:43")
        self.assertIn("[00.04.25-00.04.43]", tagged)

    def test_download_direct_rejects_non_http_schemes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "local.mp4"
            local.write_bytes(b"not really media")
            with self.assertRaises(sa.DirectDownloadError) as ctx:
                sa.download_direct(local.as_uri(), Path(tmp) / "out")
            self.assertFalse(ctx.exception.fallback)
            self.assertFalse((Path(tmp) / "out").exists())

    def test_ytdlp_env_override_is_strict(self) -> None:
        def fake_which(name: str):
            return "/usr/bin/yt-dlp" if name == "yt-dlp" else None

        env = dict(os.environ)
        env["YT_DLP"] = "/no/such/yt-dlp"
        env.pop("SOURCE_ANYTHING_YTDLP", None)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            sa.shutil, "which", side_effect=fake_which
        ), mock.patch.object(sa, "install_ytdlp") as installer, contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(sa.find_ytdlp(allow_install=True))
            installer.assert_not_called()

    def test_enrich_page_license(self) -> None:
        entry = {"license": sa.NO_LICENSE, "license_url": None, "extractor": "HTML5MediaEmbed"}
        license_url = "https://creativecommons.org/licenses/by/4.0/"
        with mock.patch.object(sa.embed, "fetch_html", return_value=("https://example.org/page", "<html>")), mock.patch.object(
            sa.embed, "extract_embedded", return_value={"license_url": license_url}
        ):
            sa._enrich_page_license(entry, "https://example.org/page")
        self.assertEqual(entry["license_url"], license_url)
        self.assertEqual(entry["license"], sa.DETECTED_LICENSE)
        self.assertEqual(entry["license_checked_on"], "https://example.org/page")

        platform_entry = {"license": sa.NO_LICENSE, "license_url": None, "extractor": "Youtube"}
        with mock.patch.object(
            sa.embed, "fetch_html", return_value=("https://www.youtube.com/watch?v=x", "<html></html>")
        ) as fetch:
            sa._enrich_page_license(platform_entry, "https://www.youtube.com/watch?v=x")
            fetch.assert_called_once()
        self.assertIsNone(platform_entry["license_url"])

    def test_render_find_markdown_without_youtube(self) -> None:
        payload = {
            "subject": "Lewis Hamilton",
            "pack": None,
            "youtube_searched": False,
            "open_searched": True,
            "angles": [{"name": "general", "query": "Lewis Hamilton", "candidates": []}],
            "open": {"results": [], "errors": []},
            "errors": [{"source": "open:wikimedia/image", "message": "search busy"}],
            "downloads": [],
            "download_errors": [],
        }
        text = sa.render_find_markdown(payload)
        self.assertNotIn("Found **0** YouTube", text)
        self.assertNotIn("Top results (0)", text)
        self.assertIn("open:wikimedia/image: search busy", text)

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
        with self.assertRaises(RuntimeError):
            sa.resolve_open_media_url(
                {"source": "openverse", "kind": "image", "media_url": "file:///etc/passwd"}
            )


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

    def test_write_manifest_preserves_custom_top_level_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "sources.json").write_text(
                json.dumps({"project": "My Film", "client": "Acme", "assets": []}), encoding="utf-8"
            )
            manifest_path, _ = sa.write_manifest(
                out_dir,
                [{"file": "a.mp4", "title": "A", "license": sa.NO_LICENSE, "downloaded_at": "now", "method": "direct"}],
            )
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data["project"], "My Film")
            self.assertEqual(data["client"], "Acme")
            self.assertEqual(len(data["assets"]), 1)
            self.assertIn("not", data["disclaimer"])

    def test_write_manifest_backs_up_nonconforming_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            original = json.dumps({"custom": ["keep", "me"]})
            (out_dir / "sources.json").write_text(original, encoding="utf-8")
            manifest_path, _ = sa.write_manifest(
                out_dir,
                [{"file": "x.mp4", "title": "X", "license": sa.NO_LICENSE, "downloaded_at": "now", "method": "direct"}],
            )
            backup = out_dir / "sources.json.bak"
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_text(encoding="utf-8"), original)
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["assets"]), 1)
            self.assertEqual(data["project"], out_dir.name)


class LocalDownloadTests(unittest.TestCase):
    """Exercise urllib downloads and fallbacks against a local HTTP server."""

    @classmethod
    def setUpClass(cls) -> None:
        clip = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200
        big = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1_300_000
        routes = {
            "/clip.mp4": (200, "video/mp4", clip),
            "/page.mp4": (200, "text/html", b"<!doctype html><html>error</html>"),
            "/fake2.mp4": (200, "application/octet-stream", b"<!doctype html><html>error</html>"),
            "/text.mp4": (200, "text/plain", b"an error happened"),
            "/big.mp4": (200, "video/mp4", big),
            "/endpoint": (200, "video/mp4", clip),
            "/missing.mp4": (404, "text/plain", b"nope"),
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
                    pass  # client stopped early (for example after hitting --max-mb)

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
        self.out = Path(self._tmp.name) / "out"
        self._probe = mock.patch.object(sa, "_probe_duration", return_value=None)
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def test_download_open_result_promotes_commons_extmetadata_and_cleans_title_creator(self) -> None:
        page_url = "https://commons.wikimedia.org/wiki/File:San_Francisco_Earthquake_aftermath,_1906.ogv"
        parsed = sa.licensing.parse_commons_extmetadata(
            {
                "LicenseShortName": {"value": "Public Domain"},
                "UsageTerms": {"value": "Creative Commons Public Domain Dedication"},
                "Copyrighted": {"value": "True"},
                "Artist": {"value": "https://archive.org/movies/details-db.php?collection=prelinger&collectionid=20191"},
                "Credit": {"value": "This file is from the Prelinger Archives , which released it explicitly into the public domain, using the Creative Commons Public Domain Dedication . To the uploader: Please provide as parameter the…"},
            },
            page_url=page_url,
            page_title="File:San Francisco Earthquake aftermath, 1906.ogv",
        )
        context = {
            "kind": "commons",
            "page_url": page_url,
            "page_title": "File:San Francisco Earthquake aftermath, 1906.ogv",
            "publisher": "Wikimedia Commons",
            "creator": parsed["creator"],
            "signals": [parsed["signal"]],
            "primary": parsed["signal"],
            "license_url": None,
            "error": None,
            "parsed": parsed,
        }
        result = {
            "source": "wikimedia",
            "kind": "video",
            "title": "File:San Francisco Earthquake aftermath, 1906",
            "page_url": page_url,
            "media_url": self.base + "/clip.mp4",
            "author": "https://archive.org/movies/details-db.php?collection=prelinger&collectionid=20191",
            "license": "Public domain",
            "provider": "Wikimedia Commons",
            "width": 640,
            "height": 368,
            "duration": 10,
        }
        with mock.patch.object(sa, "_fetch_source_page_context", return_value=context) as fetch_ctx:
            record = sa.download_open_result(result, self.out)
        self.assertEqual(fetch_ctx.call_args.args[0], page_url)
        entry = record["entry"]
        self.assertEqual(entry["title"], "San Francisco Earthquake aftermath, 1906")
        self.assertFalse(str(entry["title"]).lower().startswith("file:"))
        self.assertEqual(
            sa._readable_media_title(
                "File:San Francisco Earthquake aftermath, 1906.ogv",
                "https://commons.wikimedia.org/wiki/File:San_Francisco_Earthquake_aftermath,_1906.ogv",
            ),
            "San Francisco Earthquake aftermath, 1906",
        )
        self.assertEqual(entry["creator"], "Prelinger Archives")
        self.assertEqual(entry["publisher"], "Wikimedia Commons")
        self.assertEqual(entry["origin_page"], page_url)
        self.assertEqual(entry["license_source"], "wikimedia:extmetadata")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "high")
        self.assertEqual(entry["license_rights_basis"], "underlying-work")
        self.assertIn("Wikimedia Commons page", entry["license"])
        self.assertIn("Also recorded (secondary):", entry["license"])
        sources = [(signal.get("source"), signal.get("scope")) for signal in entry["license_signals"]]
        self.assertIn(("wikimedia:extmetadata", "page-level"), sources)
        self.assertIn(("open-source:wikimedia", "media-level"), sources)
        manifest_path, credits_path = sa.write_manifest(self.out, [entry])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["assets"][0]["license_source"], "wikimedia:extmetadata")
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("Prelinger Archives", credits)
        self.assertIn("wikimedia:extmetadata", credits)
        self.assertIn("Also recorded (secondary signal)", credits)

    def test_download_direct_media_ok(self) -> None:
        record = sa.download_direct(self.base + "/clip.mp4", self.out)
        self.assertTrue(Path(record["path"]).exists())
        self.assertTrue(record["entry"]["file"].endswith(".mp4"))
        self.assertEqual(record["entry"]["method"], "direct")
        self.assertEqual(record["entry"]["source_url"], self.base + "/clip.mp4")

    def test_download_direct_rejects_error_bodies(self) -> None:
        for path in ("/page.mp4", "/fake2.mp4", "/text.mp4"):
            with self.subTest(path=path):
                with self.assertRaises(sa.DirectDownloadError) as ctx:
                    sa.download_direct(self.base + path, self.out)
                self.assertTrue(ctx.exception.fallback)
        if self.out.exists():
            self.assertEqual([p.name for p in self.out.iterdir() if p.is_file()], [])

    def test_download_direct_404_is_not_a_fallback(self) -> None:
        with self.assertRaises(sa.DirectDownloadError) as ctx:
            sa.download_direct(self.base + "/missing.mp4", self.out)
        self.assertFalse(ctx.exception.fallback)
        self.assertEqual(ctx.exception.status, 404)

    def test_download_any_respects_max_mb_without_ytdlp_fallback(self) -> None:
        with mock.patch.object(sa, "find_ytdlp") as finder:
            with self.assertRaises(RuntimeError):
                sa.download_any(self.base + "/big.mp4", self.out, max_mb=1, allow_install=True)
            finder.assert_not_called()
        if self.out.exists():
            self.assertEqual([p.name for p in self.out.iterdir() if not p.name.endswith(".part")], [])

    def test_download_any_extensionless_media_in_pure_python(self) -> None:
        with mock.patch.object(sa, "find_ytdlp", return_value=None):
            records = sa.download_any(self.base + "/endpoint", self.out, allow_install=False)
        self.assertEqual(len(records), 1)
        self.assertTrue(Path(records[0]["path"]).exists())
        self.assertEqual(records[0]["entry"]["method"], "direct")

    def test_download_embedded_mode_handles_extensionless_media(self) -> None:
        records = sa.download_any(self.base + "/endpoint", self.out, embedded=True, allow_install=False)
        self.assertEqual(len(records), 1)
        self.assertTrue(Path(records[0]["path"]).exists())

    def test_download_open_result_unknown_licence_is_not_refused(self) -> None:
        result = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Unknown licence clip",
            "page_url": self.base + "/",
            "media_url": self.base + "/clip.mp4",
            "license": "unknown — check the source page",
            "license_url": None,
            "provider": "Wikimedia Commons",
        }
        record = sa.download_open_result(result, self.out)
        self.assertTrue(Path(record["path"]).exists())
        self.assertEqual(record["entry"]["method"], "open-direct")
        self.assertEqual(record["entry"]["open_source"], "wikimedia")
        self.assertEqual(record["entry"]["license"], "unknown — check the source page")

    def test_run_find_merges_open_errors(self) -> None:
        fake_open = {
            "query": "Lewis Hamilton",
            "kind": "image",
            "results": [],
            "errors": [{"source": "wikimedia", "kind": "image", "message": "search busy"}],
        }
        with mock.patch.object(sa.scout, "scout", return_value=dict(fake_open)):
            payload = sa.run_find("Lewis Hamilton", sources=["wikimedia", "nasa"], kind="image", allow_install=False)
        self.assertFalse(payload["youtube_searched"])
        self.assertTrue(payload["open_searched"])
        self.assertIn(
            {"source": "open:wikimedia/image", "message": "search busy"},
            payload["errors"],
        )
        text = sa.render_find_markdown(payload)
        self.assertNotIn("Found **0** YouTube", text)
        self.assertIn("open:wikimedia/image: search busy", text)

    def test_cmd_download_manifest_failure_is_reported_cleanly(self) -> None:
        target = Path(self._tmp.name) / "downloads"
        args = argparse.Namespace(
            out=str(target),
            urls=["https://example.test/x"],
            embedded=False,
            section=None,
            max_height=360,
            max_mb=0,
            limit=1,
            no_install=True,
            json=True,
        )
        fake_record = {
            "entry": {
                "file": "x.mp4",
                "title": "X",
                "license": sa.NO_LICENSE,
                "method": "yt-dlp",
                "source_url": "https://example.test/x",
                "downloaded_at": "now",
            },
            "path": str(target / "x.mp4"),
        }
        stdout = io.StringIO()
        with mock.patch.object(sa, "download_any", return_value=[fake_record]), mock.patch.object(
            sa, "write_manifest", side_effect=OSError("disk full")
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            return_code = sa.cmd_download(args)
        self.assertEqual(return_code, 1)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(len(payload["downloads"]), 1)
        self.assertTrue(any("disk full" in error.get("message", "") for error in payload["errors"]))


FAKE_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if "--version" in sys.argv:
    print("fake-yt-dlp 1.0"); sys.exit(0)
mode = os.environ.get("FAKE_YTDLP_MODE", "success")
tmpl = sys.argv[sys.argv.index("-o") + 1]
out = Path(tmpl.split("%(title", 1)[0])
out.mkdir(parents=True, exist_ok=True)
info = {"title": "Fake Clip", "license": "Creative Commons Attribution license (reuse allowed)",
        "uploader": "Tester", "channel": "Tester Channel", "id": "abc123", "duration": 12.5,
        "extractor_key": "Youtube", "webpage_url": "https://example.test/watch?v=abc123"}
if mode == "partial":
    (out / "Fake Clip [abc123].f605.mp4").write_bytes(b"\x00" * 200000)
    (out / "Fake Clip [abc123].info.json").write_text(json.dumps(info), encoding="utf-8")
    sys.exit(0)
final = out / "Fake Clip [abc123].mp4"
final.write_bytes(b"\x00" * (1500000 if mode == "big" else 100))
final.with_suffix(".info.json").write_text(json.dumps(info), encoding="utf-8")
print(str(final))
'''


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class YtdlpWrapperTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.out = self.root / "out"
        self.fake = self.root / "fake-yt-dlp"
        self.fake.write_text(FAKE_YTDLP, encoding="utf-8")
        self.fake.chmod(0o755)
        self._probe = mock.patch.object(sa, "_probe_duration", return_value=None)
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def _download(self, mode: str, max_mb: int = 1) -> dict:
        with mock.patch.dict(os.environ, {"FAKE_YTDLP_MODE": mode}):
            return sa.download_via_ytdlp(
                "https://example.test/watch?v=abc123",
                self.out,
                ytdlp=str(self.fake),
                max_mb=max_mb,
                allow_install=False,
            )

    def test_success_reads_info_json_then_removes_it(self) -> None:
        record = self._download("success", max_mb=1)
        self.assertEqual(Path(record["path"]).name, "Fake Clip [abc123].mp4")
        self.assertEqual(record["entry"]["title"], "Fake Clip")
        self.assertEqual(record["entry"]["publisher"], "Tester Channel")
        self.assertIn("Creative Commons Attribution", record["entry"]["license"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["Fake Clip [abc123].mp4"])

    def test_partial_output_from_cap_is_cleaned_up(self) -> None:
        with self.assertRaises(sa.DownloadLimitError):
            self._download("partial", max_mb=1)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_oversized_final_file_is_deleted(self) -> None:
        with self.assertRaises(sa.DownloadLimitError):
            self._download("big", max_mb=1)
        self.assertEqual(list(self.out.iterdir()), [])


class OpenSelectionTests(unittest.TestCase):
    def test_filter_prefers_known_open_licence_and_higher_quality(self) -> None:
        archive_unknown = {
            "source": "archive",
            "kind": "video",
            "title": "Apollo 11 lunar landing",
            "page_url": "https://archive.org/details/unknown",
            "media_url": "https://archive.org/download/unknown/u.mp4",
            "license": "unknown — check the item page",
            "width": 1920,
            "height": 1080,
        }
        wikimedia_pd = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Apollo 11 lunar landing",
            "page_url": "https://commons.wikimedia.org/wiki/File:Apollo.webm",
            "media_url": "https://upload.wikimedia.org/apollo.webm",
            "license": "Public domain",
            "width": 640,
            "height": 480,
        }
        cc_low = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Apollo 11 lunar landing",
            "page_url": "https://commons.wikimedia.org/wiki/File:Low.webm",
            "media_url": "https://upload.wikimedia.org/low.webm",
            "license": "CC BY-SA 4.0",
            "width": 640,
            "height": 360,
        }
        cc_high = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Apollo 11 lunar landing",
            "page_url": "https://commons.wikimedia.org/wiki/File:High.webm",
            "media_url": "https://upload.wikimedia.org/high.webm",
            "license": "CC BY-SA 4.0",
            "width": 1920,
            "height": 1080,
        }
        filtered = sa._filter_open_results(
            [archive_unknown, cc_low, wikimedia_pd, cc_high], "Apollo 11 lunar landing"
        )
        self.assertEqual(filtered[-1]["page_url"], "https://archive.org/details/unknown")
        urls = [item["page_url"] for item in filtered]
        self.assertLess(urls.index(cc_high["page_url"]), urls.index(cc_low["page_url"]))

    def test_filter_applies_proximity_noise_gate(self) -> None:
        noisy = {
            "source": "archive",
            "kind": "video",
            "title": "Apollo project history 11 old facts Apollo program moon archive clips landing",
            "page_url": "https://archive.org/details/noisy",
            "media_url": "https://archive.org/download/noisy/n.mp4",
            "license": "unknown",
        }
        concise = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Apollo 11 moon landing anniversary",
            "page_url": "https://commons.wikimedia.org/wiki/File:Concise.webm",
            "media_url": "https://upload.wikimedia.org/concise.webm",
            "license": "Public domain",
        }
        # Partial titles (missing a query token) still pass on coverage alone.
        partial = {
            "source": "wikimedia",
            "kind": "video",
            "title": "Apollo 11 moon",
            "page_url": "https://commons.wikimedia.org/wiki/File:Partial.webm",
            "media_url": "https://upload.wikimedia.org/partial.webm",
            "license": "Public domain",
        }
        kept = sa._filter_open_results([noisy, partial, concise], "Apollo 11 moon landing")
        self.assertIn(concise, kept)
        self.assertIn(partial, kept)
        self.assertNotIn(noisy, kept)

    def test_filter_preserves_stock_results_without_title_gate(self) -> None:
        stock = [
            {
                "source": "pexels",
                "kind": "video",
                "title": "Pexels video 12345",
                "license": "Pexels License",
                "license_tier": "open",
                "media_url": "https://cdn.pexels.com/hd.mp4",
                "width": 1920,
                "height": 1080,
            }
        ]
        self.assertEqual(sa._filter_open_results(stock, "rainy city street at night"), stock)

    def test_annotate_open_results_marks_usability_and_reason(self) -> None:
        items = [
            {
                "source": "wikimedia",
                "kind": "video",
                "title": "Apollo 11 launch",
                "media_url": "https://upload.wikimedia.org/launch.webm",
                "license": "Public domain",
                "width": 1280,
                "height": 720,
            },
            {
                "source": "openverse",
                "kind": "image",
                "title": "Apollo 11 launch",
                "media_url": None,
                "license": "CC BY 4.0",
            },
            {
                "source": "nasa",
                "kind": "video",
                "title": "Apollo 11 launch",
                "page_url": "https://images.nasa.gov/details/apollo",
                "assets_url": "https://images-api.nasa.gov/asset/apollo",
                "license": "NASA media usage guidelines",
            },
        ]
        annotated = sa._annotate_open_results(items, "Apollo 11 launch")
        self.assertTrue(annotated[0]["downloadable"])
        self.assertFalse(annotated[1]["downloadable"])
        self.assertTrue(annotated[2]["downloadable"])
        self.assertIn("open licence", annotated[0]["rank_reason"])
        self.assertIn("1280x720", annotated[0]["rank_reason"])
        self.assertIn("licence", annotated[1]["rank_reason"])

    def test_run_find_download_open_prefers_open_licence_and_reports_pick_reason(self) -> None:
        open_result = {
            "query": "Apollo 11",
            "kind": "video",
            "results": [
                {
                    "source": "archive",
                    "kind": "video",
                    "title": "Apollo 11",
                    "page_url": "https://archive.org/details/unknown",
                    "media_url": "https://archive.org/download/unknown/u.mp4",
                    "license": "unknown — check the item page",
                    "width": 1920,
                    "height": 1080,
                },
                {
                    "source": "wikimedia",
                    "kind": "video",
                    "title": "Apollo 11 lunar landing",
                    "page_url": "https://commons.wikimedia.org/wiki/File:Apollo.webm",
                    "media_url": "https://upload.wikimedia.org/apollo.webm",
                    "license": "Public domain",
                    "width": 1280,
                    "height": 720,
                    "duration": 42,
                },
            ],
            "errors": [],
        }
        calls = []

        def fake_download_open(result, out_dir, **kwargs):
            calls.append((result, kwargs))
            target = Path(out_dir) / "apollo.webm"
            entry = {
                "file": target.name,
                "source_url": result.get("page_url"),
                "direct_url": result.get("media_url"),
                "title": result.get("title"),
                "publisher": result.get("provider") or result.get("source"),
                "creator": result.get("author"),
                "license": result.get("license"),
                "license_url": result.get("license_url"),
                "rights_note": sa.RIGHTS_NOTE,
                "section": None,
                "method": "open-direct",
                "downloaded_at": "2026-12-21T00:00:00Z",
                "bytes": 10,
                "open_pick_reason": kwargs.get("pick_reason"),
            }
            return {"entry": entry, "path": str(target)}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sa.scout, "scout", return_value=open_result), mock.patch.object(
                sa, "download_open_result", side_effect=fake_download_open
            ):
                payload = sa.run_find(
                    "Apollo 11",
                    sources=["wikimedia", "archive"],
                    kind="video",
                    download_open_n=1,
                    out_dir=str(Path(tmp) / "out"),
                    allow_install=False,
                )
            self.assertEqual(len(calls), 1)
            picked_result, picked_kwargs = calls[0]
            self.assertEqual(picked_result["source"], "wikimedia")
            self.assertIn("open licence", picked_kwargs["pick_reason"])
            self.assertIn("1280x720", picked_kwargs["pick_reason"])
            self.assertEqual(payload["open"]["results"][0]["source"], "wikimedia")
            self.assertIn("rank_reason", payload["open"]["results"][0])
            self.assertEqual(payload["downloads"][0]["pick_reason"], picked_kwargs["pick_reason"])
            manifest = json.loads(Path(payload["manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["assets"][0]["open_pick_reason"], picked_kwargs["pick_reason"])
            markdown = sa.render_find_markdown(payload)
            self.assertIn("rank:", markdown)
            self.assertIn("picked:", markdown)
            self.assertIn("open licence", markdown)

    def test_run_find_download_open_skips_items_without_usable_media(self) -> None:
        open_result = {
            "query": "rainy city",
            "kind": "image",
            "results": [
                {
                    "source": "openverse",
                    "kind": "image",
                    "title": "rainy city photo",
                    "page_url": "https://example.org/no-media",
                    "media_url": None,
                    "license": "CC BY 4.0",
                },
                {
                    "source": "archive",
                    "kind": "image",
                    "title": "rainy city scan",
                    "page_url": "https://archive.org/details/no-media",
                    "media_url": None,
                    "license": "unknown",
                },
            ],
            "errors": [],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=open_result
        ), mock.patch.object(sa, "download_open_result") as downloader:
            payload = sa.run_find(
                "rainy city",
                sources=["wikimedia", "openverse"],
                kind="image",
                download_open_n=1,
                out_dir=str(Path(tmp) / "out"),
                allow_install=False,
            )
        downloader.assert_not_called()
        self.assertEqual(payload["open"]["skipped_unusable"], 2)
        self.assertTrue(all(item["downloadable"] is False for item in payload["open"]["results"]))
        self.assertIn(
            {"source": "open", "message": "no open-source candidates with usable media to download"},
            payload["download_errors"],
        )
        markdown = sa.render_find_markdown(payload)
        self.assertIn("auto-download: skipped (no usable media", markdown)


class WikimediaProvenanceTests(unittest.TestCase):
    SF_UPLOAD_URL = (
        "https://upload.wikimedia.org/wikipedia/commons/a/ab/"
        "San_Francisco_Earthquake_aftermath%2C_1906.ogv"
    )
    SF_PAGE_URL = (
        "https://commons.wikimedia.org/wiki/File:"
        "San_Francisco_Earthquake_aftermath,_1906.ogv"
    )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "out"
        self._probe = mock.patch.object(sa, "_probe_media", return_value={})
        self._probe.start()

    def tearDown(self) -> None:
        self._probe.stop()
        self._tmp.cleanup()

    def _commons_payload(
        self, license_short="Public domain", license_url="", artist="Library of Congress"
    ) -> dict:
        return {
            "query": {
                "pages": [
                    {
                        "title": "File:San Francisco Earthquake aftermath, 1906.ogv",
                        "imageinfo": [
                            {
                                "mime": "video/ogg",
                                "url": self.SF_UPLOAD_URL,
                                "descriptionurl": self.SF_PAGE_URL,
                                "extmetadata": {
                                    "LicenseShortName": {"value": license_short},
                                    "UsageTerms": {"value": license_short},
                                    "Copyrighted": {
                                        "value": "False" if "domain" in license_short.lower() else "True"
                                    },
                                    "Artist": {
                                        "value": f'<span class="vcard"><a href="https://example.org">{artist}</a></span>'
                                    },
                                    "Credit": {"value": "Library of Congress"},
                                    "LicenseUrl": {"value": license_url},
                                },
                            }
                        ],
                    }
                ]
            }
        }

    def _fake_fetch(self, media_url, target_dir, name_base, existing, **kwargs):
        suffix = Path(urllib.parse.urlsplit(media_url).path).suffix or ".mp4"
        target = target_dir / (name_base + suffix)
        part = target.with_name(target.name + ".part")
        part.write_bytes(b"\x00" * 64)
        return {
            "target": target,
            "part": part,
            "resumed_from": 0,
            "downloaded": 64,
            "already_complete": False,
            "content_type": "video/mp4",
            "final_url": media_url,
        }

    def test_fetch_commons_metadata_api_params_and_parsing(self) -> None:
        with mock.patch.object(sa.scout, "get_json", return_value=self._commons_payload()) as getter:
            context = sa._fetch_commons_file_metadata(self.SF_UPLOAD_URL)
        self.assertIsNone(context["error"])
        self.assertEqual(context["kind"], "commons")
        self.assertEqual(context["page_url"], self.SF_PAGE_URL)
        self.assertEqual(context["page_title"], "File:San Francisco Earthquake aftermath, 1906.ogv")
        self.assertEqual(context["publisher"], "Wikimedia Commons")
        self.assertEqual(context["creator"], "Library of Congress")
        signal = context["primary"]
        self.assertEqual(signal["source"], "wikimedia:extmetadata")
        self.assertEqual(signal["scope"], "page-level")
        self.assertEqual(signal["confidence"], "high")
        self.assertEqual(signal["rights_basis"], "underlying-work")
        self.assertIsNone(context["license_url"])
        url = getter.call_args.args[0]
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(params["action"], ["query"])
        self.assertEqual(params["titles"], ["File:San Francisco Earthquake aftermath, 1906.ogv"])
        self.assertEqual(params["prop"], ["imageinfo"])
        self.assertIn("extmetadata", params["iiprop"][0])
        self.assertIn("url", params["iiprop"][0])
        self.assertIn("size", params["iiprop"][0])
        kwargs = getter.call_args.kwargs
        self.assertEqual(kwargs["max_bytes"], sa.SOURCE_PAGE_MAX_BYTES)
        self.assertLessEqual(kwargs["timeout"], 10)
        self.assertEqual(kwargs["retries"], 1)

    def test_direct_upload_download_records_commons_provenance_and_manifest(self) -> None:
        with mock.patch.object(sa, "_direct_fetch_once", side_effect=self._fake_fetch), mock.patch.object(
            sa.scout, "get_json", return_value=self._commons_payload()
        ):
            record = sa.download_direct(self.SF_UPLOAD_URL, self.out)
        entry = record["entry"]
        self.assertTrue(Path(record["path"]).exists())
        self.assertEqual(entry["publisher"], "Wikimedia Commons")
        self.assertEqual(entry["creator"], "Library of Congress")
        self.assertEqual(entry["origin_page"], self.SF_PAGE_URL)
        self.assertEqual(entry["page_title"], "File:San Francisco Earthquake aftermath, 1906.ogv")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_confidence"], "high")
        self.assertEqual(entry["license_source"], "wikimedia:extmetadata")
        self.assertEqual(entry["license_rights_basis"], "underlying-work")
        self.assertIn("Public domain", entry["license_label"])
        self.assertIn("Wikimedia Commons", entry["license_label"])
        self.assertIsNone(entry["license_url"])
        self.assertEqual(len(entry["license_signals"]), 1)
        self.assertEqual(entry["license_checked_on"], self.SF_PAGE_URL)
        self.assertNotIn("clearance", entry["license_label"].lower())

        manifest_path, credits_path = sa.write_manifest(self.out, [entry])
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        asset = saved["assets"][0]
        self.assertEqual(asset["publisher"], "Wikimedia Commons")
        self.assertEqual(asset["creator"], "Library of Congress")
        self.assertEqual(asset["origin_page"], self.SF_PAGE_URL)
        self.assertEqual(asset["license_source"], "wikimedia:extmetadata")
        self.assertEqual(asset["license_scope"], "page-level")
        self.assertEqual(asset["license_confidence"], "high")
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("Wikimedia Commons / Library of Congress", credits)
        self.assertIn(f"**Found on page:** {self.SF_PAGE_URL}", credits)
        self.assertIn("LicenseShortName", credits)
        self.assertIn("wikimedia:extmetadata", credits)
        self.assertIn("not legal clearance", credits.split("**Licence evidence:**", 1)[1].splitlines()[0])

    def test_direct_upload_cc_metadata_sets_license_url_and_creator(self) -> None:
        payload = self._commons_payload(
            "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/", "Jane Doe"
        )
        with mock.patch.object(sa, "_direct_fetch_once", side_effect=self._fake_fetch), mock.patch.object(
            sa.scout, "get_json", return_value=payload
        ):
            record = sa.download_direct(self.SF_UPLOAD_URL, self.out)
        entry = record["entry"]
        self.assertEqual(entry["license_spdx"], "CC-BY-SA-4.0")
        self.assertEqual(entry["license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        self.assertEqual(entry["creator"], "Jane Doe")
        self.assertEqual(entry["publisher"], "Wikimedia Commons")
        self.assertEqual(entry["license_source"], "wikimedia:extmetadata")

    def test_commons_metadata_failure_does_not_block_explicit_download(self) -> None:
        with mock.patch.object(sa, "_direct_fetch_once", side_effect=self._fake_fetch), mock.patch.object(
            sa.scout, "get_json", side_effect=RuntimeError("HTTP 503 from commons.wikimedia.org")
        ):
            record = sa.download_direct(self.SF_UPLOAD_URL, self.out)
        entry = record["entry"]
        self.assertTrue(Path(record["path"]).exists())
        self.assertEqual(entry["publisher"], "Wikimedia Commons")
        self.assertEqual(entry["origin_page"], self.SF_PAGE_URL)
        self.assertEqual(entry["license_source"], "none")
        self.assertTrue(entry["license"].startswith(sa.NO_LICENSE))
        self.assertIn("HTTP 503", entry["source_page_error"])

    def test_source_page_flag_fetches_generic_page_and_sets_provenance(self) -> None:
        html = (
            "<!doctype html><html><head><title>Original article</title>"
            '<link rel="license" href="https://creativecommons.org/licenses/by/4.0/"></head>'
            "<body>Story text</body></html>"
        )
        with mock.patch.object(sa, "_direct_fetch_once", side_effect=self._fake_fetch), mock.patch.object(
            sa.embed,
            "fetch_html",
            return_value=("https://source.example/article", html),
        ) as fetch:
            records = sa.download_any(
                "https://cdn.example.org/clip.mp4",
                self.out,
                source_page="https://source.example/article",
                allow_install=False,
            )
        entry = records[0]["entry"]
        fetch.assert_called_once()
        self.assertEqual(entry["origin_page"], "https://source.example/article")
        self.assertEqual(entry["page_title"], "Original article")
        self.assertEqual(entry["publisher"], "source.example")
        self.assertEqual(entry["creator"], "source.example")
        self.assertEqual(entry["license_spdx"], "CC-BY-4.0")
        self.assertEqual(entry["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(entry["license_scope"], "page-level")
        self.assertEqual(entry["license_source"], "link:rel=license")
        self.assertIn("page-level", entry["license"])
        manifest_path, credits_path = sa.write_manifest(self.out, [entry])
        self.assertEqual(
            json.loads(manifest_path.read_text(encoding="utf-8"))["assets"][0]["origin_page"],
            "https://source.example/article",
        )
        credits = credits_path.read_text(encoding="utf-8")
        self.assertIn("**Found on page:** https://source.example/article", credits)
        self.assertIn("**Page title:** Original article", credits)
        self.assertIn("**Licence URL:** https://creativecommons.org/licenses/by/4.0/", credits)

    def test_source_page_flag_rejects_non_http_url(self) -> None:
        with self.assertRaises(ValueError):
            sa.download_any(
                "https://cdn.example.org/clip.mp4", self.out, source_page="ftp://bad", allow_install=False
            )

    def test_source_page_signals_do_not_overwrite_ytdlp_primary(self) -> None:
        page_signal = sa.licensing.parse_commons_extmetadata(
            {
                "LicenseShortName": {"value": "Public domain"},
                "Copyrighted": {"value": "False"},
                "Artist": {"value": "Library of Congress"},
            },
            page_url="https://commons.wikimedia.org/wiki/File:SF.ogv",
            page_title="File:SF.ogv",
        )["signal"]
        context = {
            "kind": "commons",
            "page_url": "https://commons.wikimedia.org/wiki/File:SF.ogv",
            "page_title": "File:SF.ogv",
            "publisher": "Wikimedia Commons",
            "creator": "Library of Congress",
            "signals": [page_signal],
            "primary": page_signal,
            "license_url": None,
            "error": None,
        }
        platform_signal = sa.licensing.from_ytdlp(
            {"license": "Standard YouTube License", "extractor_key": "Youtube"}
        )
        entry = {
            "file": "clip.mp4",
            "source_url": "https://www.youtube.com/watch?v=x",
            "title": "Clip",
            "publisher": "Example channel",
            "creator": "Example channel",
            "license": "standard YouTube licence / not detected",
            "license_url": None,
            "method": "yt-dlp",
        }
        entry.update(sa.licensing.entry_fields(platform_signal))
        fake_record = {"entry": entry, "path": str(self.out / "clip.mp4")}
        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "download_via_ytdlp", return_value=fake_record
        ), mock.patch.object(sa, "_enrich_page_license"), mock.patch.object(
            sa, "_fetch_source_page_context", return_value=context
        ):
            records = sa.download_any(
                "https://www.youtube.com/watch?v=x",
                self.out,
                source_page=context["page_url"],
                allow_install=False,
            )
        merged = records[0]["entry"]
        self.assertEqual(merged["license_label"], "standard YouTube licence / not detected")
        self.assertEqual(merged["license_scope"], "platform-metadata")
        self.assertEqual(merged["license_source"], "yt-dlp")
        self.assertEqual(merged["license_rights_basis"], "uploader-platform")
        sources = [(signal["source"], signal["scope"]) for signal in merged["license_signals"]]
        self.assertIn(("yt-dlp", "platform-metadata"), sources)
        self.assertIn(("wikimedia:extmetadata", "page-level"), sources)
        secondary = next(
            signal for signal in merged["license_signals"] if signal["source"] == "wikimedia:extmetadata"
        )
        self.assertEqual(secondary["confidence"], "high")
        self.assertEqual(secondary["rights_basis"], "underlying-work")
        self.assertIn("Also recorded (secondary):", merged["license"])
        self.assertEqual(merged["origin_page"], "https://commons.wikimedia.org/wiki/File:SF.ogv")
        self.assertEqual(merged["page_title"], "File:SF.ogv")

    def test_source_page_signal_threads_through_native_partial_path(self) -> None:
        page_signal = sa.licensing.signal_from_evidence(
            url="https://creativecommons.org/licenses/by/4.0/",
            scope="page-level",
            confidence="medium",
            source="link:rel=license",
            reason="Explicit licence link on the source page; page-level only.",
            rights_basis="page",
        )
        context = {
            "kind": "page",
            "page_url": "https://source.example/article",
            "page_title": "Original article",
            "publisher": None,
            "creator": None,
            "signals": [page_signal],
            "primary": page_signal,
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "error": None,
        }
        entry = {
            "file": "clip.mp4",
            "source_url": "https://cdn.example.org/clip.mp4",
            "direct_url": "https://cdn.example.org/clip.mp4",
            "title": "Clip",
            "publisher": "source.example",
            "creator": "source.example",
            "license": sa.NO_LICENSE,
            "license_url": None,
            "method": "partial",
        }
        entry.update(sa.licensing.entry_fields(None))
        fake_record = {"entry": entry, "path": str(self.out / "clip.mp4")}
        with mock.patch.object(
            sa, "_download_partial_native", return_value=fake_record
        ) as partial_downloader, mock.patch.object(
            sa, "_fetch_source_page_context", return_value=context
        ):
            records = sa.download_any(
                "https://cdn.example.org/clip.mp4",
                self.out,
                section="0-2",
                source_page="https://source.example/article",
                allow_install=False,
            )
        kwargs = partial_downloader.call_args.kwargs
        self.assertEqual(kwargs["origin_page"], "https://source.example/article")
        self.assertEqual(kwargs["page_title"], "Original article")
        merged = records[0]["entry"]
        self.assertEqual(merged["license_spdx"], "CC-BY-4.0")
        self.assertEqual(merged["license_scope"], "page-level")
        self.assertEqual(merged["license_source"], "link:rel=license")
        self.assertEqual(merged["origin_page"], "https://source.example/article")
        self.assertEqual(merged["page_title"], "Original article")
        self.assertEqual(merged["publisher"], "source.example")

    def test_cmd_download_forwards_source_page_flag(self) -> None:
        parser = sa.build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            args = parser.parse_args(
                [
                    "download",
                    "https://cdn.example.org/clip.mp4",
                    "--source-page",
                    "https://source.example/article",
                    "--out",
                    tmp,
                    "--no-install",
                    "--json",
                ]
            )
            self.assertEqual(args.source_page, "https://source.example/article")
            fake_entry = {
                "file": "clip.mp4",
                "title": "Clip",
                "publisher": "source.example",
                "creator": "source.example",
                "license": sa.NO_LICENSE,
                "method": "direct",
                "source_url": "https://cdn.example.org/clip.mp4",
                "origin_page": "https://source.example/article",
                "downloaded_at": "now",
            }
            fake_record = {"entry": fake_entry, "path": str(Path(tmp) / "clip.mp4")}
            stdout = io.StringIO()
            with mock.patch.object(sa, "download_any", return_value=[fake_record]) as downloader, \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                code = sa.cmd_download(args)
        self.assertEqual(code, 0)
        self.assertEqual(downloader.call_args.kwargs["source_page"], "https://source.example/article")


class StockFindTests(unittest.TestCase):
    def test_parse_find_sources_accepts_stock_providers_and_alias(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(sa.parse_find_sources("stock"), list(sa.STOCK_SOURCES))
            self.assertEqual(sa.parse_find_sources("pexels,commons"), ["wikimedia", "pexels"])
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}, clear=True):
            self.assertEqual(sa.parse_find_sources("stock"), ["pexels"])
        with self.assertRaises(argparse.ArgumentTypeError):
            sa.parse_find_sources("bogus")

    def test_run_find_unconfigured_stock_surfaces_error_and_prompt(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            payload = sa.run_find("rainy city street", sources=["stock"], allow_install=False)
            markdown = sa.render_find_markdown(payload)
        self.assertFalse(payload["open_searched"])
        self.assertEqual(payload["stock"]["active"], [])
        self.assertEqual(payload["stock"]["configured"], [])
        self.assertTrue(any(error.get("source") == "stock" for error in payload["errors"]))
        stock_error = [error for error in payload["errors"] if error.get("source") == "stock"][0]
        self.assertIn("PEXELS_API_KEY", stock_error["message"])
        self.assertIn("lanes 2 and 4", stock_error["message"])
        self.assertIn("### Stock lane", markdown)
        self.assertIn("lanes 2 and 4", markdown)
        self.assertIn("cite the item page URL", markdown)

    def test_run_find_with_stock_key_uses_provider_lane(self) -> None:
        fake_open = {
            "query": "rainy city street",
            "kind": "video",
            "results": [
                {
                    "source": "pexels",
                    "kind": "video",
                    "title": "rainy city street at night",
                    "page_url": "https://www.pexels.com/video/rain-123/",
                    "media_url": "https://cdn.pexels.com/hd.mp4",
                    "license": "Pexels License",
                    "license_url": "https://www.pexels.com/license/",
                    "license_tier": "open",
                    "width": 1920,
                    "height": 1080,
                }
            ],
            "errors": [],
        }
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}, clear=False), mock.patch.object(
            sa.scout, "scout", return_value=fake_open
        ) as mocked:
            payload = sa.run_find(
                "rainy city street", sources=["pexels"], kind="video", allow_install=False
            )
            markdown = sa.render_find_markdown(payload)
        mocked.assert_called_once()
        self.assertEqual(mocked.call_args.args[2], ["pexels"])
        self.assertEqual(payload["sources"], ["pexels"])
        self.assertTrue(payload["open_searched"])
        self.assertEqual(payload["stock"]["active"], ["pexels"])
        self.assertEqual(payload["open"]["results"][0]["source"], "pexels")
        self.assertIn("**Pexels (stock, optional key)**", markdown)
        self.assertIn("### Stock lane", markdown)

    def test_run_find_default_all_adds_configured_stock_automatically(self) -> None:
        fake_open = {"query": "rainy city", "kind": "video", "results": [], "errors": []}
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}, clear=False), mock.patch.object(
            sa, "find_ytdlp", return_value=None
        ), mock.patch.object(sa.scout, "scout", return_value=fake_open) as mocked:
            payload = sa.run_find(
                "rainy city", sources=list(sa.ALL_FIND_SOURCES), kind="video", allow_install=False
            )
        mocked.assert_called_once()
        self.assertEqual(mocked.call_args.args[2], ["wikimedia", "openverse", "archive", "nasa", "pexels"])
        self.assertIn("pexels", payload["sources"])
        self.assertEqual(payload["stock"]["active"], ["pexels"])

    def test_stock_prompt_still_appears_when_unconfigured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.dict(os.environ, {}, clear=True):
                    payload = sa.run_find("rainy city street", sources=["stock"], allow_install=False)
                    markdown = sa.render_find_markdown(payload)
            finally:
                os.chdir(cwd)
        self.assertEqual(payload["stock"]["active"], [])
        self.assertEqual(payload["stock"]["configured"], [])
        stock_error = [error for error in payload["errors"] if error.get("source") == "stock"][0]
        self.assertIn("doctor --check-stock", stock_error["message"])
        self.assertIn(".env", stock_error["message"])
        self.assertIn("### Stock lane", markdown)
        self.assertIn("lanes 2 and 4", markdown)
        self.assertIn("Prompt:", markdown)
        self.assertIn("cite the item page URL", markdown)

    def test_project_dotenv_loads_stock_keys_without_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text(
                "# stock keys\n"
                "PEXELS_API_KEY=file-pexels-key\n"
                "export PIXABAY_API_KEY='file-pixabay-key'\n"
                "UNSPLASH_ACCESS_KEY=\"file-unsplash-key\"\n"
                "PATH=/should-not-load\n",
                encoding="utf-8",
            )
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.dict(os.environ, {}, clear=True):
                    info = sa.scout.load_project_env()
                    self.assertTrue(info["exists"])
                    self.assertEqual(
                        sorted(info["loaded"]),
                        ["PEXELS_API_KEY", "PIXABAY_API_KEY", "UNSPLASH_ACCESS_KEY"],
                    )
                    self.assertNotIn("PATH", [key for key in info["loaded"]])
                    self.assertEqual(sa.scout.stock_api_key("pexels"), "file-pexels-key")
                    self.assertTrue(sa.scout.stock_configured("pixabay"))
                    self.assertTrue(sa.scout.stock_configured("unsplash"))
                    guidance = sa.scout.stock_guidance("rainy city street")
                    rendered = json.dumps(guidance) + sa.scout.render_markdown(
                        {"query": "rainy city street", "kind": "video", "results": [], "errors": [],
                         "stock": guidance}
                    )
                    self.assertNotIn("file-pexels-key", rendered)
                    self.assertNotIn("file-pixabay-key", rendered)
                    self.assertNotIn("file-unsplash-key", rendered)
                with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "env-pexels-key"}, clear=True):
                    info = sa.scout.load_project_env()
                    self.assertNotIn("PEXELS_API_KEY", info["loaded"])
                    self.assertEqual(os.environ["PEXELS_API_KEY"], "env-pexels-key")
                    self.assertEqual(sa.scout.stock_api_key("pexels"), "env-pexels-key")
            finally:
                os.chdir(cwd)

    def test_run_find_uses_project_dotenv_for_stock_source(self) -> None:
        fake_open = {
            "query": "rainy city street",
            "kind": "video",
            "results": [
                {
                    "source": "pexels",
                    "kind": "video",
                    "title": "rainy city street at night",
                    "page_url": "https://www.pexels.com/video/rain-123/",
                    "media_url": "https://cdn.pexels.com/hd.mp4",
                    "license": "Pexels License",
                    "license_url": "https://www.pexels.com/license/",
                    "license_tier": "open",
                    "width": 1920,
                    "height": 1080,
                }
            ],
            "errors": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text("PEXELS_API_KEY=dotenv-key\n", encoding="utf-8")
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
                    sa.scout, "scout", return_value=fake_open
                ) as mocked:
                    payload = sa.run_find(
                        "rainy city street", sources=["pexels"], kind="video", allow_install=False
                    )
                    self.assertEqual(payload["stock"]["active"], ["pexels"])
                    self.assertEqual(mocked.call_args.args[2], ["pexels"])
                    self.assertEqual(payload["open"]["results"][0]["source"], "pexels")
            finally:
                os.chdir(cwd)

    def test_doctor_check_stock_reports_providers_and_prompt_without_key_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text(
                "PEXELS_API_KEY=super-secret-pexels\n"
                "PIXABAY_API_KEY=super-secret-pixabay\n",
                encoding="utf-8",
            )
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stdout = io.StringIO()
                with mock.patch.dict(
                    os.environ,
                    {
                        "SOURCE_ANYTHING_CACHE": str(Path(tmp) / "cache"),
                        "UNSPLASH_ACCESS_KEY": "super-secret-unsplash",
                    },
                    clear=True,
                ), mock.patch.object(sa, "find_ytdlp", return_value=None), mock.patch.object(
                    sa, "find_ffmpeg", return_value=None
                ), contextlib.redirect_stdout(stdout):
                    code = sa.main(["doctor", "--check-stock", "--json"])
                self.assertEqual(code, 0)
                raw = stdout.getvalue()
                self.assertNotIn("super-secret", raw)
                payload = json.loads(raw)
                self.assertEqual(payload["stock"]["configured"], ["pexels", "pixabay", "unsplash"])
                self.assertEqual(payload["stock"]["missing"], [])
                self.assertEqual(
                    sorted(payload["stock"]["env_file"]["loaded"]),
                    ["PEXELS_API_KEY", "PIXABAY_API_KEY"],
                )
                self.assertIn("lanes 2 and 4", payload["stock"]["prompt"])
                self.assertIn("Pexels License", payload["stock"]["prompt"])
            finally:
                os.chdir(cwd)

        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stdout = io.StringIO()
                with mock.patch.dict(
                    os.environ, {"SOURCE_ANYTHING_CACHE": str(Path(tmp) / "cache")}, clear=True
                ), mock.patch.object(sa, "find_ytdlp", return_value=None), mock.patch.object(
                    sa, "find_ffmpeg", return_value=None
                ), contextlib.redirect_stdout(stdout):
                    code = sa.main(["doctor", "--check-stock"])
                self.assertEqual(code, 0)
                text = stdout.getvalue()
                self.assertIn("### Stock lane", text)
                self.assertIn("Pexels: missing", text)
                self.assertIn("PIXABAY_API_KEY", text)
                self.assertIn("Prompt:", text)
                self.assertIn("cite the item page URL", text)
            finally:
                os.chdir(cwd)


    def test_doctor_check_search_reports_providers_env_names_and_no_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text(
                "SOURCE_ANYTHING_GOOGLE_CSE_KEY=super-secret-google\n"
                "SOURCE_ANYTHING_GOOGLE_CSE_CX=cx-test\n",
                encoding="utf-8",
            )
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stdout = io.StringIO()
                with mock.patch.dict(
                    os.environ,
                    {
                        "SOURCE_ANYTHING_CACHE": str(Path(tmp) / "cache"),
                        "SOURCE_ANYTHING_GDELT": "1",
                    },
                    clear=True,
                ), mock.patch.object(sa, "find_ytdlp", return_value=None), mock.patch.object(
                    sa, "find_ffmpeg", return_value=None
                ), contextlib.redirect_stdout(stdout):
                    code = sa.main(["doctor", "--check-search", "--json"])
                self.assertEqual(code, 0)
                raw = stdout.getvalue()
                self.assertNotIn("super-secret", raw)
                payload = json.loads(raw)
                search = payload["search"]
                self.assertEqual(search["active"], "google_cse")
                self.assertIn("google_cse", search["configured"])
                self.assertIn("gdelt", search["configured"])
                self.assertIn("brave", search["unconfigured"])
                self.assertIn("SOURCE_ANYTHING_GOOGLE_CSE_CX", search["providers"]["google_cse"]["env"][1])
                self.assertIn("SOURCE_ANYTHING_GDELT", search["providers"]["gdelt"]["env"][0])
                self.assertFalse(search["providers"]["aggressive"]["configured"])
                self.assertEqual(
                    Path(search["env_file"]["path"]).resolve(), Path(tmp, ".env").resolve()
                )
            finally:
                os.chdir(cwd)

        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                stdout = io.StringIO()
                with mock.patch.dict(
                    os.environ, {"SOURCE_ANYTHING_CACHE": str(Path(tmp) / "cache")}, clear=True
                ), mock.patch.object(sa, "find_ytdlp", return_value=None), mock.patch.object(
                    sa, "find_ffmpeg", return_value=None
                ), contextlib.redirect_stdout(stdout):
                    code = sa.main(["doctor", "--check-search"])
                self.assertEqual(code, 0)
                text = stdout.getvalue()
                self.assertIn("### Search providers (open web)", text)
                self.assertIn("active: none", text)
                self.assertIn("google_cse: unconfigured", text)
                self.assertIn("SOURCE_ANYTHING_GOOGLE_CSE_KEY", text)
                self.assertIn("commoncrawl: unconfigured", text)
                self.assertIn("SOURCE_ANYTHING_COMMONCRAWL_INDEX", text)
                self.assertIn("gdelt: unconfigured", text)
                self.assertIn("SOURCE_ANYTHING_GDELT=1", text)
                self.assertIn("aggressive: unconfigured", text)
                self.assertIn("--aggressive", text)
                self.assertIn("doctor --check-search", "sa.py doctor --check-search")
            finally:
                os.chdir(cwd)


class OpenArchiveGateTests(unittest.TestCase):
    @staticmethod
    def _result(source, title, page_url, media_url, license_text, width=None, height=None, license_url=None, duration=100, **extra):
        item = {
            "source": source,
            "kind": "video",
            "title": title,
            "page_url": page_url,
            "media_url": media_url,
            "license": license_text,
            "license_url": license_url,
            "duration": duration,
        }
        if width is not None:
            item["width"] = width
        if height is not None:
            item["height"] = height
        item.update(extra)
        return item

    def _fake_download_open(self, picked, picked_kwargs):
        def fake(result, out_dir, **kwargs):
            picked.append(result)
            picked_kwargs.append(kwargs)
            name = "picked.mp4"
            entry = {
                "file": name,
                "source_url": result.get("page_url"),
                "direct_url": result.get("media_url"),
                "title": result.get("title"),
                "publisher": result.get("provider") or result.get("source"),
                "creator": result.get("author"),
                "license": result.get("license"),
                "license_url": result.get("license_url"),
                "rights_note": sa.RIGHTS_NOTE,
                "section": None,
                "method": "open-direct",
                "downloaded_at": "2026-12-21T00:00:00Z",
                "bytes": 10,
                "open_pick_reason": kwargs.get("pick_reason"),
            }
            return {"entry": entry, "path": str(Path(out_dir) / name)}

        return fake

    def test_open_auto_download_applies_min_height_and_picks_hd_public_domain(self) -> None:
        archive_sd = self._result(
            "archive", "After theThe San Francisco Earthquake 1906",
            "https://archive.org/details/afterthe", "https://archive.org/download/afterthe/film.mp4",
            "CC BY 3.0", 320, 240, "https://creativecommons.org/licenses/by/3.0/", duration=129,
            size_bytes=10000000,
        )
        wikimedia_hd = self._result(
            "wikimedia", "San Francisco earthquake and fire, April 18, 1906.webm",
            "https://commons.wikimedia.org/wiki/File:Fire.webm", "https://upload.wikimedia.org/fire.webm",
            "Public domain", 1920, 1080, duration=757, size_bytes=500000000,
        )
        archive_hd = self._result(
            "archive", "San Francisco earthquake and fire, April 18, 1906",
            "https://archive.org/details/loc-film", "https://archive.org/download/loc-film/film.mp4",
            "Public domain. American film first published before 1926. Library of Congress catalog.",
            1440, 1080, "https://creativecommons.org/publicdomain/mark/1.0/", duration=759,
            license_spdx="PDM-1.0",
        )
        open_payload = {
            "query": "1906 San Francisco earthquake",
            "kind": "video",
            "results": [archive_sd, wikimedia_hd, archive_hd],
            "errors": [],
        }
        picked: list[dict] = []
        picked_kwargs: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=open_payload
        ), mock.patch.object(
            sa, "download_open_result", side_effect=self._fake_download_open(picked, picked_kwargs)
        ):
            payload = sa.run_find(
                "1906 San Francisco earthquake",
                sources=["wikimedia", "archive"],
                kind="video",
                download_open_n=1,
                min_height=480,
                out_dir=str(Path(tmp) / "out"),
                allow_install=False,
            )
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["source"], "wikimedia")
        self.assertEqual((picked[0]["width"], picked[0]["height"]), (1920, 1080))
        self.assertIn("open licence [public_domain]", picked_kwargs[0]["pick_reason"])
        self.assertIn("1920x1080", picked_kwargs[0]["pick_reason"])
        self.assertIn("quality", picked_kwargs[0]["pick_reason"])
        self.assertEqual(payload["open"]["results"][0]["source"], "wikimedia")
        self.assertEqual(payload["open"]["results"][0]["license_subtier"], "public_domain")
        self.assertIn("low-resolution penalty", payload["open"]["results"][-1]["rank_reason"])
        skip_by_url = {skip.get("url"): skip for skip in payload["download_skips"]}
        self.assertIn("https://archive.org/details/afterthe", skip_by_url)
        skip = skip_by_url["https://archive.org/details/afterthe"]
        self.assertEqual(skip["height"], 240)
        self.assertTrue(any("below --min-height 480px" in reason for reason in skip["reasons"]))
        self.assertIn("rank_reason", skip)
        sd_item = next(item for item in payload["open"]["results"] if item["source"] == "archive" and item.get("height") == 240)
        self.assertEqual(sd_item["download_skipped"]["reason"], "resolution_limit")
        markdown = sa.render_find_markdown(payload)
        self.assertIn("download skipped:", markdown)
        self.assertIn("Auto-download skips", markdown)

    def test_open_auto_download_allows_unknown_dimensions_with_note(self) -> None:
        unknown = self._result(
            "wikimedia", "Lewis Hamilton polo clip",
            "https://commons.wikimedia.org/wiki/File:Polo.webm", "https://upload.wikimedia.org/polo.webm",
            "Public domain", duration=30,
        )
        open_payload = {"query": "Lewis Hamilton", "kind": "video", "results": [unknown], "errors": []}
        picked: list[dict] = []
        picked_kwargs: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=open_payload
        ), mock.patch.object(
            sa, "download_open_result", side_effect=self._fake_download_open(picked, picked_kwargs)
        ):
            payload = sa.run_find(
                "Lewis Hamilton", sources=["wikimedia"], kind="video", download_open_n=1,
                out_dir=str(Path(tmp) / "out"), allow_install=False,
            )
        self.assertEqual(len(picked), 1)
        self.assertIn("resolution unknown; --min-height could not be verified", picked_kwargs[0]["pick_reason"])
        self.assertTrue(payload["open"]["download_notes"])
        self.assertIn("resolution unknown", payload["open"]["results"][0]["download_note"])
        self.assertIn("resolution unknown", " ".join(payload["downloads"][0]["notes"]))
        self.assertEqual(payload["verification"]["min_height"], 1080)

    def test_open_min_height_auto_is_480_for_archive_and_1080_for_modern(self) -> None:
        def open_payload_for(title):
            return {
                "query": title,
                "kind": "video",
                "results": [self._result(
                    "archive", title,
                    "https://archive.org/details/x", "https://archive.org/download/x/f.mp4",
                    "Public domain", 640, 480, duration=60,
                )],
                "errors": [],
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", side_effect=lambda *a, **k: open_payload_for("San Francisco 1906 earthquake film")
            if a and "1906" in str(a[0]) else open_payload_for("Lewis Hamilton polo clip")
        ), mock.patch.object(sa, "download_open_result") as downloader:
            archive_payload = sa.run_find(
                "1906 San Francisco earthquake", sources=["archive"], kind="video",
                download_open_n=1, dry_run=True, out_dir=str(Path(tmp) / "archive"),
                allow_install=False,
            )
            modern_payload = sa.run_find(
                "Lewis Hamilton", sources=["archive"], kind="video",
                download_open_n=1, dry_run=True, out_dir=str(Path(tmp) / "modern"),
                allow_install=False,
            )
        self.assertEqual(archive_payload["verification"]["min_height"], 480)
        self.assertTrue(archive_payload["verification"]["archive_intent"])
        self.assertEqual(modern_payload["verification"]["min_height"], 1080)
        self.assertFalse(modern_payload["verification"]["archive_intent"])
        self.assertEqual(archive_payload["open"]["min_height"], 480)
        self.assertEqual(modern_payload["open"]["min_height"], 1080)
        self.assertEqual(len(archive_payload["plan"]), 1)
        self.assertEqual(archive_payload["plan"][0]["source"], "archive")
        self.assertEqual(modern_payload["plan"], [])
        self.assertTrue(any(
            "below --min-height 1080px" in reason
            for skip in modern_payload["download_skips"]
            for reason in skip.get("reasons") or []
        ))
        downloader.assert_not_called()


    def test_open_budget_exhaustion_reports_and_does_not_fall_through_to_conditional(self) -> None:
        open_hd = self._result(
            "wikimedia", "San Francisco earthquake and fire, April 18, 1906",
            "https://commons.wikimedia.org/wiki/File:Fire.webm", "https://upload.wikimedia.org/fire.webm",
            "Public domain", 1920, 1080, duration=757, size_bytes=488 * 1024 * 1024,
        )
        conditional = self._result(
            "archive", "Was the 1906 San Francisco Earthquake a DEW Attack Event",
            "https://archive.org/details/dew-attack", "https://archive.org/download/dew-attack/film.mp4",
            "CC BY-NC-ND 4.0", 1920, 1080, duration=120, size_bytes=20 * 1024 * 1024,
            license_url="https://creativecommons.org/licenses/by-nc-nd/4.0/",
        )
        open_payload = {
            "query": "1906 San Francisco earthquake", "kind": "video",
            "results": [open_hd, conditional], "errors": [],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=open_payload
        ), mock.patch.object(sa, "download_open_result") as downloader:
            payload = sa.run_find(
                "1906 San Francisco earthquake", sources=["wikimedia", "archive"], kind="video",
                download_open_n=1, total_mb=400, min_height=480,
                out_dir=str(Path(tmp) / "out"), allow_install=False,
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertEqual(payload["plan"] if "plan" in payload else [], [])
        results = payload["open"]["results"]
        by_source = {item["source"]: item for item in results}
        self.assertEqual(by_source["wikimedia"]["download_skipped"]["reason"], "total_budget")
        self.assertEqual(by_source["archive"]["download_skipped"]["reason"], "license_tier")
        self.assertEqual(str(by_source["archive"]["license_tier"]).lower(), "conditional")
        self.assertEqual(payload["open"]["skipped_license_tier"], 1)
        skip_by_url = {skip.get("url"): skip for skip in payload["download_skips"]}
        self.assertEqual(skip_by_url["https://commons.wikimedia.org/wiki/File:Fire.webm"]["reason"], "total_budget")
        self.assertEqual(skip_by_url["https://archive.org/details/dew-attack"]["reason"], "license_tier")
        messages = " ".join(str(error.get("message") or "") for error in payload["download_errors"])
        self.assertIn("--total-mb 400", messages)
        self.assertIn("--allow-conditional", messages)
        self.assertNotIn("dew-attack/film.mp4", json.dumps(payload["downloads"]))
        markdown = sa.render_find_markdown(payload)
        self.assertIn("--allow-conditional", markdown)

    def test_open_download_prefers_fitting_open_candidate_over_conditional(self) -> None:
        open_big = self._result(
            "wikimedia", "San Francisco earthquake and fire, April 18, 1906.webm",
            "https://commons.wikimedia.org/wiki/File:Fire.webm", "https://upload.wikimedia.org/fire.webm",
            "Public domain", 1920, 1080, duration=757, size_bytes=200 * 1024 * 1024,
        )
        open_small = self._result(
            "wikimedia", "San Francisco earthquake 1906 newsreel",
            "https://commons.wikimedia.org/wiki/File:Newsreel.webm", "https://upload.wikimedia.org/newsreel.webm",
            "CC BY 4.0", 1280, 720, duration=60, size_bytes=5 * 1024 * 1024,
            license_url="https://creativecommons.org/licenses/by/4.0/",
        )
        conditional = self._result(
            "archive", "San Francisco earthquake 1906 DEW attack",
            "https://archive.org/details/dew-attack", "https://archive.org/download/dew-attack/film.mp4",
            "CC BY-NC-ND 4.0", 1920, 1080, duration=60, size_bytes=2 * 1024 * 1024,
        )
        open_payload = {
            "query": "1906 San Francisco earthquake", "kind": "video",
            "results": [open_big, open_small, conditional], "errors": [],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value=open_payload
        ), mock.patch.object(sa, "download_open_result") as downloader:
            payload = sa.run_find(
                "1906 San Francisco earthquake", sources=["wikimedia", "archive"], kind="video",
                download_open_n=1, total_mb=50, min_height=480, dry_run=True,
                out_dir=str(Path(tmp) / "out"), allow_install=False,
            )
        downloader.assert_not_called()
        self.assertEqual(len(payload["plan"]), 1)
        planned = payload["plan"][0]
        self.assertEqual(planned["source"], "wikimedia")
        self.assertEqual(planned["url"], "https://commons.wikimedia.org/wiki/File:Newsreel.webm")
        self.assertEqual(planned["projected_bytes"], 5 * 1024 * 1024)
        skip_by_url = {skip.get("url"): skip for skip in payload["download_skips"]}
        self.assertEqual(skip_by_url["https://commons.wikimedia.org/wiki/File:Fire.webm"]["reason"], "total_budget")
        self.assertEqual(skip_by_url["https://archive.org/details/dew-attack"]["reason"], "license_tier")
        self.assertEqual(payload["open"]["skipped_license_tier"], 1)

    def test_open_conditional_and_unknown_tiers_require_allow_conditional(self) -> None:
        conditional = self._result(
            "archive", "San Francisco earthquake 1906 conditional clip",
            "https://archive.org/details/conditional", "https://archive.org/download/conditional/film.mp4",
            "CC BY-NC-ND 4.0", 1920, 1080, duration=40, size_bytes=3 * 1024 * 1024,
        )
        unknown = self._result(
            "archive", "San Francisco earthquake 1906 unknown clip",
            "https://archive.org/details/unknown", "https://archive.org/download/unknown/film.mp4",
            "unknown — check the item page", 1920, 1080, duration=40, size_bytes=2 * 1024 * 1024,
        )
        open_payload = {
            "query": "1906 San Francisco earthquake", "kind": "video",
            "results": [conditional, unknown], "errors": [],
        }
        def fresh_payload(*args, **kwargs):
            return json.loads(json.dumps(open_payload))

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", side_effect=fresh_payload
        ), mock.patch.object(sa, "download_open_result") as downloader:
            blocked = sa.run_find(
                "1906 San Francisco earthquake", sources=["archive"], kind="video",
                download_open_n=2, min_height=480, dry_run=True,
                out_dir=str(Path(tmp) / "blocked"), allow_install=False,
            )
            allowed = sa.run_find(
                "1906 San Francisco earthquake", sources=["archive"], kind="video",
                download_open_n=2, min_height=480, dry_run=True, allow_conditional=True,
                out_dir=str(Path(tmp) / "allowed"), allow_install=False,
            )
        downloader.assert_not_called()
        self.assertEqual(blocked["plan"], [])
        self.assertEqual(blocked["open"]["skipped_license_tier"], 2)
        tiers = {item["page_url"]: item["download_skipped"]["license_tier"] for item in blocked["open"]["results"]}
        self.assertEqual(tiers["https://archive.org/details/conditional"], "conditional")
        self.assertEqual(tiers["https://archive.org/details/unknown"], "unknown")
        self.assertTrue(any("--allow-conditional" in reason for skip in blocked["download_skips"] for reason in skip["reasons"]))
        self.assertEqual(len(allowed["plan"]), 2)
        self.assertNotIn("skipped_license_tier", allowed["open"])
        self.assertTrue(allowed["open"]["allow_conditional"])
        # Non-dry-run report names the licence gate clearly when no open-tier item exists.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa.scout, "scout", return_value={
                "query": "1906 San Francisco earthquake", "kind": "video",
                "results": [dict(conditional)], "errors": [],
            }
        ), mock.patch.object(sa, "download_open_result") as dl2:
            failed = sa.run_find(
                "1906 San Francisco earthquake", sources=["archive"], kind="video",
                download_open_n=1, min_height=480,
                out_dir=str(Path(tmp) / "failed"), allow_install=False,
            )
        dl2.assert_not_called()
        self.assertEqual(failed["downloads"], [])
        self.assertTrue(any(
            "--allow-conditional" in str(error.get("message") or "")
            for error in failed["download_errors"]
        ))

class FindBudgetDryRunTests(unittest.TestCase):
    def test_dry_run_plans_selections_and_projected_sizes_without_fetching(self) -> None:
        open_item = {
            "source": "wikimedia", "kind": "video",
            "title": "Lewis Hamilton polo clip",
            "page_url": "https://commons.wikimedia.org/wiki/File:Polo.webm",
            "media_url": "https://upload.wikimedia.org/polo.webm",
            "license": "Public domain", "width": 1920, "height": 1080, "duration": 60,
            "size_bytes": 200 * 1024 * 1024,
        }
        raw = [{
            "id": "dry00000001", "title": "Lewis Hamilton Onboard Pole Lap",
            "channel": "FORMULA 1", "verified": True,
            "duration": 60, "views": 100, "width": 1920, "height": 1080,
            "url": "https://www.youtube.com/watch?v=dry00000001",
        }]
        open_payload = {"query": "Lewis Hamilton", "kind": "video", "results": [open_item], "errors": []}
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(raw[0])]
            ), mock.patch.object(sa.scout, "scout", return_value=open_payload), mock.patch.object(
                sa, "download_via_ytdlp"
            ) as youtube_downloader, mock.patch.object(sa, "download_open_result") as open_downloader:
                payload = sa.run_find(
                    "Lewis Hamilton", angles_arg="onboard",
                    sources=["youtube", "wikimedia"], kind="video", per_angle=1,
                    download_n=1, download_open_n=1, dry_run=True,
                    out_dir=str(out_dir), allow_install=False,
                )
            youtube_downloader.assert_not_called()
            open_downloader.assert_not_called()
            self.assertFalse(out_dir.exists())
            self.assertFalse((out_dir / "sources.json").exists())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["downloads"], [])
        self.assertEqual(len(payload["plan"]), 2)
        sources = {item["source"] for item in payload["plan"]}
        self.assertEqual(sources, {"youtube", "wikimedia"})
        open_plan = next(item for item in payload["plan"] if item["source"] == "wikimedia")
        self.assertEqual(open_plan["projected_bytes"], 200 * 1024 * 1024)
        youtube_plan = next(item for item in payload["plan"] if item["source"] == "youtube")
        self.assertGreater(youtube_plan["projected_bytes"], 0)
        self.assertTrue(payload["budget"]["projected"])
        self.assertEqual(
            payload["projected_total_bytes"], 200 * 1024 * 1024 + youtube_plan["projected_bytes"]
        )
        json.dumps(payload)
        markdown = sa.render_find_markdown(payload)
        self.assertIn("### Dry run — projected downloads (2)", markdown)
        self.assertIn("Projected total:", markdown)
        self.assertIn("nothing was downloaded", markdown)
        self.assertIn("projected 200.0 MB", markdown)

    def test_total_budget_skips_projected_over_budget_candidate_with_bytes(self) -> None:
        raw = [
            {
                "id": "long0000001", "title": "Lewis Hamilton Onboard Pole Lap Long",
                "channel": "FORMULA 1", "verified": True,
                "duration": 1800, "views": 100, "width": 1920, "height": 1080,
                "url": "https://www.youtube.com/watch?v=long0000001",
            },
            {
                "id": "short000002", "title": "Lewis Hamilton Onboard Pole Lap Short",
                "channel": "FORMULA 1", "verified": True,
                "duration": 60, "views": 90, "width": 1920, "height": 1080,
                "url": "https://www.youtube.com/watch?v=short000002",
            },
        ]
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            downloaded.append(url)
            name = "short.mp4"
            return {
                "entry": {
                    "file": name,
                    "source_url": url,
                    "title": "Lewis Hamilton Onboard Pole Lap Short",
                    "publisher": "FORMULA 1", "creator": "FORMULA 1",
                    "license": sa.NO_LICENSE, "license_url": None,
                    "rights_note": sa.RIGHTS_NOTE, "section": None,
                    "method": "yt-dlp", "downloaded_at": "2026-12-21T00:00:00Z",
                    "bytes": 100,
                },
                "path": str(Path(target_dir) / name),
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            sa, "find_ytdlp", return_value="/fake/yt-dlp"
        ), mock.patch.object(sa, "yt_search", return_value=[dict(item) for item in raw]), mock.patch.object(
            sa, "download_via_ytdlp", side_effect=fake_download
        ):
            payload = sa.run_find(
                "Lewis Hamilton", angles_arg="onboard", sources=["youtube"], per_angle=2,
                download_n=2, min_confidence=0.0, total_mb=50,
                out_dir=str(Path(tmp) / "out"), allow_install=False,
            )
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=short000002"])
        self.assertEqual(len(payload["downloads"]), 1)
        budget_skips = payload["budget"]["skips"]
        self.assertEqual(len(budget_skips), 1)
        skip = budget_skips[0]
        self.assertEqual(skip["reason"], "total_budget")
        self.assertEqual(skip["limit_type"], "total_mb")
        self.assertEqual(skip["limit"], 50)
        self.assertEqual(skip["url"], "https://www.youtube.com/watch?v=long0000001")
        self.assertGreater(skip["projected_bytes"], 50 * 1024 * 1024)
        self.assertIn("--total-mb 50", skip["message"])
        self.assertTrue(any(item.get("reason") == "total_budget" for item in payload["download_skips"]))
        long_candidate = next(
            cand for cand in payload["angles"][0]["candidates"] if cand["id"] == "long0000001"
        )
        self.assertEqual(long_candidate["download_skipped"]["reason"], "total_budget")
        self.assertEqual(long_candidate["download_skipped"]["projected_bytes"], skip["projected_bytes"])
        self.assertEqual(payload["budget"]["total_mb"], 50)
        self.assertEqual(payload["budget"]["used_bytes"], 100)
        self.assertIn("projected", sa.render_find_markdown(payload))

    def test_section_collision_suffix_is_a_new_manifest_asset(self) -> None:
        def entry(name):
            return {
                "file": name,
                "source_url": "https://example.test/video.mp4",
                "direct_url": "https://example.test/video.mp4",
                "title": "Section clip",
                "publisher": "example.test",
                "creator": "example.test",
                "license": sa.NO_LICENSE,
                "license_url": None,
                "rights_note": sa.RIGHTS_NOTE,
                "section": "00:00:01-00:00:02",
                "method": "partial-mp4",
                "downloaded_at": "2026-12-21T00:00:00Z",
                "bytes": 10,
                "angle": None,
                "shot": None,
            }

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            first_name = "clip [00.00.01-00.00.02].mp4"
            second_name = "clip [00.00.01-00.00.02] (2).mp4"
            sa.write_manifest(out, [entry(first_name)])
            sa.write_manifest(out, [entry(second_name)])
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual([asset["file"] for asset in manifest["assets"]], [first_name, second_name])
            updated = entry(second_name)
            updated["title"] = "Updated second clip"
            sa.write_manifest(out, [updated])
            manifest = json.loads((out / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["assets"]), 2)
            self.assertEqual(manifest["assets"][1]["title"], "Updated second clip")


if __name__ == "__main__":
    unittest.main()

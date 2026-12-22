#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Tests for the evaluation harness, dataset and offline fixtures (no network)."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_evals  # noqa: E402

CASES_PATH = ROOT / "evals" / "cases.jsonl"
FIXTURES_PATH = ROOT / "evals" / "fixtures" / "offline_results.json"


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = run_evals.load_cases(CASES_PATH)
        cls.fixtures = run_evals.load_fixtures(FIXTURES_PATH)

    def test_has_at_least_50_diverse_cases_with_required_fields(self) -> None:
        self.assertGreaterEqual(len(self.cases), 50)
        ids = [case["id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for case in self.cases:
            for key in run_evals.REQUIRED_CASE_KEYS:
                self.assertIn(key, case, case["id"])
            self.assertIsInstance(case["aliases"], list, case["id"])
            self.assertIsInstance(case["forbidden_terms"], list, case["id"])
            self.assertIsInstance(case["expected_sources"], list, case["id"])
            self.assertIsInstance(case["live_needed"], bool, case["id"])
            self.assertTrue(case["expected_sources"], case["id"])
            if case["live_needed"]:
                self.assertTrue(case["aliases"], case["id"])
                self.assertTrue(case["expected_subject"] in (case["subject"], case["subject"].replace("'s", "")) or case["expected_subject"], case["id"])

    def test_categories_and_behaviours_cover_the_brief(self) -> None:
        categories = {case["category"] for case in self.cases}
        for required in (
            "motorsport",
            "cricket",
            "football",
            "american-football",
            "rugby",
            "basketball",
            "niche-sport",
            "launches",
            "archives",
            "people",
            "products",
            "places",
            "non-english",
            "no-result",
            "multi-angle",
            "embedded-pages",
            "downloads",
            "research-guard",
            "open-licensing",
            "quality-filter",
            "confidence-gate",
        ):
            self.assertIn(required, categories)
        behaviours = {case["expected_behavior"] for case in self.cases}
        for required in (
            "find_plain",
            "find_grouped",
            "find_best_shots_auto",
            "find_open_only",
            "no_result_graceful",
            "embedded_static",
            "embedded_js",
            "embedded_iframe",
            "embedded_empty",
            "direct_download",
            "section_download",
            "section_missing_tools",
        ):
            self.assertIn(required, behaviours)
        # Sport codes are distinct categories and there are multiple cases in each.
        for sport in ("motorsport", "cricket", "football", "american-football", "rugby", "basketball"):
            count = sum(1 for case in self.cases if case["category"] == sport)
            self.assertGreaterEqual(count, 3, sport)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "niche-sport"), 4)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "non-english"), 4)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "no-result"), 3)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "research-guard"), 3)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "open-licensing"), 2)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "quality-filter"), 2)
        self.assertGreaterEqual(sum(1 for case in self.cases if case["category"] == "confidence-gate"), 2)
        # Regression-guard cases are opt-in; the bounded default live subset stays at 10.
        for category in ("research-guard", "open-licensing", "quality-filter", "confidence-gate"):
            self.assertTrue(
                all(not case.get("live_default") for case in self.cases if case["category"] == category),
                category,
            )

    def test_best_shots_and_grouped_cases_declare_cli_behaviour(self) -> None:
        best = [case for case in self.cases if case["expected_behavior"] == "find_best_shots_auto"]
        self.assertGreaterEqual(len(best), 2)
        for case in best:
            self.assertTrue(case["subject"].lower().endswith(("best shots", "top moments")))
            self.assertEqual(case["expected_pack"], "generic")
            self.assertEqual(case["expected_subject"], "Lewis Hamilton" if "hamilton" in case["id"].lower() else "Serena Williams")
            self.assertEqual(case["query_flags"], [])
        grouped = [case for case in self.cases if case["expected_behavior"] == "find_grouped"]
        self.assertGreaterEqual(len(grouped), 3)
        for case in grouped:
            self.assertGreaterEqual(len(case["expected_angles"]), 3, case["id"])
            self.assertTrue(case["query_flags"], case["id"])
        # The cricket case exercises custom --angles while the others exercise --pack.
        self.assertTrue(any("--angles" in case["query_flags"] for case in grouped))
        self.assertTrue(any("--pack" in case["query_flags"] for case in grouped))
        for case in [c for c in self.cases if c["expected_behavior"] == "find_open_only"]:
            self.assertIn("--sources", case["query_flags"], case["id"])
            self.assertNotIn("youtube", case["live_sources"] if "live_sources" in case else [])
            self.assertTrue(all(source != "youtube" for source in case["expected_sources"]))

    def test_live_defaults_are_bounded_and_representative(self) -> None:
        defaults = [case for case in self.cases if case.get("live_default")]
        self.assertGreaterEqual(len(defaults), 8)
        self.assertLessEqual(len(defaults), 15)
        self.assertEqual(len(defaults), 10)
        self.assertTrue(all(case["live_needed"] for case in defaults))
        categories = {case["category"] for case in defaults}
        for expected in ("multi-angle", "cricket", "football", "rugby", "niche-sport", "launches", "archives", "people", "non-english", "no-result"):
            self.assertIn(expected, categories)
        self.assertEqual(len([case for case in defaults if case["expected_behavior"] == "no_result_graceful"]), 1)

    def test_fixtures_cover_every_case_and_contain_no_real_media(self) -> None:
        results = self.fixtures["results"]
        self.assertEqual(set(results), {case["id"] for case in self.cases})
        self.assertIn("NOT live measurements", self.fixtures["note"])
        for case in self.cases:
            result = results[case["id"]]
            self.assertIn("status", result, case["id"])
            self.assertIn("candidates", result, case["id"])
            for candidate in result.get("candidates") or []:
                url = candidate.get("url") or ""
                self.assertTrue(url == "" or url.startswith("https://example.invalid/"), (case["id"], url))
        for path in (ROOT / "evals").rglob("*"):
            if path.is_file():
                self.assertNotIn(path.suffix.lower(), {".mp4", ".webm", ".mov", ".mkv", ".mp3", ".wav", ".jpg", ".jpeg", ".png", ".gif"}, str(path))

    def test_entity_cases_have_distinct_aliases_and_forbidden_terms(self) -> None:
        for case in self.cases:
            aliases_lower = {alias.lower() for alias in case["aliases"]}
            forbidden_lower = {term.lower() for term in case["forbidden_terms"]}
            self.assertFalse(aliases_lower & forbidden_lower, case["id"])
            if case["live_needed"] and case["expected_behavior"] != "no_result_graceful":
                self.assertTrue(case["forbidden_terms"], f"{case['id']} should guard against a wrong entity")


class ScorerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scorer = run_evals.HeuristicEntityScorer()
        self.case = {
            "expected_entity": "Lionel Messi",
            "aliases": ["Messi", "Lionel Messi", "Argentina"],
            "forbidden_terms": ["Cristiano Ronaldo", "Portugal"],
        }

    def test_alias_match_is_usable(self) -> None:
        verdict = self.scorer.score(self.case, {"title": "Lionel Messi 2022 World Cup Final Highlights"})
        self.assertTrue(verdict["usable"])
        self.assertFalse(verdict["wrong_entity"])

    def test_forbidden_term_without_exact_entity_is_wrong(self) -> None:
        verdict = self.scorer.score(self.case, {"title": "Cristiano Ronaldo vs Argentina"})
        self.assertTrue(verdict["wrong_entity"])
        self.assertFalse(verdict["usable"])

    def test_forbidden_term_with_exact_entity_survives_head_to_head(self) -> None:
        verdict = self.scorer.score(self.case, {"title": "Lionel Messi vs Cristiano Ronaldo: El Clasico"})
        self.assertTrue(verdict["usable"])
        self.assertFalse(verdict["wrong_entity"])

    def test_unrelated_candidate_is_neither_usable_nor_wrong(self) -> None:
        verdict = self.scorer.score(self.case, {"title": "Cricket World Cup final highlights"})
        self.assertFalse(verdict["usable"])
        self.assertFalse(verdict["wrong_entity"])

    def test_normalisation_handles_accents_case_and_curly_apostrophes(self) -> None:
        case = {
            "expected_entity": "Tour de France 2024",
            "aliases": ["Pogacar", "etape 21", "contre-la-montre"],
            "forbidden_terms": ["Vuelta"],
        }
        self.assertTrue(self.scorer.score(case, {"title": "Tour de France 2024 - ÉTAPE 21 : Nice / Monaco"})["usable"])
        self.assertTrue(self.scorer.score(case, {"title": "Victoire de Pogačar sur le contre-la-montre"})["usable"])
        word_case = {
            "expected_entity": "PWHL Walter Cup 2024",
            "aliases": ["PWHL", "Walter Cup 2024"],
            "forbidden_terms": ["men's"],
        }
        # "women's" must not trigger the forbidden term "men's".
        verdict = self.scorer.score(word_case, {"title": "PWHL: women's hockey history, Walter Cup 2024"})
        self.assertTrue(verdict["usable"])
        self.assertFalse(verdict["wrong_entity"])
        self.assertTrue(self.scorer.score(word_case, {"title": "Men's Walter Cup 2024"})["wrong_entity"])

    def test_cjk_aliases_match_without_spaces(self) -> None:
        case = {
            "expected_entity": "甲子園 2024 高校野球 決勝",
            "aliases": ["甲子園", "高校野球", "京都国際"],
            "forbidden_terms": ["MLB"],
        }
        self.assertTrue(self.scorer.score(case, {"title": "【2024夏】全国高校野球選手権 決勝 京都国際×関東第一"})["usable"])
        self.assertTrue(self.scorer.score(case, {"title": "MLB 2024 開幕戦"})["wrong_entity"])

    def test_plugin_scorer_supports_dict_bool_and_path_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "custom_scorer.py"
            plugin.write_text(
                "def score_candidate(case, candidate):\n"
                "    if 'BANNED' in candidate.get('title', ''):\n"
                "        return {'usable': False, 'wrong_entity': True, 'reason': 'banned'}\n"
                "    return {'usable': True, 'wrong_entity': False, 'reason': 'plugin says yes'}\n"
                "def bool_scorer(case, candidate):\n"
                "    return 'ok' in candidate.get('title', '').lower()\n",
                encoding="utf-8",
            )
            scorer = run_evals.load_scorer(str(plugin))
            self.assertIn("custom_scorer.py", scorer.name)
            self.assertTrue(scorer.score(self.case, {"title": "anything"})["usable"])
            self.assertTrue(scorer.score(self.case, {"title": "BANNED clip"})["wrong_entity"])
            bool_plugin = run_evals.load_scorer(str(plugin) + ":bool_scorer")
            self.assertTrue(bool_plugin.score(self.case, {"title": "OK clip"})["usable"])
            self.assertFalse(bool_plugin.score(self.case, {"title": "nope"})["usable"])
            broken = run_evals.PluginScorer(lambda case, candidate: "not-a-bool-or-dict", "broken")
            with self.assertRaises(TypeError):
                broken.score(self.case, {"title": "x"})
            with self.assertRaises(SystemExit):
                run_evals.load_scorer(str(Path(tmp) / "does-not-exist.py"))
        self.assertEqual(run_evals.load_scorer(None).name, "heuristic-keyword-v1")

    def test_candidate_height_resolution_and_license_classification(self) -> None:
        self.assertEqual(run_evals.candidate_height({"height": 1080}), 1080)
        self.assertEqual(run_evals.candidate_height({"resolution": "640x480"}), 480)
        self.assertEqual(run_evals.candidate_height({"resolution": "1080p"}), 1080)
        self.assertEqual(run_evals.candidate_height({"formats": [{"height": 360}, {"height": 1080}]}), 1080)
        self.assertIsNone(run_evals.candidate_height({"title": "no resolution"}))

        open_license = run_evals.candidate_license_info({"license": "Public domain"})
        self.assertEqual(open_license["class"], "open")
        self.assertTrue(open_license["known"])
        pdm = run_evals.candidate_license_info({"license_spdx": "PDM-1.0"})
        self.assertEqual(pdm["class"], "open")
        cc0 = run_evals.candidate_license_info({"license": "CC0 1.0"})
        self.assertEqual(cc0["class"], "open")
        conditional = run_evals.candidate_license_info({"license": "CC BY-SA 4.0"})
        self.assertEqual(conditional["class"], "conditional")
        self.assertTrue(conditional["known"])
        platform = run_evals.candidate_license_info(
            {"license": "standard YouTube licence / not detected"}
        )
        self.assertEqual(platform["class"], "platform")
        self.assertFalse(platform["known"])
        unknown = run_evals.candidate_license_info({"license": "unknown - check the item page"})
        self.assertEqual(unknown["class"], "unknown")
        self.assertFalse(unknown["known"])

    def test_research_guard_catches_misresolution_and_off_topic_homepage(self) -> None:
        case = {
            "id": "news", "category": "research-guard", "expected_behavior": "find_plain",
            "expected_subject": "Tel Aviv protests December 2026", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "Tel Aviv protests December 2026",
            "aliases": ["Tel Aviv protests"], "forbidden_terms": ["Hapoel", "football club"],
            "research_guard": {
                "forbidden_terms": ["Hapoel", "football", "soccer"],
                "require_subject_terms": ["Tel Aviv"],
            },
        }
        clean = {
            "status": "ok", "exit_code": 0, "candidates": [
                {"title": "Tel Aviv protests: crowds in the streets", "source": "youtube"}
            ], "errors": [],
            "observed": {
                "subject": "Tel Aviv protests December 2026", "pack": None,
                "angle_names": ["general"],
                "research_entity": {"name": None, "resolved": False},
                "research_candidates": [],
            },
        }
        row = run_evals.evaluate_case(case, clean, self.scorer)
        self.assertTrue(row["research_guard_ok"])
        self.assertTrue(row["behavior_ok"])

        misresolved = dict(
            clean,
            candidates=[
                {"title": "Hapoel Tel Aviv players volunteer at farm", "source": "youtube"}
            ],
            observed={
                "subject": "Tel Aviv protests December 2026", "pack": None,
                "angle_names": ["general"],
                "research_entity": {
                    "name": "Hapoel Tel Aviv F.C.",
                    "description": "Association football club in Israel",
                    "resolved": True,
                },
                "research_candidates": [
                    {
                        "title": "Hapoel Tel Aviv players volunteer at farm",
                        "found_on": "https://example.invalid/htafc/",
                        "official": True,
                        "downloadable": True,
                    }
                ],
            },
        )
        bad = run_evals.evaluate_case(case, misresolved, self.scorer)
        self.assertFalse(bad["research_guard_ok"])
        self.assertFalse(bad["behavior_ok"])
        self.assertIn("Hapoel", bad["behavior_reason"])
        self.assertTrue(bad["wrong_entity_top3"])

        # Generic b-roll query must not resolve to an encyclopedic entity.
        generic_case = {
            "id": "broll", "category": "research-guard", "expected_behavior": "find_plain",
            "expected_subject": "rainy city street b-roll", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "rainy city street",
            "aliases": ["rainy city street"], "forbidden_terms": ["list of songs"],
            "research_guard": {"forbid_entity_resolution": True, "forbidden_terms": ["list of songs"]},
        }
        generic_bad = dict(
            clean,
            observed={
                "subject": "rainy city street b-roll", "pack": None, "angle_names": ["general"],
                "research_entity": {
                    "name": "List of songs about New York City", "resolved": True
                },
                "research_candidates": [],
            },
        )
        bad_generic = run_evals.evaluate_case(generic_case, generic_bad, self.scorer)
        self.assertFalse(bad_generic["research_guard_ok"])
        self.assertFalse(bad_generic["behavior_ok"])

        # Off-topic downloadable homepage media from a research candidate.
        apollo_case = {
            "id": "apollo", "category": "research-guard", "expected_behavior": "find_plain",
            "expected_subject": "Apollo 11 Moon landing", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "Apollo 11 Moon landing",
            "aliases": ["Apollo 11", "Moon landing"], "forbidden_terms": ["Dragonfly", "Mars"],
            "research_guard": {
                "forbidden_terms": ["Dragonfly", "rotorcraft", "Mars"],
                "require_subject_terms": ["Apollo"],
                "forbid_homepage_media": True,
            },
        }
        apollo_bad = dict(
            clean,
            candidates=[{"title": "Apollo 11 Moon landing highlights", "source": "archive"}],
            observed={
                "subject": "Apollo 11 Moon landing", "pack": None, "angle_names": ["general"],
                "research_entity": {"name": "Apollo 11", "description": "NASA mission", "resolved": True},
                "research_candidates": [
                    {
                        "title": "NASA Dragonfly rotorcraft over dunes",
                        "found_on": "https://example.invalid/nasa/",
                        "official": False,
                        "downloadable": True,
                    }
                ],
            },
        )
        bad_apollo = run_evals.evaluate_case(apollo_case, apollo_bad, self.scorer)
        self.assertFalse(bad_apollo["research_guard_ok"])
        self.assertFalse(bad_apollo["behavior_ok"])
        self.assertIn("Dragonfly", bad_apollo["research_guard_reason"])

    def test_quality_gate_catches_low_resolution_and_blur_cards(self) -> None:
        case = {
            "id": "quality", "category": "quality-filter", "expected_behavior": "find_plain",
            "expected_subject": "F1 2026 Abu Dhabi GP podium", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "F1 2026 Abu Dhabi GP podium",
            "aliases": ["Abu Dhabi", "podium"], "forbidden_terms": ["2025"],
            "min_height": 1080,
            "quality_forbidden_terms": ["blurred", "explainer"],
            "require_top_quality": True,
        }
        base_observed = {
            "subject": "F1 2026 Abu Dhabi GP podium", "pack": None, "angle_names": ["general"]
        }
        low_res = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": base_observed,
            "candidates": [
                {"title": "Abu Dhabi podium 2026", "source": "youtube", "height": 480},
                {"title": "Abu Dhabi podium ceremony 2026", "source": "youtube", "height": 1080},
            ],
        }
        row = run_evals.evaluate_case(case, low_res, self.scorer)
        self.assertFalse(row["quality_ok"])
        self.assertFalse(row["behavior_ok"])
        self.assertIn("height 480", row["quality_reason"])
        self.assertEqual(row["top_pick_height"], 480)
        self.assertTrue(row["top3_usable"])

        blur = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": base_observed,
            "candidates": [
                {
                    "title": "Abu Dhabi podium 2026",
                    "snippet": "Static BLURRED TO AVOID COPYRIGHT ISSUES card with channel branding",
                    "source": "youtube",
                    "height": 1080,
                }
            ],
        }
        blur_row = run_evals.evaluate_case(case, blur, self.scorer)
        self.assertFalse(blur_row["quality_ok"])
        self.assertFalse(blur_row["behavior_ok"])
        self.assertIn("quality term", blur_row["quality_reason"])
        self.assertIn("blurred", blur_row["top_pick_quality_reason"])

        parsed_resolution = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": base_observed,
            "candidates": [
                {"title": "Abu Dhabi podium 2026", "source": "archive", "resolution": "640x360"}
            ],
        }
        parsed_row = run_evals.evaluate_case(case, parsed_resolution, self.scorer)
        self.assertFalse(parsed_row["quality_ok"])
        self.assertIn("height 360", parsed_row["quality_reason"])

        good = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": base_observed,
            "candidates": [
                {
                    "title": "Abu Dhabi podium ceremony 2026",
                    "source": "youtube",
                    "height": 1080,
                },
                {"title": "Abu Dhabi podium 2026", "source": "youtube", "height": 720},
            ],
        }
        good_row = run_evals.evaluate_case(case, good, self.scorer)
        self.assertTrue(good_row["quality_ok"])
        self.assertTrue(good_row["behavior_ok"])
        self.assertEqual(good_row["low_quality_top3_count"], 1)

    def test_license_ordering_catches_unknown_above_known_and_known_required(self) -> None:
        case = {
            "id": "open-order", "category": "open-licensing", "expected_behavior": "find_open_only",
            "expected_subject": "1906 San Francisco earthquake archive film", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "1906 San Francisco earthquake",
            "aliases": ["San Francisco", "1906", "earthquake"], "forbidden_terms": ["1989"],
            "licence_ordering": {"expected_top": "known", "forbid_unknown_above_known": True},
        }
        observed = {
            "subject": "1906 San Francisco earthquake archive film", "pack": None,
            "angle_names": ["general"], "sources": ["wikimedia", "archive"],
        }
        wrong_order = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "1906 San Francisco earthquake survivors reunite 1978",
                    "source": "archive",
                    "license": "unknown - check the item page",
                },
                {
                    "title": "San Francisco Earthquake Damage 1906",
                    "source": "wikimedia",
                    "license": "Public domain",
                },
            ],
        }
        bad = run_evals.evaluate_case(case, wrong_order, self.scorer)
        self.assertFalse(bad["license_order_ok"])
        self.assertFalse(bad["behavior_ok"])
        self.assertIn("unknown", bad["license_order_reason"])
        self.assertEqual(bad["license_top_class"], "unknown")

        right_order = dict(wrong_order, candidates=list(reversed(wrong_order["candidates"])))
        good = run_evals.evaluate_case(case, right_order, self.scorer)
        self.assertTrue(good["license_order_ok"])
        self.assertTrue(good["behavior_ok"])

        open_only_case = dict(
            case, licence_ordering={"expected_top": "open", "forbid_unknown_above_known": True}
        )
        cc_only = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "San Francisco 1906 earthquake aftermath",
                    "source": "wikimedia",
                    "license": "CC BY-SA 4.0",
                }
            ],
        }
        cc_row = run_evals.evaluate_case(open_only_case, cc_only, self.scorer)
        self.assertFalse(cc_row["license_order_ok"])
        self.assertFalse(cc_row["behavior_ok"])

        no_known = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "San Francisco 1906 earthquake newsreel",
                    "source": "archive",
                    "license": "unknown - check the item page",
                }
            ],
        }
        none_row = run_evals.evaluate_case(case, no_known, self.scorer)
        self.assertFalse(none_row["license_order_ok"])
        self.assertIn("no open/CC licensed candidate", none_row["license_order_reason"])

    def test_confidence_gate_blocks_low_confidence_and_allows_high_confidence(self) -> None:
        base_case = {
            "id": "gate", "category": "confidence-gate", "expected_behavior": "find_plain",
            "expected_subject": "Kerch Bridge strike December 2026", "expected_pack": None,
            "expected_angles": ["general"], "expected_entity": "Kerch Bridge strike December 2026",
            "aliases": ["Kerch Bridge"], "forbidden_terms": ["Megalodon"],
            "min_height": 1080,
            "quality_forbidden_terms": ["commentary"],
            "min_confidence": 0.6,
        }
        observed = {
            "subject": "Kerch Bridge strike December 2026", "pack": None, "angle_names": ["general"]
        }
        block_case = dict(base_case, auto_download_expectation="block")
        low_conf = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "Kerch Bridge strike commentary",
                    "snippet": "Talking-head commentary with stills",
                    "source": "youtube",
                    "height": 1080,
                    "confidence": 0.161,
                }
            ],
        }
        blocked = run_evals.evaluate_case(block_case, low_conf, self.scorer)
        self.assertTrue(blocked["auto_download_gate_ok"])
        self.assertIsNone(blocked["auto_download_selected"])
        self.assertTrue(blocked["behavior_ok"])

        # A high-confidence candidate would be auto-selected and must fail a block expectation.
        high_conf_bad = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "Kerch Bridge strike footage",
                    "source": "youtube",
                    "height": 1080,
                    "confidence": 0.82,
                }
            ],
        }
        bad_block = run_evals.evaluate_case(block_case, high_conf_bad, self.scorer)
        self.assertFalse(bad_block["auto_download_gate_ok"])
        self.assertFalse(bad_block["behavior_ok"])
        self.assertEqual(bad_block["auto_download_selected"]["confidence"], 0.82)
        self.assertIn("would auto-select", bad_block["auto_download_gate_reason"])

        allow_case = dict(base_case, auto_download_expectation="allow")
        allowed = run_evals.evaluate_case(allow_case, high_conf_bad, self.scorer)
        self.assertTrue(allowed["auto_download_gate_ok"])
        self.assertTrue(allowed["behavior_ok"])
        self.assertEqual(allowed["auto_download_selected"]["title"], "Kerch Bridge strike footage")

        # Low confidence under an allow expectation fails calibration/gating.
        bad_allow = run_evals.evaluate_case(allow_case, low_conf, self.scorer)
        self.assertFalse(bad_allow["auto_download_gate_ok"])
        self.assertFalse(bad_allow["behavior_ok"])
        self.assertIn("min_confidence", bad_allow["auto_download_gate_reason"])

        # A high-confidence but quality-bad candidate is also blocked by the gate.
        quality_bad = {
            "status": "ok", "exit_code": 0, "errors": [], "observed": observed,
            "candidates": [
                {
                    "title": "Kerch Bridge strike commentary",
                    "snippet": "Commentary with stills",
                    "source": "youtube",
                    "height": 1080,
                    "confidence": 0.9,
                }
            ],
        }
        quality_blocked = run_evals.evaluate_case(block_case, quality_bad, self.scorer)
        self.assertTrue(quality_blocked["auto_download_gate_ok"])
        self.assertIsNone(quality_blocked["auto_download_selected"])


class BehaviourAndPayloadTests(unittest.TestCase):
    def test_candidates_from_find_payload_round_robins_angles_then_open(self) -> None:
        payload = {
            "angles": [
                {"name": "onboard", "candidates": [{"title": "onboard 1", "url": "u1"}, {"title": "onboard 2", "url": "u2"}]},
                {"name": "overtakes", "candidates": [{"title": "overtake 1", "url": "u3"}]},
            ],
            "open": {
                "results": [
                    {"source": "wikimedia", "kind": "image", "title": "open 1", "page_url": "p1", "author": "A", "license": "CC BY 4.0"}
                ]
            },
        }
        candidates = run_evals.candidates_from_find_payload(payload)
        self.assertEqual([item["title"] for item in candidates], ["onboard 1", "overtake 1", "onboard 2", "open 1"])
        self.assertEqual(candidates[0]["source"], "youtube")
        self.assertEqual(candidates[0]["angle"], "onboard")
        self.assertEqual(candidates[-1]["source"], "wikimedia")
        self.assertIn("CC BY 4.0", candidates[-1]["snippet"])
        observed = run_evals.observed_from_find_payload({"subject": "S", "pack": None, "angles": payload["angles"], "sources": ["youtube"]})
        self.assertEqual(observed["angle_names"], ["onboard", "overtakes"])
        self.assertEqual(observed["subject"], "S")

    def test_candidates_from_find_payload_passes_through_quality_license_and_research(self) -> None:
        payload = {
            "subject": "Apollo 11 Moon landing",
            "pack": None,
            "angles": [
                {
                    "name": "general",
                    "candidates": [
                        {
                            "title": "Apollo 11 moonwalk",
                            "url": "https://example.invalid/youtube/apollo",
                            "channel": "Mock",
                            "height": 1080,
                            "resolution": "1920x1080",
                            "confidence": 0.81,
                            "license": "standard YouTube licence / not detected",
                            "license_scope": "platform-metadata",
                            "license_source": "yt-dlp",
                            "signals": [{"label": "verified channel", "weight": 1.2}],
                        }
                    ],
                }
            ],
            "open": {
                "results": [
                    {
                        "source": "wikimedia",
                        "kind": "video",
                        "title": "Apollo 11 landing",
                        "page_url": "https://example.invalid/wikimedia/apollo",
                        "mysql": "ignore",
                        "height": 1080,
                        "license": "Public domain",
                        "license_scope": "media-level",
                        "license_confidence": "high",
                        "license_source": "open-source:wikimedia",
                    }
                ]
            },
            "research": {
                "entity": {"name": "Apollo 11", "description": "NASA mission", "resolved": True},
                "candidates": [
                    {
                        "title": "Apollo 11 — NASA",
                        "url": "https://example.invalid/nasa/apollo-11",
                        "kind": "page",
                        "category": "web",
                        "confidence": 0.8,
                        "reason": "homepage link",
                        "found_on": "https://example.invalid/nasa/",
                        "official": True,
                        "downloadable": True,
                    }
                ],
            },
        }
        candidates = run_evals.candidates_from_find_payload(payload)
        self.assertEqual(candidates[0]["height"], 1080)
        self.assertEqual(candidates[0]["resolution"], "1920x1080")
        self.assertEqual(candidates[0]["confidence"], 0.81)
        self.assertEqual(candidates[0]["license_source"], "yt-dlp")
        self.assertEqual(candidates[1]["license"], "Public domain")
        self.assertEqual(candidates[1]["license_scope"], "media-level")
        observed = run_evals.observed_from_find_payload(payload)
        self.assertEqual(observed["research_entity"]["name"], "Apollo 11")
        self.assertTrue(observed["research_entity"]["resolved"])
        self.assertEqual(len(observed["research_candidates"]), 1)
        self.assertTrue(observed["research_candidates"][0]["downloadable"])

    def test_subset_match_semantics(self) -> None:
        ok, _ = run_evals.subset_match({"media_kinds": ["direct"], "downloaded": True, "n": 1}, {"media_kinds": ["direct", "iframe"], "downloaded": True, "n": 1, "extra": 2})
        self.assertTrue(ok)
        ok, reason = run_evals.subset_match({"media_kinds": ["iframe"]}, {"media_kinds": ["direct"]})
        self.assertFalse(ok)
        self.assertIn("media_kinds", reason)
        ok, _ = run_evals.subset_match({"flag": True}, {"flag": 1})
        self.assertTrue(ok)
        ok, reason = run_evals.subset_match({"missing": True}, {})
        self.assertIn("missing", reason)

    def test_evaluate_case_metrics_and_reasons(self) -> None:
        scorer = run_evals.HeuristicEntityScorer()
        case = {
            "id": "x", "category": "cricket", "expected_behavior": "find_plain",
            "expected_subject": "India vs Australia", "expected_pack": None, "expected_angles": ["general"],
            "expected_entity": "India vs Australia", "aliases": ["India", "Australia"], "forbidden_terms": ["Baseball"],
        }
        result = {
            "status": "ok", "exit_code": 0, "latency_ms": 12.5,
            "candidates": [
                {"title": "India vs Australia highlights", "source": "youtube"},
                {"title": "Baseball game", "source": "youtube"},
            ],
            "errors": [], "observed": {"subject": "India vs Australia", "pack": None, "angle_names": ["general"]},
        }
        row = run_evals.evaluate_case(case, result, scorer)
        self.assertTrue(row["top3_usable"])
        self.assertTrue(row["wrong_entity_top3"])
        self.assertTrue(row["behavior_ok"])
        self.assertEqual(row["usable_top3_count"], 1)
        self.assertEqual(row["wrong_entity_top3_count"], 1)

        bad_observed = dict(result, observed={"subject": "India vs Australia", "pack": "cricket", "angle_names": ["general"]})
        row_bad = run_evals.evaluate_case(case, bad_observed, scorer)
        self.assertFalse(row_bad["behavior_ok"])
        self.assertIn("pack", row_bad["behavior_reason"])

        no_result_case = {
            "id": "nr", "category": "no-result", "expected_behavior": "no_result_graceful",
            "expected_entity": "Martian league", "aliases": ["Martian league"], "forbidden_terms": ["Premier League"],
        }
        clean = run_evals.evaluate_case(no_result_case, {"status": "ok", "exit_code": 0, "candidates": [], "errors": [], "observed": {}}, scorer)
        self.assertTrue(clean["no_result_graceful"])
        noisy = run_evals.evaluate_case(
            no_result_case,
            {"status": "ok", "exit_code": 0, "candidates": [{"title": "Premier League 2024 final"}], "errors": [], "observed": {}},
            scorer,
        )
        self.assertFalse(noisy["no_result_graceful"])
        self.assertTrue(noisy["wrong_entity_top3"])

    def test_compute_summary_skips_skipped_and_formats_rates(self) -> None:
        rows = [
            {"id": "a", "category": "motorsport", "expected_behavior": "find_plain", "status": "ok", "error_count": 0, "behavior_ok": True, "top3_usable": True, "wrong_entity_top3": False, "latency_ms": 100.0},
            {"id": "b", "category": "motorsport", "expected_behavior": "find_plain", "status": "ok", "error_count": 1, "behavior_ok": True, "top3_usable": False, "wrong_entity_top3": True, "latency_ms": 300.0},
            {"id": "c", "category": "archives", "expected_behavior": "no_result_graceful", "status": "ok", "error_count": 0, "behavior_ok": False, "top3_usable": None, "wrong_entity_top3": True, "no_result_graceful": False, "latency_ms": 200.0},
            {"id": "d", "category": "downloads", "expected_behavior": "section_download", "status": "ok", "error_count": 0, "behavior_ok": True, "top3_usable": None, "wrong_entity_top3": None, "latency_ms": None},
            {"id": "e", "category": "downloads", "expected_behavior": "section_download", "status": "skipped", "error_count": 0, "behavior_ok": False, "top3_usable": None, "wrong_entity_top3": None, "latency_ms": None},
        ]
        summary = run_evals.compute_summary(rows)
        self.assertEqual(summary["cases_evaluated"], 4)
        self.assertEqual(summary["cases_skipped"], 1)
        self.assertEqual(summary["top3_usable_rate"], 0.5)
        self.assertEqual(summary["wrong_entity_rate"], round(2 / 3, 4))
        self.assertEqual(summary["no_result_graceful_rate"], 0.0)
        self.assertEqual(summary["behavior_pass_rate"], 0.75)
        self.assertEqual(summary["source_error_count"], 1)
        self.assertEqual(summary["latency"]["count"], 3)
        self.assertEqual(summary["latency"]["mean_ms"], 200.0)
        self.assertEqual(summary["latency"]["median_ms"], 200.0)
        self.assertEqual(summary["latency"]["max_ms"], 300.0)
        empty = run_evals.compute_summary([])
        self.assertIsNone(empty["top3_usable_rate"])
        self.assertIsNone(empty["latency"])


class OfflineMainTests(unittest.TestCase):
    def _run_main(self, argv: list) -> tuple:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_evals.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_offline_fixture_baseline_is_deterministic_and_labelled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_md = Path(tmp) / "report.md"
            out_json = Path(tmp) / "report.json"
            code, stdout, stderr = self._run_main(["--out", str(out_md), "--json-out", str(out_json)])
            self.assertEqual(code, 0, stderr)
            self.assertIn("mode=offline", stdout)
            report = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "offline")
            self.assertFalse(report["fixture_checks_ran"])
            self.assertIsNone(report["summary"]["latency"])
            self.assertEqual(report["summary"]["cases_total"], 87)
            self.assertEqual(report["summary"]["cases_evaluated"], 87)
            self.assertEqual(report["summary"]["find_cases"], 75)
            self.assertEqual(report["summary"]["top3_usable_cases"], 72)
            self.assertEqual(report["summary"]["top3_usable_rate"], round(72 / 75, 4))
            self.assertEqual(report["summary"]["wrong_entity_cases"], 10)
            self.assertEqual(report["summary"]["wrong_entity_denominator"], 79)
            self.assertEqual(report["summary"]["wrong_entity_rate"], round(10 / 79, 4))
            self.assertEqual(report["summary"]["no_result_graceful_cases"], 3)
            self.assertEqual(report["summary"]["no_result_cases"], 4)
            self.assertEqual(report["summary"]["research_guard_cases"], 3)
            self.assertEqual(report["summary"]["research_guard_passed"], 2)
            self.assertEqual(report["summary"]["research_guard_rate"], round(2 / 3, 4))
            self.assertEqual(report["summary"]["license_order_cases"], 3)
            self.assertEqual(report["summary"]["license_order_passed"], 2)
            self.assertEqual(report["summary"]["license_order_rate"], round(2 / 3, 4))
            self.assertEqual(report["summary"]["quality_cases"], 8)
            self.assertEqual(report["summary"]["quality_passed"], 8)
            self.assertEqual(report["summary"]["quality_pass_rate"], 1.0)
            self.assertEqual(report["summary"]["quality_bad_top3_candidates"], 14)
            self.assertEqual(report["summary"]["confidence_gate_cases"], 3)
            self.assertEqual(report["summary"]["confidence_gate_passed"], 3)
            self.assertEqual(report["summary"]["confidence_gate_rate"], 1.0)
            self.assertEqual(report["summary"]["behavior_passed"], 84)
            self.assertEqual(report["summary"]["behavior_pass_rate"], round(84 / 87, 4))
            self.assertEqual(report["summary"]["source_error_count"], 1)
            self.assertEqual(report["dataset"]["cases"], 87)
            self.assertIn("commit", report)
            self.assertIn("generated_at", report)
            markdown = out_md.read_text(encoding="utf-8")
            self.assertIn("Offline fixture mode", markdown)
            self.assertIn("NOT a measurement of live retrieval quality", markdown)
            self.assertIn("Top-3 usable rate", markdown)
            self.assertIn("Research guard pass rate", markdown)
            self.assertIn("Licence-order pass rate", markdown)
            self.assertIn("Quality gate pass rate", markdown)
            self.assertIn("Confidence gate pass rate", markdown)
            self.assertIn("Latency (ms) | n/a", markdown)
            self.assertIn("Wrong-entity hits in top 3", markdown)
            self.assertIn("Research, licence, quality and confidence guards", markdown)
            self.assertIn("research-news-tel-aviv-protests-2026", markdown)
            self.assertIn("open-license-order-sf-1906-earthquake", markdown)
            self.assertIn("nonenglish-koshien-2024-japanese", markdown)
            # Re-running produces identical metrics.
            out_json2 = Path(tmp) / "report2.json"
            self._run_main(["--out", str(Path(tmp) / "report2.md"), "--json-out", str(out_json2)])
            report2 = json.loads(out_json2.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"], report2["summary"])

    def test_threshold_flags_return_one_when_missed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--out", str(Path(tmp) / "r.md"), "--json-out", str(Path(tmp) / "r.json")]
            code, _, _ = self._run_main(args + ["--fail-under-top3-usable", "0.10", "--max-wrong-entity-rate", "0.50", "--fail-under-behavior-pass", "0.90"])
            self.assertEqual(code, 0)
            code, _, stderr = self._run_main(args + ["--fail-under-top3-usable", "0.999"])
            self.assertEqual(code, 1)
            self.assertIn("threshold failed", stderr)
            code, _, stderr = self._run_main(args + ["--max-wrong-entity-rate", "0.01"])
            self.assertEqual(code, 1)
            self.assertIn("wrong_entity_rate", stderr)
            code, _, stderr = self._run_main(args + ["--fail-under-research-guard", "0.90"])
            self.assertEqual(code, 1)
            self.assertIn("research_guard_rate", stderr)
            code, _, stderr = self._run_main(args + ["--fail-under-license-order", "0.70"])
            self.assertEqual(code, 1)
            self.assertIn("license_order_rate", stderr)
            code, _, _ = self._run_main(args + ["--fail-under-research-guard", "0.60", "--fail-under-license-order", "0.50", "--fail-under-quality-pass", "1.0", "--fail-under-confidence-gate", "1.0"])
            self.assertEqual(code, 0)
            code, _, stderr = self._run_main(args + ["--fail-under-quality-pass", "1.01"])
            self.assertEqual(code, 1)
            self.assertIn("quality_pass_rate", stderr)
            code, _, stderr = self._run_main(args + ["--fail-under-confidence-gate", "1.01"])
            self.assertEqual(code, 1)
            self.assertIn("confidence_gate_rate", stderr)

    def test_missing_fixture_or_bad_cases_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_fixtures = Path(tmp) / "fixtures.json"
            bad_fixtures.write_text(json.dumps({"results": {}}), encoding="utf-8")
            code, _, stderr = self._run_main(
                ["--fixtures", str(bad_fixtures), "--out", str(Path(tmp) / "r.md"), "--json-out", str(Path(tmp) / "r.json")]
            )
            self.assertEqual(code, 2)
            self.assertIn("fixtures missing", stderr)
            bad_cases = Path(tmp) / "cases.jsonl"
            bad_cases.write_text('{"id": "x"}\n', encoding="utf-8")
            code, _, stderr = self._run_main(["--cases", str(bad_cases), "--out", str(Path(tmp) / "r.md"), "--json-out", str(Path(tmp) / "r.json")])
            self.assertEqual(code, 2)
            self.assertIn("missing keys", stderr)
            with self.assertRaises(ValueError):
                run_evals.load_cases(bad_cases)

    def test_plugin_scorer_changes_offline_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "always_wrong.py"
            plugin.write_text(
                "def score_candidate(case, candidate):\n"
                "    return {'usable': False, 'wrong_entity': True, 'reason': 'plugin'}\n",
                encoding="utf-8",
            )
            out_json = Path(tmp) / "r.json"
            code, _, stderr = self._run_main(
                ["--scorer", str(plugin), "--out", str(Path(tmp) / "r.md"), "--json-out", str(out_json)]
            )
            self.assertEqual(code, 0, stderr)
            report = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["top3_usable_cases"], 0)
            # Empty-candidate cases cannot produce a top-3 wrong-entity hit.
            fixtures = run_evals.load_fixtures(FIXTURES_PATH)["results"]
            cases = run_evals.load_cases(CASES_PATH)
            with_candidates = sum(
                1
                for case in cases
                if case["expected_behavior"] in (run_evals.ENTITY_FIND_BEHAVIORS | {run_evals.NO_RESULT_BEHAVIOR})
                and fixtures[case["id"]].get("candidates")
            )
            self.assertEqual(report["summary"]["wrong_entity_cases"], with_candidates)
            self.assertIn("plugin:always_wrong.py", report["scorer"])


class LocalFixtureCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = {case["id"]: case for case in run_evals.load_cases(CASES_PATH)}
        cls.results = run_evals.run_local_fixture_checks(run_evals.SA, timeout=60)

    def test_every_local_fixture_case_has_a_result(self) -> None:
        self.assertEqual(set(self.results), set(run_evals.FIXTURE_CHECK_IDS.values()))
        for case_id, result in self.results.items():
            self.assertIn(result["status"], ("ok", "skipped"), f"{case_id}: {result}")
            if result["status"] == "skipped":
                self.assertTrue(
                    os.name == "nt" or "ffmpeg" in str(result.get("note")),
                    f"unexpected skip: {case_id}: {result}",
                )
                continue
            self.assertEqual(result["status"], "ok", f"{case_id}: {result}")
            self.assertEqual(result["errors"], [], f"{case_id}: {result}")
            case = self.cases[case_id]
            ok, reason = run_evals.subset_match(case["expected_observed"], result["observed"])
            self.assertTrue(ok, f"{case_id}: {reason} :: {result['observed']}")

    def test_page_rights_statement_is_extracted_and_written_to_provenance(self) -> None:
        result = self.results["page-rights-statement-licence"]
        self.assertEqual(result["status"], "ok")
        observed = result["observed"]
        self.assertEqual(observed["title"], "Rights Statement Demo")
        self.assertEqual(
            observed["license_label"],
            "No known restrictions on publication (declared on source page; verify)",
        )
        self.assertEqual(observed["license_scope"], "page-level")
        self.assertEqual(observed["license_source"], "page-rights")
        self.assertEqual(observed["license_rights_basis"], "underlying-work")
        self.assertTrue(observed["downloaded"])
        self.assertEqual(observed["download_method"], "embedded-direct")
        self.assertEqual(observed["manifest_license_scope"], "page-level")
        self.assertEqual(observed["manifest_license_source"], "page-rights")
        self.assertEqual(observed["manifest_license_rights_basis"], "underlying-work")

    def test_static_page_extracts_licence_and_downloads_with_provenance(self) -> None:
        result = self.results["page-static-html-video"]
        self.assertEqual(result["status"], "ok")
        observed = result["observed"]
        self.assertEqual(observed["title"], "Static Video Demo")
        self.assertEqual(observed["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(observed["download_method"], "embedded-direct")
        self.assertTrue(observed["manifest_written"])
        self.assertTrue(observed["credits_written"])

    def test_direct_download_and_section_missing_tools(self) -> None:
        direct = self.results["download-direct-mp4"]
        self.assertEqual(direct["observed"]["method"], "direct")
        self.assertTrue(direct["observed"]["rights_note_present"])
        self.assertTrue(direct["observed"]["disclaimer_present"])
        missing = self.results["download-section-missing-tools"]
        self.assertEqual(missing["observed"]["exit_code"], 1)
        self.assertTrue(missing["observed"]["failed_cleanly"])
        self.assertTrue(missing["observed"]["downloaded_nothing"])

    def test_section_download_on_posix_records_section(self) -> None:
        result = self.results["download-section-ytdlp"]
        if result["status"] == "skipped":
            if os.name != "nt":
                self.assertIn("ffmpeg", str(result.get("note")))
            self.skipTest("section fake-yt-dlp fixture not available on this platform/toolchain")
        observed = result["observed"]
        self.assertEqual(observed["method"], "yt-dlp")
        self.assertEqual(observed["section"], "00:04:25-00:04:43")
        self.assertTrue(observed["section_forwarded"])
        self.assertTrue(observed["manifest_section_matches"])

    def test_offline_main_with_check_fixtures_uses_local_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_json = Path(tmp) / "r.json"
            stdout, stderr = io.StringIO(), io.StringIO()
            # Reuse the already-computed local results by patching the runner in-process.
            original = run_evals.run_local_fixture_checks
            run_evals.run_local_fixture_checks = lambda sa_path, timeout=60: self.results  # type: ignore[assignment]
            try:
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = run_evals.main(["--check-fixtures", "--out", str(Path(tmp) / "r.md"), "--json-out", str(out_json)])
            finally:
                run_evals.run_local_fixture_checks = original  # type: ignore[assignment]
            self.assertEqual(code, 0, stderr.getvalue())
            report = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(report["fixture_checks_ran"])
            self.assertIn("Local-loopback CLI checks replaced", report["fixture_note"])
            self.assertIn("Local-loopback CLI checks replaced", Path(tmp, "r.md").read_text(encoding="utf-8"))
            local_ids = set(run_evals.FIXTURE_CHECK_IDS.values())
            for row in report["cases"]:
                if row["id"] in local_ids:
                    expected_status = self.results[row["id"]]["status"]
                    self.assertEqual(row["status"], expected_status, row)


class LiveSelectionTests(unittest.TestCase):
    def _args(self, **overrides: object) -> argparse.Namespace:
        values = {"live_sources": "youtube,wikimedia,archive", "per_angle": 2, "open_limit": 3}
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_select_live_cases_default_limit_and_ids(self) -> None:
        cases = run_evals.load_cases(CASES_PATH)
        defaults = [case for case in cases if case.get("live_default")]
        selected = run_evals.select_live_cases(cases, argparse.Namespace(ids=None, limit=3))
        self.assertEqual([case["id"] for case in selected], [case["id"] for case in defaults[:3]])
        all_default = run_evals.select_live_cases(cases, argparse.Namespace(ids=None, limit=100))
        self.assertEqual(len(all_default), len(defaults))
        explicit = run_evals.select_live_cases(cases, argparse.Namespace(ids="noresult-martian-cricket-world-cup,multiangle-hamilton-best-shots", limit=1))
        self.assertEqual([case["id"] for case in explicit], ["noresult-martian-cricket-world-cup", "multiangle-hamilton-best-shots"])
        with self.assertRaises(SystemExit):
            run_evals.select_live_cases(cases, argparse.Namespace(ids="no-such-case", limit=1))

    def test_build_find_command_is_bounded_and_respects_case_flags(self) -> None:
        cases = {case["id"]: case for case in run_evals.load_cases(CASES_PATH)}
        args = self._args()
        plain = run_evals.build_find_command(run_evals.SA, cases["football-messi-2022-world-cup-final"], args)
        self.assertEqual(plain[1:5], [str(run_evals.SA), "find", "Lionel Messi 2022 World Cup final highlights", "--sources"])
        self.assertIn("youtube,wikimedia,archive", plain)
        self.assertEqual(plain.count("--per-angle"), 1)
        self.assertEqual(plain.count("--open-limit"), 1)
        self.assertIn("--no-install", plain)
        self.assertIn("--json", plain)
        self.assertNotIn("--download", plain)
        self.assertNotIn("--download-open", plain)

        open_only = run_evals.build_find_command(run_evals.SA, cases["archive-apollo-11-nasa"], args)
        self.assertEqual(open_only.count("--sources"), 1)
        self.assertIn("nasa,archive", open_only)
        self.assertIn("--kind", open_only)
        self.assertIn("video", open_only)
        self.assertNotIn("youtube,wikimedia,archive", open_only)

        grouped = run_evals.build_find_command(run_evals.SA, cases["cricket-ind-aus-2023-world-cup-final"], args)
        self.assertIn("--angles", grouped)
        self.assertIn("wicket,celebration,crowd", grouped)
        self.assertNotIn("--pack", grouped)

        best = run_evals.build_find_command(run_evals.SA, cases["multiangle-hamilton-best-shots"], args)
        self.assertEqual(best[3], "Lewis Hamilton's best shots")
        self.assertNotIn("--shots", best)
        self.assertNotIn("--pack", best)

        research = run_evals.build_find_command(run_evals.SA, cases["research-news-tel-aviv-protests-2026"], args)
        self.assertIn("--research", research)
        self.assertNotIn("--download", research)
        self.assertNotIn("--download-open", research)
        open_order = run_evals.build_find_command(run_evals.SA, cases["open-license-order-sf-1906-earthquake"], args)
        self.assertIn("wikimedia,archive", open_order)
        self.assertNotIn("--download-open", open_order)

    def test_code_dirty_lines_ignores_generated_reports(self) -> None:
        porcelain = "\n".join(
            [
                " M evals/report.md",
                " M evals/live-report.json",
                "?? evals/ci-report.md",
                " M README.md",
                " M scripts/run_evals.py",
                "A  evals/cases.jsonl",
                "",
            ]
        )
        self.assertEqual(
            run_evals.code_dirty_lines(porcelain),
            ["README.md", "scripts/run_evals.py", "evals/cases.jsonl"],
        )
        self.assertEqual(run_evals.code_dirty_lines(""), [])

    def test_live_config_defaults_are_bounded(self) -> None:
        parser = run_evals.build_parser()
        args = parser.parse_args(["--mode", "live"])
        self.assertLessEqual(args.limit, 15)
        self.assertGreaterEqual(args.timeout, 30)
        self.assertGreaterEqual(args.rate_limit, 0)
        self.assertEqual(args.per_angle, 2)
        self.assertEqual(args.open_limit, 3)
        offline = parser.parse_args([])
        self.assertEqual(offline.mode, "offline")


if __name__ == "__main__":
    unittest.main()

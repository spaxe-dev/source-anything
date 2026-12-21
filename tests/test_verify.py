#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for verify.py and its integration into sa.py find.

Stdlib only, no network: pure scoring tests, dedupe tests, deep transcript /
chapter lookups against a fake yt-dlp script, and mocked find integration.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "source-anything" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import sa  # noqa: E402
import verify  # noqa: E402


def make_candidate(
    title: str,
    *,
    id: str = "vid",
    channel: str = "Some Channel",
    verified: bool = False,
    duration: object = 300,
    views: object = 1000,
    **extra,
) -> dict:
    item = {
        "id": id,
        "title": title,
        "channel": channel,
        "verified": verified,
        "duration": duration,
        "views": views,
        "url": f"https://www.youtube.com/watch?v={id}",
    }
    item.update(extra)
    return item


def codes(result: dict) -> set[str]:
    return {signal["code"] for signal in result["signals"]}


class IntentTests(unittest.TestCase):
    def test_parse_subject_years_seasons_and_matchup(self) -> None:
        intent = verify.parse_intent("India vs Australia 2023 World Cup final", "wicket")
        self.assertEqual(intent.years, [2023])
        self.assertEqual(intent.subject_tokens, ["india", "australia", "world", "cup", "final"])
        self.assertEqual(intent.matchup_sides, [["india"], ["australia"]])
        self.assertEqual(intent.sport_codes, ["cricket"])
        self.assertTrue(intent.angle_configured)
        self.assertEqual(intent.angle, "wicket")

        season = verify.parse_intent("Premier League 2023-24 highlights")
        self.assertEqual(season.seasons, [(2023, 2024)])
        self.assertEqual(season.years, [])
        self.assertEqual(season.sport_codes, ["association_football"])
        self.assertIn("premier", season.subject_tokens)
        self.assertEqual(season.angle, None)

        numbered = verify.parse_intent("Drive to Survive season 5")
        self.assertEqual(numbered.season_numbers, [5])
        self.assertEqual(numbered.subject_tokens, ["drive", "survive"])

        model = verify.parse_intent("Pixel 10")
        self.assertEqual(model.numbers, ["10"])
        self.assertEqual(model.subject_tokens, ["pixel", "10"])

        season_word = verify.parse_intent("Drive to Survive season two")
        self.assertEqual(season_word.season_numbers, [2])

    def test_exclusions_and_gender_flags(self) -> None:
        intent = verify.parse_intent("football", None, "not soccer")
        self.assertEqual(intent.exclusions, [["soccer"]])
        self.assertEqual(intent.sport_codes, ["association_football"])
        self.assertNotIn("soccer", intent.subject_tokens)

        women = verify.parse_intent("women's football")
        self.assertTrue(women.women_required)
        self.assertEqual(women.subject_tokens, ["football"])

        no_women = verify.parse_intent("football, not women")
        self.assertTrue(no_women.exclude_women)
        self.assertFalse(no_women.women_required)
        self.assertEqual(no_women.exclusions, [])

        no_men = verify.parse_intent("women's football not men's")
        self.assertTrue(no_men.women_required)
        self.assertFalse(no_men.exclude_women)

        dash = verify.parse_intent("cricket -women")
        self.assertTrue(dash.exclude_women)

        year_exclusion = verify.parse_intent("India vs Australia World Cup final not 2019")
        self.assertEqual(year_exclusion.exclusions, [["2019"]])
        self.assertEqual(year_exclusion.years, [])
        self.assertEqual(year_exclusion.subject_tokens, ["india", "australia", "world", "cup", "final"])

        # Titles that merely start with "Not"/"No" are not exclusion clauses.
        film = verify.parse_intent("Not Another Teen Movie")
        self.assertEqual(film.exclusions, [])
        self.assertIn("another", film.subject_tokens)
        bond = verify.parse_intent("No Time to Die")
        self.assertEqual(bond.exclusions, [])
        self.assertEqual(bond.subject_tokens, ["no", "time", "die"])
        bare = verify.parse_intent("not soccer")
        self.assertEqual(bare.exclusions, [])
        self.assertIn("soccer", bare.subject_tokens)

    def test_shots_suffix_and_duration_specs(self) -> None:
        intent = verify.parse_intent("Lewis Hamilton's best shots")
        self.assertEqual(intent.subject, "lewis hamilton")
        self.assertEqual(intent.subject_tokens, ["lewis", "hamilton"])
        self.assertTrue(intent.shots)
        self.assertTrue(intent.duration.compilation)
        self.assertEqual(intent.duration.label, "shots")

        long_form = verify.parse_intent("Lewis Hamilton", "interview", pack="motorsport")
        self.assertEqual(long_form.duration.label, "long-form")
        self.assertEqual(verify.parse_intent("Arsenal", "highlights").duration.label, "highlights")
        self.assertEqual(verify.parse_intent("Arsenal", "onboard").duration.label, "clip")
        self.assertEqual(verify.parse_intent("Arsenal").duration.label, "default")
        self.assertEqual(verify.parse_intent("Apollo 11 documentary").duration.label, "feature")
        self.assertTrue(verify.parse_intent("Clips", "shorts").allow_shorts)

    def test_sport_code_hints(self) -> None:
        self.assertEqual(verify.parse_intent("football", pack="football").sport_codes, ["association_football"])
        self.assertEqual(verify.parse_intent("football", "touchdowns").sport_codes, ["american_football"])
        self.assertEqual(
            sorted(verify.parse_intent("football").sport_codes),
            ["american_football", "association_football"],
        )
        self.assertEqual(verify.parse_intent("rugby union highlights").sport_codes, ["rugby_union"])
        self.assertEqual(
            sorted(verify.parse_intent("rugby", pack="rugby").sport_codes),
            ["rugby_league", "rugby_union"],
        )
        self.assertEqual(verify.parse_intent("rugby league highlights").sport_codes, ["rugby_league"])
        self.assertEqual(verify.parse_intent("ice hockey highlights").sport_codes, ["ice_hockey"])

    def test_intent_summary_is_json_friendly(self) -> None:
        summary = verify.parse_intent("Premier League 2023-24", "goals", "not women").summary()
        json.dumps(summary)
        self.assertEqual(summary["seasons"], ["2023-24"])
        self.assertTrue(summary["exclude_women"])
        self.assertEqual(summary["sport_codes"], ["association_football"])


class ScoringTests(unittest.TestCase):
    def test_correct_entity_vs_wrong_person_and_lookalikes(self) -> None:
        intent = verify.parse_intent("Lewis Hamilton", "onboard")
        good = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Onboard Pole Lap | Monaco 2019",
                id="good", channel="FORMULA 1", verified=True, duration=180, views=1_000_000,
            ),
            intent,
        )
        musical = verify.verify_candidate(
            make_candidate(
                "Hamilton: An American Musical (Official Video)",
                id="musical", channel="Lin-Manuel Miranda", verified=True, duration=200, views=5_000_000,
            ),
            intent,
        )
        other_person = verify.verify_candidate(
            make_candidate(
                "Lewis Capaldi - Someone You Loved",
                id="capaldi", channel="Lewis Capaldi", verified=True, duration=180, views=9_000_000,
            ),
            intent,
        )
        unrelated = verify.verify_candidate(
            make_candidate("Cooking pasta recipe", id="pasta", channel="Chef", duration=300, views=100_000),
            intent,
        )
        last_name_only = verify.verify_candidate(
            make_candidate(
                "Hamilton Onboard Pole Lap", id="last", channel="FORMULA 1", verified=True, duration=180,
            ),
            intent,
        )

        self.assertGreater(good["confidence"], 0.85)
        for bad in (musical, other_person, unrelated):
            self.assertLess(bad["confidence"], 0.25)
        self.assertIn("subject_exact", codes(good))
        self.assertIn("angle_match", codes(good))
        self.assertIn("verified_channel", codes(good))
        self.assertIn("official_channel", codes(good))
        self.assertIn("generic_name_only", codes(musical))
        self.assertIn("subject_missing", codes(unrelated))
        self.assertIn("generic_name_only", codes(last_name_only))
        self.assertGreater(good["confidence"], last_name_only["confidence"] + 0.3)
        self.assertLess(unrelated["confidence"], 0.1)

    def test_alias_vs_exact_and_formula_lookalike(self) -> None:
        intent = verify.parse_intent("F1", "onboard")
        exact = verify.verify_candidate(
            make_candidate("F1 Onboard Pole Lap", id="exact", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        alias = verify.verify_candidate(
            make_candidate("Formula 1 Onboard Pole Lap", id="alias", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        lookalike = verify.verify_candidate(
            make_candidate("Formula E Onboard Pole Lap", id="fe", channel="Formula E", verified=True, duration=180),
            intent,
        )
        self.assertIn("subject_exact", codes(exact))
        self.assertIn("subject_alias", codes(alias))
        self.assertIn("lookalike_number", codes(lookalike))
        self.assertGreater(exact["confidence"], alias["confidence"])
        self.assertGreater(alias["confidence"], 0.85)
        self.assertLess(lookalike["confidence"], 0.35)
        self.assertGreater(exact["confidence"], lookalike["confidence"] + 0.4)

        messi_intent = verify.parse_intent("Lionel Messi")
        messi = verify.verify_candidate(
            make_candidate("Messi Free Kick Highlights", id="messi", channel="LaLiga", verified=True, duration=300),
            messi_intent,
        )
        self.assertIn("subject_alias", codes(messi))
        self.assertGreater(messi["confidence"], 0.75)

    def test_wrong_year_and_missing_year(self) -> None:
        intent = verify.parse_intent("India vs Australia 2023 World Cup final", pack="cricket")
        right = verify.verify_candidate(
            make_candidate(
                "India vs Australia 2023 World Cup Final Highlights",
                id="right", channel="ICC", verified=True, duration=600,
            ),
            intent,
        )
        wrong = verify.verify_candidate(
            make_candidate(
                "India vs Australia 2011 World Cup Final Highlights",
                id="wrong", channel="ICC", verified=True, duration=600,
            ),
            intent,
        )
        no_year = verify.verify_candidate(
            make_candidate(
                "India vs Australia World Cup Final Highlights",
                id="noyear", channel="ICC", verified=True, duration=600,
            ),
            intent,
        )
        self.assertIn("year_match", codes(right))
        self.assertIn("year_mismatch", codes(wrong))
        self.assertIn("year_unverified", codes(no_year))
        self.assertGreater(right["confidence"], 0.85)
        self.assertGreater(no_year["confidence"], 0.75)
        self.assertLessEqual(wrong["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(right["confidence"], no_year["confidence"])
        self.assertGreater(no_year["confidence"], wrong["confidence"])

    def test_wrong_season_range(self) -> None:
        intent = verify.parse_intent("Premier League 2023-24")
        right = verify.verify_candidate(
            make_candidate("Premier League 2023/24 Highlights", id="s1", channel="Premier League", verified=True, duration=600),
            intent,
        )
        wrong = verify.verify_candidate(
            make_candidate("Premier League 2024/25 Highlights", id="s2", channel="Premier League", verified=True, duration=600),
            intent,
        )
        wrong_old = verify.verify_candidate(
            make_candidate("Premier League 2022-23 Highlights", id="s3", channel="Premier League", verified=True, duration=600),
            intent,
        )
        unverified = verify.verify_candidate(
            make_candidate("Premier League Highlights", id="s4", channel="Premier League", verified=True, duration=600),
            intent,
        )
        self.assertIn("season_match", codes(right))
        self.assertIn("season_mismatch", codes(wrong))
        self.assertIn("season_mismatch", codes(wrong_old))
        self.assertIn("season_unverified", codes(unverified))
        self.assertGreater(right["confidence"], 0.85)
        self.assertLessEqual(wrong["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertLessEqual(wrong_old["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(unverified["confidence"], wrong["confidence"])
        self.assertGreater(right["confidence"], unverified["confidence"])

    def test_season_number_and_model_number_lookalikes(self) -> None:
        shows = verify.parse_intent("Drive to Survive season 5")
        right = verify.verify_candidate(
            make_candidate(
                "Formula 1: Drive to Survive - Season 5 Official Trailer",
                id="d5", channel="Netflix", verified=True, duration=150,
            ),
            shows,
        )
        wrong = verify.verify_candidate(
            make_candidate(
                "Formula 1: Drive to Survive - Season 4 Official Trailer",
                id="d4", channel="Netflix", verified=True, duration=150,
            ),
            shows,
        )
        self.assertIn("season_number_match", codes(right))
        self.assertIn("season_number_mismatch", codes(wrong))
        self.assertGreater(right["confidence"], 0.8)
        self.assertLessEqual(wrong["confidence"], verify.HARD_MISMATCH_CAP)

        pixel = verify.parse_intent("Pixel 10")
        right_pixel = verify.verify_candidate(
            make_candidate("Pixel 10 Review", id="p10", channel="The Verge", verified=True, duration=600),
            pixel,
        )
        compact = verify.verify_candidate(
            make_candidate("Pixel10 Review", id="p10c", channel="The Verge", verified=True, duration=600),
            pixel,
        )
        lookalike = verify.verify_candidate(
            make_candidate("Pixel 9 Review", id="p9", channel="The Verge", verified=True, duration=600),
            pixel,
        )
        self.assertIn("number_match", codes(right_pixel))
        self.assertIn("lookalike_number", codes(lookalike))
        self.assertGreater(right_pixel["confidence"], 0.8)
        self.assertLessEqual(lookalike["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(right_pixel["confidence"], lookalike["confidence"] + 0.4)
        self.assertGreater(compact["confidence"], right_pixel["confidence"] - 0.05)

    def test_wrong_sport_code_and_exclusions(self) -> None:
        intent = verify.parse_intent("football", "goals", "not soccer", pack="football")
        right = verify.verify_candidate(
            make_candidate("Premier League Goals of the Season", id="epl", channel="Premier League", verified=True, duration=300),
            intent,
        )
        nfl = verify.verify_candidate(
            make_candidate(
                "American Football Highlights: NFL Best Touchdowns",
                id="nfl", channel="NFL", verified=True, duration=300,
            ),
            intent,
        )
        nfl_short = verify.verify_candidate(
            make_candidate("NFL Top 10 Touchdowns", id="nfl2", channel="NFL", verified=True, duration=300),
            intent,
        )
        soccer = verify.verify_candidate(
            make_candidate("Soccer Highlights: Best Goals", id="soccer", channel="Random", duration=300),
            intent,
        )
        self.assertIn("subject_full", codes(right))
        self.assertIn("sport_match", codes(right))
        self.assertIn("angle_match", codes(right))
        self.assertIn("wrong_sport_code", codes(nfl))
        self.assertIn("angle_missing", codes(nfl))
        self.assertIn("wrong_sport_code", codes(nfl_short))
        self.assertIn("excluded_term", codes(soccer))
        self.assertGreater(right["confidence"], 0.85)
        self.assertLess(nfl["confidence"], 0.4)
        self.assertLess(nfl_short["confidence"], 0.2)
        self.assertLess(soccer["confidence"], 0.4)

        cricket = verify.parse_intent("cricket world cup final")
        cricket_right = verify.verify_candidate(
            make_candidate(
                "India vs Australia World Cup Final Highlights",
                id="c1", channel="ICC", verified=True, duration=400,
            ),
            cricket,
        )
        cricket_wrong = verify.verify_candidate(
            make_candidate("FIFA World Cup Final Highlights", id="c2", channel="FIFA", verified=True, duration=400),
            cricket,
        )
        self.assertIn("sport_match", codes(cricket_right))
        self.assertIn("wrong_sport_code", codes(cricket_wrong))
        self.assertGreater(cricket_right["confidence"], 0.8)
        self.assertLessEqual(cricket_wrong["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(cricket_right["confidence"], cricket_wrong["confidence"] + 0.25)

        rugby = verify.parse_intent("rugby union highlights")
        league = verify.verify_candidate(
            make_candidate("NRL State of Origin Big Hits", id="nrl", channel="NRL", verified=True, duration=300),
            rugby,
        )
        self.assertIn("wrong_sport_code", codes(league))
        self.assertLess(league["confidence"], 0.2)

    def test_wrong_matchup_penalty(self) -> None:
        intent = verify.parse_intent("India vs Australia 2023 World Cup final", pack="cricket")
        right = verify.verify_candidate(
            make_candidate(
                "India vs Australia 2023 World Cup Final Highlights",
                id="m1", channel="ICC", verified=True, duration=600,
            ),
            intent,
        )
        wrong = verify.verify_candidate(
            make_candidate(
                "India vs England 2023 World Cup Final Highlights",
                id="m2", channel="ICC", verified=True, duration=600,
            ),
            intent,
        )
        self.assertIn("matchup_match", codes(right))
        self.assertIn("wrong_matchup", codes(wrong))
        self.assertIn("subject_partial", codes(wrong))
        self.assertGreater(right["confidence"], 0.85)
        self.assertLess(wrong["confidence"], 0.35)
        self.assertGreater(right["confidence"], wrong["confidence"] + 0.5)

    def test_official_vs_fan_upload(self) -> None:
        intent = verify.parse_intent("Lewis Hamilton", "interview", pack="motorsport")
        official = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton on 2021 Title Fight | Interview",
                id="off", channel="FORMULA 1", verified=True, duration=500,
            ),
            intent,
        )
        own_channel = verify.verify_candidate(
            make_candidate("Lewis Hamilton Interview 2021", id="own", channel="Lewis Hamilton", duration=500),
            intent,
        )
        plain = verify.verify_candidate(
            make_candidate("Lewis Hamilton Interview 2021", id="plain", channel="Random Sports", duration=500),
            intent,
        )
        fan_channel = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Interview [FAN EDIT]",
                id="fan", channel="LH Fan Edits", duration=500,
            ),
            intent,
        )
        fan_title = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Interview (No Copyright)",
                id="fan2", channel="Sports Clips", duration=500,
            ),
            intent,
        )
        self.assertIn("verified_channel", codes(official))
        self.assertIn("official_channel", codes(official))
        self.assertIn("official_channel", codes(own_channel))
        self.assertNotIn("official_channel", codes(plain))
        self.assertIn("fan_upload", codes(fan_channel))
        self.assertIn("fan_upload", codes(fan_title))
        self.assertGreater(official["confidence"], 0.9)
        self.assertGreater(official["confidence"], plain["confidence"])
        self.assertGreater(own_channel["confidence"], plain["confidence"])
        self.assertGreater(plain["confidence"], fan_channel["confidence"] + 0.1)
        self.assertLess(fan_channel["confidence"], 0.8)

    def test_shorts_and_compilations_for_shots(self) -> None:
        shots = verify.parse_intent("Lewis Hamilton's best shots")
        normal = verify.verify_candidate(
            make_candidate("Lewis Hamilton Best Overtakes", id="n", channel="FORMULA 1", verified=True, duration=95),
            shots,
        )
        compilation = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Best Moments Compilation (1 Hour)",
                id="c", channel="F1 Fan Clips", duration=3600,
            ),
            shots,
        )
        mid_compilation = verify.verify_candidate(
            make_candidate("Lewis Hamilton Best Moments (20 Minutes)", id="m", channel="Random", duration=1200),
            shots,
        )
        short = verify.verify_candidate(
            make_candidate("Lewis Hamilton's Best Moments #shorts", id="s", channel="Clips", duration=45),
            shots,
        )
        self.assertIn("duration_fit", codes(normal))
        self.assertIn("duration_long", codes(compilation))
        self.assertIn("compilation_too_long", codes(compilation))
        self.assertIn("fan_upload", codes(compilation))
        self.assertIn("compilation_too_long", codes(mid_compilation))
        self.assertIn("shorts_penalty", codes(short))
        self.assertGreater(normal["confidence"], 0.8)
        self.assertLess(compilation["confidence"], 0.2)
        self.assertLess(mid_compilation["confidence"], normal["confidence"] - 0.4)
        self.assertLess(short["confidence"], normal["confidence"] - 0.15)

        onboard = verify.parse_intent("Lewis Hamilton", "onboard")
        normal_onboard = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="no", channel="FORMULA 1", verified=True, duration=180),
            onboard,
        )
        short_onboard = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Onboard Pole Lap #shorts", id="so", channel="FORMULA 1", verified=True, duration=45,
            ),
            onboard,
        )
        self.assertIn("shorts_penalty", codes(short_onboard))
        self.assertGreater(normal_onboard["confidence"], short_onboard["confidence"] + 0.03)
        self.assertLess(short_onboard["confidence"], 0.93)
        self.assertGreater(short_onboard["confidence"], compilation["confidence"])

    def test_angle_synonyms_and_missing_angle(self) -> None:
        intent = verify.parse_intent("Lewis Hamilton", "onboard")
        synonym = verify.verify_candidate(
            make_candidate("Lewis Hamilton cockpit view pole lap", id="syn", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        missing = verify.verify_candidate(
            make_candidate("Lewis Hamilton Full Interview", id="miss", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        exact = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="ex", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        self.assertIn("angle_synonym", codes(synonym))
        self.assertIn("angle_missing", codes(missing))
        self.assertIn("angle_match", codes(exact))
        self.assertGreater(exact["confidence"], synonym["confidence"])
        self.assertGreater(synonym["confidence"], missing["confidence"] + 0.1)

    def test_women_required_and_excluded(self) -> None:
        women = verify.parse_intent("women's football", pack="football")
        right = verify.verify_candidate(
            make_candidate(
                "England vs Spain Women's World Cup Final Highlights",
                id="w1", channel="FIFA", verified=True, duration=400,
            ),
            women,
        )
        missing = verify.verify_candidate(
            make_candidate(
                "England vs Spain World Cup Final Highlights",
                id="w2", channel="FIFA", verified=True, duration=400,
            ),
            women,
        )
        mens = verify.verify_candidate(
            make_candidate("Men's World Cup Final Highlights", id="w3", channel="FIFA", verified=True, duration=400),
            women,
        )
        self.assertIn("women_match", codes(right))
        self.assertIn("women_required_missing", codes(missing))
        self.assertIn("wrong_gender", codes(mens))
        self.assertGreater(right["confidence"], 0.85)
        self.assertGreater(right["confidence"], missing["confidence"] + 0.08)
        self.assertLessEqual(mens["confidence"], verify.HARD_MISMATCH_CAP)

        excluded = verify.parse_intent("football, not women", pack="football")
        women_cand = verify.verify_candidate(
            make_candidate("Women's World Cup Final Highlights", id="x1", channel="FIFA", verified=True, duration=400),
            excluded,
        )
        men_cand = verify.verify_candidate(
            make_candidate("Men's World Cup Final Highlights", id="x2", channel="FIFA", verified=True, duration=400),
            excluded,
        )
        self.assertIn("excluded_women", codes(women_cand))
        self.assertLessEqual(women_cand["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(men_cand["confidence"], women_cand["confidence"] + 0.2)

        wsl_intent = verify.parse_intent("WSL highlights")
        self.assertTrue(wsl_intent.women_required)
        wsl = verify.verify_candidate(
            make_candidate("Chelsea vs Arsenal WSL Highlights", id="wsl", channel="WSL", verified=True, duration=300),
            wsl_intent,
        )
        self.assertIn("women_match", codes(wsl))
        self.assertIn("subject_exact", codes(wsl))
        self.assertIn("sport_match", codes(wsl))

    def test_signal_shape_confidence_bounds_and_score_sum(self) -> None:
        intent = verify.parse_intent("India vs Australia 2023 World Cup final", "wicket", pack="cricket")
        candidates = [
            make_candidate("India vs Australia 2023 World Cup Final Highlights", id="a", channel="ICC", verified=True, duration=600),
            make_candidate("Random video", id="b", channel="Nobody", verified=False, duration=10, views=None),
            make_candidate("India vs Australia 2011 World Cup Final Highlights", id="c", channel="ICC", verified=True, duration=600),
        ]
        for candidate in candidates:
            result = verify.verify_candidate(candidate, intent)
            self.assertGreaterEqual(result["confidence"], 0.0)
            self.assertLessEqual(result["confidence"], 1.0)
            self.assertTrue(result["signals"])
            for signal in result["signals"]:
                self.assertEqual(set(signal), {"code", "label", "weight"})
                self.assertTrue(signal["code"])
                self.assertTrue(signal["label"])
                self.assertIsInstance(signal["weight"], (int, float))
            weights = [abs(signal["weight"]) for signal in result["signals"]]
            self.assertEqual(weights, sorted(weights, reverse=True))
            self.assertAlmostEqual(result["score"], sum(s["weight"] for s in result["signals"]), places=2)
            self.assertEqual(verify.score_candidate(candidate, intent), result["score"])

    def test_description_year_can_confirm_missing_title_year(self) -> None:
        intent = verify.parse_intent("India vs Australia 2023 World Cup final", pack="cricket")
        candidate = make_candidate(
            "India vs Australia World Cup Final Highlights",
            id="d", channel="ICC", verified=True, duration=600,
            description="Full highlights from the 2023 final in Ahmedabad.",
        )
        result = verify.verify_candidate(candidate, intent)
        self.assertIn("year_in_description", codes(result))
        self.assertNotIn("year_unverified", codes(result))
        self.assertNotIn("year_mismatch", codes(result))


class DedupeTests(unittest.TestCase):
    def test_normalize_title_and_dedupe_by_id_and_title(self) -> None:
        first = make_candidate("Lewis Hamilton Onboard Pole Lap (Official Video)", id="abc12345678")
        second = make_candidate("LEWIS HAMILTON - Onboard Pole Lap [4K HD]", id="zzz99999999")
        same_id = make_candidate("Lewis Hamilton Onboard Pole Lap", id="abc12345678")
        other = make_candidate("Lewis Hamilton Interview", id="def12345678")
        self.assertEqual(verify.normalize_title(first["title"]), verify.normalize_title(second["title"]))
        self.assertEqual(verify.normalize_title(first["title"]), "lewis hamilton onboard pole lap")
        self.assertNotEqual(verify.normalize_title(first["title"]), verify.normalize_title(other["title"]))

        kept = verify.dedupe_candidates([first, second, same_id, other])
        self.assertEqual([item["id"] for item in kept], ["abc12345678", "def12345678"])

        seen = {"title:" + verify.normalize_title(second["title"])}
        self.assertEqual(verify.dedupe_candidates([first, other], seen=seen), [other])

    def test_rank_candidates_dedupes_title_and_keeps_compat_fields(self) -> None:
        first = make_candidate("Lewis Hamilton Onboard Pole Lap (Official Video)", id="abc12345678", views=500)
        second = make_candidate(
            "LEWIS HAMILTON - Onboard Pole Lap [4K HD]", id="zzz99999999", views=900_000,
        )
        other = make_candidate("Lewis Hamilton Interview", id="def12345678", views=1000)
        seen: set[str] = set()
        picked = sa.rank_candidates([first, second, other], "Lewis Hamilton", "onboard", 5, seen)
        # Same normalised title: only one survives, and the view tie-breaker keeps the popular one.
        self.assertEqual([item["id"] for item in picked], ["zzz99999999", "def12345678"])
        self.assertIn("zzz99999999", seen)
        self.assertIn("title:lewis hamilton onboard pole lap", seen)
        self.assertNotIn("abc12345678", seen)
        for item in picked:
            self.assertIn("score", item)
            self.assertIn("confidence", item)
            self.assertIn("signals", item)
            self.assertGreaterEqual(item["confidence"], 0.0)
            self.assertLessEqual(item["confidence"], 1.0)


FAKE_VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.500
Welcome back to the show with Lewis Hamilton

00:00:03.500 --> 00:00:03.500
Welcome back to the show with Lewis Hamilton

00:01:12.000 --> 00:01:15.250
<v Speaker>Here is the <c>onboard</c> pole lap</v>

00:01:15.250 --> 00:01:18.000
through the first corner

00:02:10.500 --> 00:02:14.000
Now let us talk about the interview
"""

FAKE_DEEP_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if "--version" in args:
    print("fake-yt-dlp-deep 1.0"); sys.exit(0)
mode = os.environ.get("FAKE_DEEP_MODE", "full")
template = args[args.index("-o") + 1]
base = Path(template.replace("%(id)s.%(ext)s", ""))
base.mkdir(parents=True, exist_ok=True)
if mode == "fail":
    print("ERROR: Video unavailable", file=sys.stderr); sys.exit(1)
vid = "abc123def45"
chapters = [
    {"title": "Lewis Hamilton intro", "start_time": 0, "end_time": 60},
    {"title": "Onboard pole lap", "start_time": 72, "end_time": 115},
    {"title": "Interview", "start_time": 130, "end_time": 160},
] if mode not in ("empty", "nochapters") else []
manual = {"en-US-hash123": [{"ext": "vtt"}]} if mode in ("full", "nochapters", "noisy_failure") else {}
auto = {"en-orig": [{"ext": "vtt"}], "en": [{"ext": "vtt"}]} if mode in ("full", "auto_only", "noisy_failure") else {}
info = {
    "id": vid,
    "title": "Lewis Hamilton Onboard Pole Lap",
    "channel": "FORMULA 1",
    "channel_is_verified": True,
    "duration": 180,
    "upload_date": "20240601",
    "description": "Onboard pole lap from Monaco 2024.",
    "tags": ["f1", "onboard"],
    "chapters": chapters,
    "subtitles": manual,
    "automatic_captions": auto,
}
(base / f"{vid}.info.json").write_text(json.dumps(info), encoding="utf-8")
if mode in ("full", "nochapters", "noisy_failure"):
    (base / f"{vid}.en-US.vtt").write_text(os.environ.get("FAKE_DEEP_VTT", ""), encoding="utf-8")
if mode in ("auto_only", "noisy_failure"):
    (base / f"{vid}.en.vtt").write_text(os.environ.get("FAKE_DEEP_VTT", ""), encoding="utf-8")
if mode == "noisy_failure":
    print("ERROR: Unable to download video subtitles", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
'''


class DeepEvidenceTests(unittest.TestCase):
    def test_extract_youtube_id(self) -> None:
        self.assertEqual(verify.extract_youtube_id("https://www.youtube.com/watch?v=AI3JzYCL3K0"), "AI3JzYCL3K0")
        self.assertEqual(verify.extract_youtube_id("https://youtu.be/AI3JzYCL3K0?t=12"), "AI3JzYCL3K0")
        self.assertEqual(verify.extract_youtube_id("https://www.youtube.com/shorts/AI3JzYCL3K0"), "AI3JzYCL3K0")
        self.assertEqual(verify.extract_youtube_id("https://www.youtube.com/embed/AI3JzYCL3K0"), "AI3JzYCL3K0")
        self.assertEqual(verify.extract_youtube_id("AI3JzYCL3K0"), "AI3JzYCL3K0")
        self.assertIsNone(verify.extract_youtube_id("https://example.com/watch?v=AI3JzYCL3K0"))
        self.assertIsNone(verify.extract_youtube_id("too-short"))
        self.assertIsNone(verify.extract_youtube_id(""))

    def test_parse_vtt_dedupes_rolling_lines_and_strips_tags(self) -> None:
        cues = verify.parse_vtt(FAKE_VTT)
        self.assertEqual(len(cues), 4)
        self.assertAlmostEqual(cues[0]["start"], 1.0)
        self.assertAlmostEqual(cues[1]["start"], 72.0)
        self.assertAlmostEqual(cues[1]["end"], 75.25)
        self.assertEqual(cues[1]["text"], "Here is the onboard pole lap")
        self.assertIn("interview", cues[3]["text"])
        self.assertEqual(verify.parse_vtt("")[:], [])
        self.assertEqual(verify.parse_vtt("not a caption file"), [])

    def test_match_evidence_chapters_and_transcript(self) -> None:
        cues = verify.parse_vtt(FAKE_VTT)
        evidence = {
            "chapters": [
                {"title": "Lewis Hamilton intro", "start": 0, "end": 60},
                {"title": "Onboard pole lap", "start": 72, "end": 115},
            ],
            "transcript": {"language": "en-US", "kind": "manual", "cues": cues},
        }
        result = verify.match_evidence(evidence, ["onboard", "pole lap", "cockpit"])
        found = {(match["source"], round(match["start"], 1)) for match in result["matches"]}
        self.assertIn(("chapter", 72.0), found)
        self.assertIn(("transcript", 72.0), found)
        self.assertEqual(result["chapter_hits"], 1)
        self.assertEqual(result["transcript_hits"], 1)
        self.assertEqual(result["matched_terms"], ["onboard", "pole lap"])
        self.assertTrue(all(match["end"] is not None for match in result["matches"]))

        interviews = verify.match_evidence(evidence, "interviews")
        self.assertTrue(
            any(match["source"] == "transcript" and abs(match["start"] - 130.5) < 0.01 for match in interviews["matches"])
        )
        self.assertEqual(verify.match_evidence(evidence, [])["matches"], [])
        self.assertEqual(verify.match_evidence({"chapters": [], "transcript": None}, ["onboard"])["matches"], [])
        capped = verify.match_evidence(evidence, ["onboard"], max_matches=1)
        self.assertEqual(len(capped["matches"]), 1)

    def test_apply_lookup_updates_confidence_signals_and_penalties(self) -> None:
        intent = verify.parse_intent("Lewis Hamilton", "onboard")
        candidate = make_candidate(
            "Lewis Hamilton Onboard Pole Lap", id="abc123def45", channel="FORMULA 1", verified=True, duration=180,
        )
        base = verify.verify_candidate(candidate, intent)
        rich = {
            "ok": True,
            "status": "ok",
            "available": True,
            "chapters_count": 2,
            "transcript": {"language": "en", "kind": "manual", "cues": 10},
            "matches": [
                {"source": "chapter", "start": 72.0, "end": 115.0, "text": "Onboard pole lap", "terms": ["onboard"], "score": 0.95},
                {"source": "transcript", "start": 72.0, "end": 78.0, "text": "Here is the onboard pole lap", "terms": ["onboard", "pole lap"], "score": 0.8},
            ],
            "matched_terms": ["onboard", "pole lap"],
            "subject_mentioned": True,
            "subject_matches": [
                {"source": "chapter", "start": 72.0, "end": 115.0, "text": "Onboard pole lap", "terms": ["hamilton"], "score": 0.95},
            ],
            "year_confirmed": False,
            "notes": [],
            "error": None,
            "cached": False,
            "video_id": "abc123def45",
        }
        updated = verify.apply_lookup(base, intent, rich)
        updated_codes = codes(updated)
        self.assertIn("deep_chapter_match", updated_codes)
        self.assertIn("deep_transcript_match", updated_codes)
        self.assertIn("deep_subject_mention", updated_codes)
        self.assertGreater(updated["confidence"], base["confidence"])
        self.assertGreater(updated["score"], base["score"])
        self.assertAlmostEqual(updated["deep_delta"], 1.15, places=2)
        self.assertLessEqual(updated["confidence"], 1.0)
        self.assertTrue(any("1:12" in signal["label"] for signal in updated["signals"]))

        no_hit = dict(rich, matches=[], subject_mentioned=False, year_confirmed=False)
        dropped = verify.apply_lookup(base, intent, no_hit)
        self.assertIn("deep_no_match", codes(dropped))
        self.assertLess(dropped["confidence"], base["confidence"])

        unchanged_cases = (
            ({"ok": False, "error": "yt-dlp timed out after 3s"}, "deep_unavailable"),
            ({"ok": True, "available": False, "status": "no_data"}, "deep_no_data"),
        )
        for lookup, expected_code in unchanged_cases:
            same = verify.apply_lookup(base, intent, lookup)
            self.assertEqual(same["confidence"], base["confidence"])
            self.assertIn(expected_code, codes(same))

        summary = verify.summarize_lookup(rich)
        json.dumps(summary)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["chapters"], 2)
        self.assertEqual(summary["matches"][0]["start"], 72.0)

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_lookup_missing_chapters_and_subtitles_is_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = self._write_fake(root)
            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "empty", "FAKE_DEEP_VTT": FAKE_VTT}):
                empty = verify.lookup_video_moments(
                    "https://www.youtube.com/watch?v=abc123def45", ["onboard"], str(fake), cache_dir=root / "cache-empty"
                )
            self.assertTrue(empty["ok"])
            self.assertEqual(empty["status"], "no_data")
            self.assertFalse(empty["available"])
            self.assertEqual(empty["matches"], [])
            self.assertEqual(empty["chapters_count"], 0)
            self.assertIsNone(empty["transcript"])
            self.assertTrue(any("no chapters or subtitles" in note for note in empty["notes"]))

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "nochapters", "FAKE_DEEP_VTT": FAKE_VTT}):
                subs_only = verify.lookup_video_moments(
                    "abc123def45", ["onboard"], str(fake), cache_dir=root / "cache-nochapters"
                )
            self.assertTrue(subs_only["ok"])
            self.assertEqual(subs_only["status"], "ok")
            self.assertEqual(subs_only["chapters_count"], 0)
            self.assertEqual(subs_only["transcript"]["kind"], "manual")
            self.assertTrue(any(match["source"] == "transcript" for match in subs_only["matches"]))
            self.assertFalse(any(match["source"] == "chapter" for match in subs_only["matches"]))

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "auto_only", "FAKE_DEEP_VTT": FAKE_VTT}):
                auto = verify.lookup_video_moments(
                    "abc123def45", ["onboard"], str(fake), cache_dir=root / "cache-auto"
                )
            self.assertTrue(auto["ok"])
            self.assertEqual(auto["transcript"]["kind"], "auto")
            self.assertEqual(auto["transcript"]["language"], "en")
            self.assertTrue(auto["matches"])

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_lookup_timeout_failures_and_noisy_exit_are_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = self._write_fake(root)
            cache = root / "cache"
            timeout_exc = verify.subprocess.TimeoutExpired(cmd=["yt-dlp"], timeout=3)
            with mock.patch.object(verify.subprocess, "run", side_effect=timeout_exc):
                timed = verify.lookup_video_moments("abc123def45", ["onboard"], str(fake), cache_dir=cache, timeout=3)
            self.assertFalse(timed["ok"])
            self.assertEqual(timed["status"], "error")
            self.assertIn("timed out", timed["error"])
            self.assertFalse((cache / "abc123def45.json").exists())

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "fail"}):
                failed = verify.lookup_video_moments("abc123def45", ["onboard"], str(fake), cache_dir=cache)
            self.assertFalse(failed["ok"])
            self.assertIn("Video unavailable", failed["error"] or "")
            self.assertFalse((cache / "abc123def45.json").exists())

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "noisy_failure", "FAKE_DEEP_VTT": FAKE_VTT}):
                noisy = verify.lookup_video_moments("abc123def45", ["interview"], str(fake), cache_dir=cache)
            self.assertTrue(noisy["ok"])
            self.assertEqual(noisy["status"], "ok")
            self.assertTrue(any("yt-dlp reported" in note for note in noisy["notes"]))
            self.assertTrue(noisy["matches"])

            not_youtube = verify.lookup_video_moments("https://example.com/video", ["x"], str(fake), cache_dir=root / "cache-x")
            self.assertFalse(not_youtube["ok"])
            self.assertIn("not a YouTube", not_youtube["error"] or "")
            no_binary = verify.lookup_video_moments("abc123def45", ["x"], None, cache_dir=root / "cache-none")
            self.assertFalse(no_binary["ok"])
            self.assertIn("yt-dlp", no_binary["error"] or "")

    @unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
    def test_lookup_uses_skip_download_and_caches_per_video_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = self._write_fake(root)
            cache = root / "cache"
            calls: list[list[str]] = []
            real_run = verify.subprocess.run

            def spy(command, *args, **kwargs):
                calls.append(list(command))
                return real_run(command, *args, **kwargs)

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "full", "FAKE_DEEP_VTT": FAKE_VTT}), mock.patch.object(
                verify.subprocess, "run", side_effect=spy
            ):
                first = verify.lookup_video_moments(
                    "https://www.youtube.com/watch?v=abc123def45",
                    ["onboard", "pole lap"],
                    str(fake),
                    subject_terms=["Lewis Hamilton", "hamilton"],
                    years=[2024],
                    cache_dir=cache,
                    timeout=20,
                )
            self.assertEqual(len(calls), 1)
            command = calls[0]
            self.assertIn("--skip-download", command)
            self.assertIn("--write-info-json", command)
            self.assertIn("--write-subs", command)
            self.assertIn("--write-auto-subs", command)
            self.assertIn("--no-playlist", command)
            self.assertEqual(command[-2:], ["--", "https://www.youtube.com/watch?v=abc123def45"])
            self.assertTrue((cache / "abc123def45.json").exists())

            self.assertTrue(first["ok"])
            self.assertEqual(first["status"], "ok")
            self.assertFalse(first["cached"])
            self.assertEqual(first["chapters_count"], 3)
            self.assertEqual(first["transcript"], {"language": "en-US", "kind": "manual", "cues": 4})
            self.assertTrue(first["subject_mentioned"])
            self.assertTrue(first["year_confirmed"])
            starts = {(match["source"], round(match["start"], 1)) for match in first["matches"]}
            self.assertIn(("chapter", 72.0), starts)
            self.assertIn(("transcript", 72.0), starts)

            with mock.patch.object(verify.subprocess, "run", side_effect=AssertionError("cache should be used")):
                again = verify.lookup_video_moments("abc123def45", ["interview"], str(fake), cache_dir=cache)
            self.assertTrue(again["ok"])
            self.assertTrue(again["cached"])
            self.assertTrue(
                any(
                    match["source"] == "transcript" and abs(match["start"] - 130.5) < 0.01
                    for match in again["matches"]
                )
            )

            with mock.patch.dict(os.environ, {"FAKE_DEEP_MODE": "full", "FAKE_DEEP_VTT": FAKE_VTT}):
                no_cache_dir = root / "other-cache"
                fresh = verify.lookup_video_moments("abc123def45", ["interview"], str(fake), cache_dir=no_cache_dir)
            self.assertFalse(fresh["cached"])
            self.assertTrue(fresh["ok"])

    @staticmethod
    def _write_fake(root: Path) -> Path:
        fake = root / "fake-yt-dlp-deep"
        fake.write_text(FAKE_DEEP_YTDLP, encoding="utf-8")
        fake.chmod(0o755)
        return fake


class FindIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"SOURCE_ANYTHING_CACHE": str(self.root / "cache")})
        self._env.start()
        self.raw = {
            "Lewis Hamilton onboard": [
                {
                    "id": "good0000001", "title": "Lewis Hamilton Onboard Pole Lap | Monaco 2019",
                    "channel": "FORMULA 1", "verified": True, "duration": 180, "views": 1_000_000,
                    "url": "https://www.youtube.com/watch?v=good0000001",
                },
                {
                    "id": "clone000001", "title": "Lewis Hamilton Onboard Pole Lap (Official Video)",
                    "channel": "F1 Fan Reuploads", "verified": False, "duration": 180, "views": 500,
                    "url": "https://www.youtube.com/watch?v=clone000001",
                },
                {
                    "id": "bad00000001", "title": "Cooking pasta recipe", "channel": "Chef",
                    "verified": False, "duration": 300, "views": 10_000,
                    "url": "https://www.youtube.com/watch?v=bad00000001",
                },
                {
                    "id": "short000001", "title": "Lewis Hamilton Onboard Pole Lap #shorts", "channel": "Clips",
                    "verified": False, "duration": 45, "views": 50_000,
                    "url": "https://www.youtube.com/watch?v=short000001",
                },
                {
                    "id": "shared00001", "title": "Lewis Hamilton Interview 2021", "channel": "FORMULA 1",
                    "verified": True, "duration": 500, "views": 50_000,
                    "url": "https://www.youtube.com/watch?v=shared00001",
                },
                {
                    "id": "good0000002", "title": "Lewis Hamilton Onboard Telemetry Explained",
                    "channel": "F1 Tech", "verified": False, "duration": 240, "views": 5_000,
                    "url": "https://www.youtube.com/watch?v=good0000002",
                },
            ],
            "Lewis Hamilton interview": [
                {
                    "id": "shared00001", "title": "Lewis Hamilton Interview 2021", "channel": "FORMULA 1",
                    "verified": True, "duration": 500, "views": 50_000,
                    "url": "https://www.youtube.com/watch?v=shared00001",
                },
                {
                    "id": "fan00000001", "title": "Lewis Hamilton Interview [FAN EDIT]", "channel": "LH Fan Edits",
                    "verified": False, "duration": 600, "views": 2_000,
                    "url": "https://www.youtube.com/watch?v=fan00000001",
                },
                {
                    "id": "bad00000002", "title": "Hamilton: An American Musical (Official Video)",
                    "channel": "Lin-Manuel Miranda", "verified": True, "duration": 200, "views": 5_000_000,
                    "url": "https://www.youtube.com/watch?v=bad00000002",
                },
            ],
        }

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _fake_search(self, ytdlp, query, fetch_n, timeout=90):
        return [dict(item) for item in self.raw.get(query, [])]

    def test_find_uses_verify_ranks_and_dedupes_across_angles(self) -> None:
        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", side_effect=self._fake_search
        ), mock.patch.object(sa.verify, "lookup_video_moments") as lookup:
            payload = sa.run_find(
                "Lewis Hamilton", pack="motorsport", per_angle=2, sources=["youtube"], allow_install=False
            )
        lookup.assert_not_called()
        angles = {angle["name"]: angle for angle in payload["angles"]}
        onboard = angles["onboard"]["candidates"]
        interview = angles["interview"]["candidates"]
        self.assertEqual([item["id"] for item in onboard], ["good0000001", "good0000002"])
        self.assertEqual([item["id"] for item in interview], ["shared00001", "fan00000001"])
        all_ids = [item["id"] for angle in payload["angles"] for item in angle["candidates"]]
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertNotIn("clone000001", all_ids)
        self.assertNotIn("bad00000001", all_ids)

        for candidate in onboard + interview:
            self.assertIn("score", candidate)
            self.assertIn("confidence", candidate)
            self.assertTrue(candidate["signals"])
            self.assertGreaterEqual(candidate["confidence"], 0.0)
            self.assertLessEqual(candidate["confidence"], 1.0)
        self.assertGreater(onboard[0]["confidence"], 0.9)
        self.assertIn("subject_exact", codes(onboard[0]))
        self.assertIn("angle_match", codes(onboard[0]))
        self.assertIn("fan_upload", codes(interview[1]))
        self.assertGreater(interview[0]["confidence"], interview[1]["confidence"])

        verification = payload["verification"]
        self.assertEqual(verification["engine"], "verify")
        self.assertFalse(verification["deep"])
        self.assertEqual(verification["deep_checked"], 0)
        self.assertEqual(verification["intent"]["sport_codes"], ["motorsport"])
        json.dumps(payload)
        text = sa.render_find_markdown(payload)
        self.assertIn("confidence 0.9", text)
        self.assertIn("signals:", text)
        self.assertIn("Verification focus: sport: motorsport.", text)

    def test_find_deep_enriches_finalists_reports_moments_and_resorts(self) -> None:
        calls: list[tuple[str, list[str], dict]] = []

        def fake_lookup(target, query_terms, ytdlp, **kwargs):
            calls.append((str(target), list(query_terms), kwargs))
            video_id = verify.extract_youtube_id(target)
            base = {
                "ok": True, "video_id": video_id, "cached": False, "status": "ok", "error": None,
                "notes": [], "available": True, "chapters_count": 1,
                "transcript": {"language": "en", "kind": "manual", "cues": 6},
                "matches": [], "matched_terms": [], "subject_mentioned": False,
                "subject_matches": [], "year_confirmed": False, "upload_date": "20190601",
            }
            if video_id == "good0000002":
                base["matches"] = [
                    {
                        "source": "chapter", "start": 72.0, "end": 115.0, "text": "Onboard telemetry",
                        "terms": ["onboard"], "score": 0.95,
                    },
                    {
                        "source": "transcript", "start": 72.0, "end": 78.0, "text": "Let's look at the onboard telemetry",
                        "terms": ["onboard"], "score": 0.7,
                    },
                ]
                base["subject_mentioned"] = True
                base["subject_matches"] = [
                    {"source": "chapter", "start": 5.0, "end": 20.0, "text": "Lewis Hamilton onboard", "terms": ["lewis hamilton"], "score": 0.95},
                ]
            elif video_id == "fan00000001":
                base.update(
                    status="no_data", available=False, chapters_count=0, transcript=None,
                    notes=["no chapters or subtitles available"],
                )
            return base

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", side_effect=self._fake_search
        ), mock.patch.object(sa.verify, "lookup_video_moments", side_effect=fake_lookup):
            payload = sa.run_find(
                "Lewis Hamilton", pack="motorsport", per_angle=2, sources=["youtube"],
                allow_install=False, deep=True,
            )

        self.assertEqual(len(calls), 4)
        onboard_call = next(call for call in calls if call[0].endswith("good0000001"))
        self.assertIn("onboard", onboard_call[1])
        self.assertEqual(onboard_call[2]["timeout"], 45)
        self.assertTrue(str(onboard_call[2]["cache_dir"]).endswith("verify"))
        self.assertIn("lewis hamilton", [term.lower() for term in onboard_call[2]["subject_terms"]])

        angles = {angle["name"]: angle for angle in payload["angles"]}
        onboard = angles["onboard"]["candidates"]
        interview = angles["interview"]["candidates"]
        # good1 lost a little confidence to deep_no_match; good2 gained chapter/transcript/subject evidence.
        self.assertEqual([item["id"] for item in onboard], ["good0000002", "good0000001"])
        self.assertGreater(onboard[0]["confidence"], onboard[1]["confidence"])
        deep_codes = codes(onboard[0])
        self.assertIn("deep_chapter_match", deep_codes)
        self.assertIn("deep_transcript_match", deep_codes)
        self.assertIn("deep_subject_mention", deep_codes)
        self.assertEqual(onboard[0]["deep"]["status"], "ok")
        self.assertEqual(onboard[0]["deep"]["matches"][0]["start"], 72.0)
        self.assertEqual(onboard[0]["deep"]["chapters"], 1)
        self.assertIn("deep_no_match", codes(onboard[1]))

        # fan1 had no chapters/subtitles: confidence is unchanged and deep_no_data is noted.
        fan_intent = verify.parse_intent("Lewis Hamilton", "interview", pack="motorsport")
        fan_base = verify.verify_candidate(self.raw["Lewis Hamilton interview"][1], fan_intent)
        self.assertEqual(interview[1]["id"], "fan00000001")
        self.assertEqual(interview[1]["confidence"], fan_base["confidence"])
        self.assertIn("deep_no_data", codes(interview[1]))
        self.assertEqual(interview[1]["deep"]["status"], "no_data")

        verification = payload["verification"]
        self.assertTrue(verification["deep"])
        self.assertEqual(verification["deep_checked"], 4)
        json.dumps(payload)
        text = sa.render_find_markdown(payload)
        self.assertIn("Deep check:", text)
        self.assertIn("moments: 1:12–1:55 [chapter] \"Onboard telemetry\"", text)
        self.assertIn("moments: none (no chapters or subtitles found)", text)

    def test_find_deep_skips_cleanly_without_ytdlp_or_youtube(self) -> None:
        with mock.patch.object(sa, "find_ytdlp", return_value=None):
            payload = sa.run_find("Lewis Hamilton", sources=["youtube"], allow_install=False, deep=True)
        self.assertFalse(payload["youtube_searched"])
        self.assertEqual(payload["verification"]["deep_checked"], 0)
        self.assertTrue(any("yt-dlp is not available" in error["message"] for error in payload["errors"]))
        json.dumps(payload)

        fake_open = {"query": "Lewis Hamilton", "kind": "image", "results": [], "errors": []}
        with mock.patch.object(sa.scout, "scout", return_value=dict(fake_open)):
            payload = sa.run_find("Lewis Hamilton", sources=["wikimedia"], kind="image", allow_install=False, deep=True)
        self.assertTrue(any(error.get("source") == "deep" for error in payload["errors"]))
        json.dumps(payload)

    def test_markdown_renders_confidence_signals_and_focus(self) -> None:
        payload = {
            "subject": "Lewis Hamilton",
            "pack": "motorsport",
            "youtube_searched": True,
            "angles": [
                {
                    "name": "onboard",
                    "query": "Lewis Hamilton onboard",
                    "candidates": [
                        {
                            "title": "Lewis Hamilton Onboard Pole Lap",
                            "channel": "FORMULA 1",
                            "duration": 180,
                            "views": 1_000_000,
                            "url": "https://www.youtube.com/watch?v=good0000001",
                            "score": 5.0,
                            "confidence": 0.93,
                            "signals": [
                                {"code": "subject_exact", "label": "title contains exact subject phrase 'lewis hamilton'", "weight": 2.4},
                                {"code": "angle_match", "label": "angle match: 'onboard'", "weight": 1.2},
                                {"code": "fan_upload", "label": "fan/clip upload markers in channel 'X'", "weight": -1.6},
                            ],
                            "deep": {
                                "status": "ok",
                                "chapters": 2,
                                "transcript": {"language": "en", "kind": "manual", "cues": 10},
                                "matches": [
                                    {"source": "chapter", "start": 72.0, "end": 115.0, "text": "Onboard pole lap", "terms": ["onboard"], "score": 0.95},
                                ],
                            },
                        }
                    ],
                }
            ],
            "open": None,
            "errors": [],
            "downloads": [],
            "verification": {
                "engine": "verify",
                "deep": True,
                "intent": {"years": [2019], "exclusions": ["soccer"], "sport_codes": ["motorsport"], "shots": True},
            },
        }
        text = sa.render_find_markdown(payload)
        self.assertIn("confidence 0.93", text)
        self.assertIn("signals: + title contains exact subject phrase 'lewis hamilton'", text)
        self.assertIn("- fan/clip upload markers in channel 'X'", text)
        self.assertIn("moments: 1:12–1:55 [chapter] \"Onboard pole lap\"", text)
        self.assertIn("Verification focus: year 2019 · excluding 'soccer' · sport: motorsport · shots (short clips).", text)
        self.assertIn("Deep check: chapters and captions inspected for finalists (metadata only).", text)

        error_payload = json.loads(json.dumps(payload))
        error_payload["angles"][0]["candidates"][0]["deep"] = {"status": "error", "error": "yt-dlp timed out after 45s", "matches": []}
        self.assertIn("moments: unavailable (yt-dlp timed out after 45s)", sa.render_find_markdown(error_payload))

    def test_cli_find_flags_are_wired_to_run_find(self) -> None:
        args = sa.build_parser().parse_args(
            ["find", "Lewis Hamilton", "--deep", "--words", "not soccer", "--per-angle", "2", "--json"]
        )
        self.assertTrue(args.deep)
        self.assertEqual(args.words, "not soccer")
        self.assertEqual(args.per_angle, 2)
        fake_payload = {
            "subject": "Lewis Hamilton",
            "pack": None,
            "youtube_searched": False,
            "open_searched": False,
            "angles": [],
            "open": None,
            "errors": [],
            "downloads": [],
            "download_errors": [],
        }
        stdout = io.StringIO()
        with mock.patch.object(sa, "run_find", return_value=fake_payload) as runner, contextlib.redirect_stdout(stdout):
            code = sa.cmd_find(args)
        self.assertEqual(code, 0)
        kwargs = runner.call_args.kwargs
        self.assertTrue(kwargs["deep"])
        self.assertEqual(kwargs["user_words"], "not soccer")
        self.assertEqual(json.loads(stdout.getvalue())["subject"], "Lewis Hamilton")


if __name__ == "__main__":
    unittest.main()

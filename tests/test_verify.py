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
        chapter_signal = next(s for s in updated["signals"] if s["code"] == "deep_chapter_match")
        transcript_signal = next(s for s in updated["signals"] if s["code"] == "deep_transcript_match")
        self.assertLess(chapter_signal["weight"], transcript_signal["weight"])
        self.assertGreater(updated["confidence"], base["confidence"])
        self.assertGreater(updated["score"], base["score"])
        self.assertAlmostEqual(updated["deep_delta"], 1.15, places=2)
        self.assertLessEqual(updated["confidence"], 1.0)
        self.assertTrue(any("1:12" in signal["label"] for signal in updated["signals"]))

        no_hit = dict(rich, matches=[], subject_mentioned=False, year_confirmed=False)
        dropped = verify.apply_lookup(base, intent, no_hit)
        self.assertIn("deep_no_match", codes(dropped))
        self.assertEqual(dropped["deep_delta"], 0.0)
        self.assertEqual(dropped["score"], base["score"])
        self.assertEqual(dropped["confidence"], base["confidence"])
        no_match_signal = next(s for s in dropped["signals"] if s["code"] == "deep_no_match")
        self.assertEqual(no_match_signal["weight"], 0.0)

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
                    "channel": "Racing Channel", "verified": True, "duration": 180, "views": 1_000_000,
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
                    "id": "good0000002", "title": "Lewis Hamilton Onboard Telemetry",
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
        parser = sa.build_parser()
        defaults = parser.parse_args(["find", "Lewis Hamilton"])
        self.assertIsNone(defaults.min_confidence)
        self.assertEqual(defaults.min_height, "auto")
        self.assertEqual(defaults.total_mb, sa.FIND_DEFAULT_TOTAL_MB)
        self.assertFalse(defaults.dry_run)
        self.assertFalse(defaults.archive)
        args = parser.parse_args(
            [
                "find", "Lewis Hamilton", "--deep", "--words", "not soccer", "--per-angle", "2",
                "--min-confidence", "0.75", "--min-height", "720", "--json",
            ]
        )
        self.assertTrue(args.deep)
        self.assertEqual(args.words, "not soccer")
        self.assertEqual(args.per_angle, 2)
        self.assertAlmostEqual(args.min_confidence, 0.75)
        self.assertEqual(args.min_height, 720)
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
        self.assertAlmostEqual(kwargs["min_confidence"], 0.75)
        self.assertEqual(kwargs["min_height"], 720)
        self.assertEqual(json.loads(stdout.getvalue())["subject"], "Lewis Hamilton")


class IntentClassificationTests(unittest.TestCase):
    def test_news_event_vs_entity_vs_generic_classification(self) -> None:
        kerch = verify.parse_intent("Kerch Bridge strike December 2026")
        self.assertEqual(kerch.kind, "event")
        self.assertEqual(kerch.domain, "news")
        self.assertEqual(kerch.subject_tokens, ["kerch", "bridge"])
        self.assertEqual(kerch.soft_tokens, ["strike"])
        self.assertEqual(kerch.date_tokens, ["december"])
        self.assertEqual(kerch.years, [2026])
        self.assertEqual(kerch.core_subject, "kerch bridge")

        tel = verify.parse_intent("Tel Aviv protests December 2026")
        self.assertEqual(tel.kind, "event")
        self.assertEqual(tel.subject_tokens, ["tel", "aviv"])
        self.assertEqual(tel.soft_tokens, ["protests"])
        self.assertEqual(tel.date_tokens, ["december"])
        self.assertEqual(tel.years, [2026])

        france = verify.parse_intent("France cost-of-living protests December 2026")
        self.assertEqual(france.kind, "event")
        self.assertEqual(france.subject_tokens, ["france"])
        self.assertEqual(france.soft_tokens, ["cost", "living", "protests"])
        self.assertEqual(france.date_tokens, ["december"])
        self.assertEqual(france.years, [2026])

        generic = verify.parse_intent("rainy city street at night b-roll")
        self.assertEqual(generic.kind, "generic")
        self.assertEqual(generic.subject_tokens, ["rainy", "city", "street", "night"])
        self.assertEqual(generic.soft_tokens, ["b", "roll"])
        self.assertEqual(generic.date_tokens, [])

        product = verify.parse_intent("humanoid robots 2026")
        self.assertEqual(product.kind, "entity")
        self.assertEqual(product.domain, "product_tech")
        self.assertEqual(product.subject_tokens, ["humanoid", "robots"])
        self.assertEqual(product.years, [2026])
        self.assertEqual(product.soft_tokens, [])

        entity = verify.parse_intent("India vs Australia 2023 World Cup final")
        self.assertEqual(entity.kind, "entity")
        self.assertIsNone(entity.domain)
        self.assertEqual(entity.soft_tokens, [])

        # Custom/generic angle packs must not disable event classification;
        # only built-in sport packs (e.g. football) suppress news/event terms.
        custom = verify.parse_intent("Kerch Bridge strike December 2026", "explosion", pack="custom")
        self.assertEqual(custom.kind, "event")
        self.assertEqual(custom.subject_tokens, ["kerch", "bridge"])
        generic_pack = verify.parse_intent("Tel Aviv protests December 2026", "crowd", pack="generic")
        self.assertEqual(generic_pack.kind, "event")
        sport_pack = verify.parse_intent("football strike December 2026", "goals", pack="football")
        self.assertEqual(sport_pack.kind, "entity")
        self.assertIn("strike", sport_pack.subject_tokens)

    def test_broll_angle_stemming_lemmas_and_generic_soft_hints(self) -> None:
        intent = verify.parse_intent("rainy city street at night b-roll", "rain")
        self.assertEqual(intent.kind, "generic")
        # rain / rainy / raining match the same angle via lemma canonicalisation.
        for title in ("Rainy Night City Street Loop", "Raining Night City Street", "Rain Night City Street"):
            result = verify.verify_candidate(
                make_candidate(title, id="stem", channel="Stock Loops", verified=True,
                               duration=45, width=3840, height=2160),
                intent,
            )
            self.assertIn("angle_match", codes(result), title)
            self.assertNotIn("angle_missing", codes(result), title)
        # neon / neon-lit / neon lights match each other.
        neon = verify.parse_intent("city street at night", "neon", pack="broll")
        self.assertEqual(neon.kind, "generic")
        for title in ("Neon City Street", "Neon-Lit City Street", "Neon Lights City Street"):
            result = verify.verify_candidate(
                make_candidate(title, id="neon", channel="Stock", duration=30, width=1920, height=1080),
                neon,
            )
            self.assertIn("angle_match", codes(result), title)
        neon_lit = verify.parse_intent("city street at night b-roll", "neon-lit")
        lit_result = verify.verify_candidate(
            make_candidate("Neon Lights City Street", id="lit", channel="Stock", duration=30,
                           width=1920, height=1080),
            neon_lit,
        )
        self.assertIn("angle_match", codes(lit_result))

        # Generic missing angle is a soft hint when the subject is fully covered.
        soft = verify.verify_candidate(
            make_candidate("Rainy Night City Street Loop", id="soft", channel="Stock", verified=True,
                           duration=45, width=3840, height=2160),
            verify.parse_intent("rainy city street at night b-roll", "neon"),
        )
        soft_missing = next(s for s in soft["signals"] if s["code"] == "angle_missing")
        self.assertAlmostEqual(soft_missing["weight"], -0.3)
        # Entity requests keep the strict angle penalty.
        entity = verify.parse_intent("Lewis Hamilton", "onboard")
        entity_result = verify.verify_candidate(
            make_candidate("Lewis Hamilton Full Interview", id="ent", channel="FORMULA 1",
                           verified=True, duration=180),
            entity,
        )
        entity_missing = next(s for s in entity_result["signals"] if s["code"] == "angle_missing")
        self.assertAlmostEqual(entity_missing["weight"], -1.8)

        # Explicit --words constraints stay hard even on generic b-roll requests.
        constrained = verify.parse_intent("rainy city street b-roll", "rain", "neon")
        self.assertIn("neon", constrained.subject_tokens)
        missing_word = verify.verify_candidate(
            make_candidate("Rainy City Street Loop", id="word", channel="Stock", verified=True,
                           duration=45, width=3840, height=2160),
            constrained,
        )
        present_word = verify.verify_candidate(
            make_candidate("Rainy Neon City Street Loop", id="word2", channel="Stock", verified=True,
                           duration=45, width=3840, height=2160),
            constrained,
        )
        self.assertNotIn("subject_full", codes(missing_word))
        self.assertIn("subject_partial", codes(missing_word))
        self.assertIn("subject_full", codes(present_word))
        self.assertGreater(present_word["confidence"], missing_word["confidence"] + 0.2)

        # A pure generic presentation request leaves no hard subject tokens.
        pure = verify.parse_intent("b-roll", "rain")
        self.assertEqual(pure.kind, "generic")
        self.assertEqual(pure.subject_tokens, [])
        self.assertIn("b", pure.soft_tokens)

    def test_explicit_words_stay_hard_while_subject_event_words_are_soft(self) -> None:
        explicit = verify.parse_intent("Tel Aviv", None, "protests, 2026")
        self.assertEqual(explicit.kind, "entity")
        self.assertIn("protests", explicit.subject_tokens)
        self.assertEqual(explicit.soft_tokens, [])
        self.assertEqual(explicit.years, [2026])

        overridden = verify.parse_intent("Tel Aviv protests", None, "protests")
        self.assertIn("protests", overridden.subject_tokens)
        self.assertEqual(overridden.soft_tokens, [])

        constrained = verify.parse_intent("France cost-of-living protests", None, "not gaza, 2026")
        self.assertEqual(constrained.exclusions, [["gaza"]])
        self.assertEqual(constrained.years, [2026])
        self.assertIn("france", constrained.subject_tokens)


class NewsCalibrationTests(unittest.TestCase):
    def test_tel_aviv_event_relevant_clips_above_commentary_and_generic(self) -> None:
        intent = verify.parse_intent("Tel Aviv protests December 2026")
        relevant = verify.verify_candidate(
            make_candidate(
                "Tel Aviv protests: thousands rally against government", id="rel",
                channel="Reuters", verified=True, duration=120,
            ),
            intent,
        )
        clashes = verify.verify_candidate(
            make_candidate(
                "Tel Aviv clashes erupt as police disperse crowds", id="clash",
                channel="BBC News", verified=True, duration=180,
            ),
            intent,
        )
        commentary = verify.verify_candidate(
            make_candidate(
                "Tel Aviv Protests Explained: What Really Happened | Commentary", id="comm",
                channel="Geopolitics Explained", verified=False, duration=600,
            ),
            intent,
        )
        city_guide = verify.verify_candidate(
            make_candidate("Tel Aviv city guide 2026", id="city", channel="Random Vlogs", duration=180),
            intent,
        )
        self.assertIn("subject_exact", codes(relevant))
        self.assertIn("event_term_match", codes(relevant))
        self.assertIn("news_agency_channel", codes(relevant))
        self.assertGreaterEqual(relevant["confidence"], 0.8)
        self.assertGreaterEqual(clashes["confidence"], 0.8)
        self.assertIn("event_term_match", codes(clashes))
        self.assertGreater(relevant["confidence"], commentary["confidence"] + 0.15)
        self.assertGreater(relevant["confidence"], city_guide["confidence"])
        self.assertIn("low_value_title", codes(commentary))
        self.assertIn("event_terms_missing", codes(city_guide))
        self.assertNotIn("subject_partial", codes(relevant))
        # Missing event year is soft for news/event requests: neutral weight.
        year_signal = next(s for s in relevant["signals"] if s["code"] == "year_unverified")
        self.assertEqual(year_signal["weight"], 0.0)
        date_signal = next(s for s in relevant["signals"] if s["code"] == "date_unverified")
        self.assertEqual(date_signal["weight"], 0.0)

    def test_kerch_bridge_news_beats_commentary_and_year_mismatch(self) -> None:
        intent = verify.parse_intent("Kerch Bridge strike December 2026")
        news = verify.verify_candidate(
            make_candidate(
                "New Images Reveal Kerch Bridge Damage", id="news",
                channel="Reuters", verified=True, duration=180,
            ),
            intent,
        )
        commentary = verify.verify_candidate(
            make_candidate(
                "Kerch Bridge - December 18, 2026 Attack", id="comm",
                channel="Military Commentary", verified=False, duration=300,
            ),
            intent,
        )
        wrong_year = verify.verify_candidate(
            make_candidate(
                "Kerch Bridge attack 2024", id="old", channel="Some News", duration=180,
            ),
            intent,
        )
        self.assertGreaterEqual(news["confidence"], 0.85)
        self.assertIn("event_term_match", codes(news))
        self.assertIn("news_agency_channel", codes(news))
        self.assertIn("low_value_title", codes(commentary))
        self.assertGreater(news["confidence"], commentary["confidence"])
        self.assertIn("year_mismatch", codes(wrong_year))
        self.assertLessEqual(wrong_year["confidence"], verify.HARD_MISMATCH_CAP)
        self.assertGreater(news["confidence"], wrong_year["confidence"])

    def test_france_cost_of_living_demonym_and_soft_terms(self) -> None:
        intent = verify.parse_intent("France cost-of-living protests December 2026")
        outlet = verify.verify_candidate(
            make_candidate(
                "French protests over cost of living: What we know", id="fr",
                channel="France 24", verified=True, duration=180,
            ),
            intent,
        )
        generic = verify.verify_candidate(
            make_candidate("France football match highlights", id="fb", channel="Random Sports", duration=180),
            intent,
        )
        self.assertIn("subject_alias", codes(outlet))
        self.assertGreaterEqual(outlet["confidence"], 0.85)
        event_matches = [s for s in outlet["signals"] if s["code"] == "event_term_match"]
        self.assertGreaterEqual(len(event_matches), 2)
        self.assertIn("event_terms_missing", codes(generic))
        self.assertGreater(outlet["confidence"], generic["confidence"] + 0.1)

    def test_verified_news_agency_and_official_channels_rewarded(self) -> None:
        intent = verify.parse_intent("Tel Aviv protests December 2026")
        title = "Tel Aviv protests continue for third night"
        reuters = verify.verify_candidate(
            make_candidate(title, id="r", channel="Reuters", verified=True, duration=180), intent
        )
        random_verified = verify.verify_candidate(
            make_candidate(title, id="v", channel="Local Channel", verified=True, duration=180), intent
        )
        random_unverified = verify.verify_candidate(
            make_candidate(title, id="u", channel="Small Channel", verified=False, duration=180), intent
        )
        unverified_outlet = verify.verify_candidate(
            make_candidate(title, id="o", channel="Al Jazeera", verified=False, duration=180), intent
        )
        self.assertIn("news_agency_channel", codes(reuters))
        self.assertIn("verified_channel", codes(reuters))
        self.assertGreater(reuters["confidence"], random_verified["confidence"])
        self.assertGreater(random_verified["confidence"], random_unverified["confidence"])
        self.assertIn("news_agency_channel", codes(unverified_outlet))
        self.assertGreater(unverified_outlet["confidence"], random_unverified["confidence"])

    def test_product_tech_favors_official_brand_channels(self) -> None:
        intent = verify.parse_intent("humanoid robots 2026")
        figure = verify.verify_candidate(
            make_candidate(
                "Figure 03 Humanoid Robot", id="fig", channel="Figure", verified=False, duration=120,
            ),
            intent,
        )
        tesla = verify.verify_candidate(
            make_candidate(
                "Tesla Optimus Humanoid Robot", id="tes", channel="Tesla", verified=True, duration=120,
            ),
            intent,
        )
        ubtech = verify.verify_candidate(
            make_candidate(
                "UBTECH Humanoid Robot Walker", id="ubt", channel="UBTECH Robotics", verified=False, duration=120,
            ),
            intent,
        )
        news = verify.verify_candidate(
            make_candidate(
                "Humanoid Robots in 2026: Figure, Tesla, UBTECH", id="news",
                channel="TechCrunch", verified=True, duration=120,
            ),
            intent,
        )
        blog = verify.verify_candidate(
            make_candidate(
                "Humanoid Robots 2026: The Future Is Here", id="blog",
                channel="Robot Blog", verified=False, duration=120,
            ),
            intent,
        )
        for brand in (figure, tesla, ubtech):
            self.assertIn("official_brand_channel", codes(brand))
            self.assertGreater(brand["confidence"], news["confidence"])
            self.assertGreater(brand["confidence"], blog["confidence"])
        self.assertIn("third_party_news_channel", codes(news))
        self.assertIn("third_party_news_channel", codes(blog))
        # Missing year in title is neutral for product/tech requests.
        year_signal = next(s for s in figure["signals"] if s["code"] == "year_unverified")
        self.assertEqual(year_signal["weight"], 0.0)
        pixel = verify.parse_intent("Google Pixel 10")
        self.assertEqual(pixel.domain, "product_tech")
        official = verify.verify_candidate(
            make_candidate("Pixel 10 Pro official look", id="pix", channel="Google", verified=True, duration=90),
            pixel,
        )
        self.assertIn("official_channel", codes(official))

    def test_quality_flags_resolution_signals_and_misleading_claims(self) -> None:
        flagged_cases = {
            "Max Verstappen Podium Explained | Commentary": {"commentary", "explainer"},
            "Apollo 11 Infographic Breakdown": {"infographic", "explainer"},
            "F1 Race Blurred To Avoid Copyright Issues": {"blurred"},
            "F1 Highlights Reaction": {"reaction"},
            "Rain B-roll Like & Share | Stay Tuned": {"end_card"},
            "Apollo 11 Static Card Slideshow": {"static_card"},
        }
        intent = verify.parse_intent("Lewis Hamilton")
        clean = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="clean", channel="FORMULA 1", verified=True, duration=180),
            intent,
        )
        for title, expected in flagged_cases.items():
            quality = verify.quality_info(make_candidate(title, id="q"))
            self.assertTrue(expected <= set(quality["flags"]), f"{title}: {quality['flags']}")
            result = verify.verify_candidate(
                make_candidate(title, id="q", channel="Some Channel", duration=180), intent
            )
            self.assertIn("low_value_title", codes(result))
            self.assertLess(result["confidence"], clean["confidence"])

        # A flag is skipped when the user explicitly asked for that concept.
        explicit = verify.detect_low_value_flags(
            make_candidate("Explained: the evidence", id="e"), verify.parse_intent("Explained")
        )
        self.assertNotIn("explainer", {flag["code"] for flag in explicit})

        hd_src = {"width": 1920, "height": 1080}
        uhd_src = {"width": 3840, "height": 2160}
        low_src = {"width": 640, "height": 360}
        hd = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="hd", verified=True, duration=180, **hd_src), intent
        )
        uhd = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="uhd", verified=True, duration=180, **uhd_src), intent
        )
        low = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="low", verified=True, duration=180, **low_src), intent
        )
        unknown = verify.verify_candidate(
            make_candidate("Lewis Hamilton Onboard Pole Lap", id="unk", verified=True, duration=180), intent
        )
        self.assertIn("resolution_1080p", codes(hd))
        self.assertIn("resolution_uhd", codes(uhd))
        self.assertIn("low_resolution", codes(low))
        self.assertNotIn("low_resolution", codes(unknown))
        self.assertGreater(uhd["confidence"], hd["confidence"])
        self.assertGreater(hd["confidence"], low["confidence"])
        self.assertGreater(hd["confidence"], unknown["confidence"])
        hd_quality = verify.quality_info(make_candidate("Lewis Hamilton 4K", id="q", **hd_src))
        self.assertEqual(hd_quality["resolution"]["label"], "1920x1080")
        self.assertEqual(hd_quality["resolution"]["source"], "search metadata")
        self.assertEqual(hd_quality["resolution"]["claimed"], "4K")
        self.assertTrue(hd_quality["resolution"]["misleading_claim"])
        self.assertIn("misleading_resolution", hd_quality["flags"])
        res_string = verify.quality_info(make_candidate("Hamilton", id="rs", resolution="1280x720"))
        self.assertEqual(res_string["resolution"]["label"], "1280x720")
        res_nested = verify.quality_info(
            make_candidate("Hamilton", id="rn", resolution={"width": 640, "height": 360, "source": "search metadata"})
        )
        self.assertEqual(res_nested["resolution"]["label"], "640x360")
        self.assertEqual(res_nested["resolution"]["height"], 360)

        misleading = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Onboard Pole Lap 4K", id="claim", verified=True, duration=180,
                width=1280, height=720,
            ),
            intent,
        )
        honest_720 = verify.verify_candidate(
            make_candidate(
                "Lewis Hamilton Onboard Pole Lap", id="honest", verified=True, duration=180,
                width=1280, height=720,
            ),
            intent,
        )
        self.assertIn("misleading_resolution", codes(misleading))
        self.assertIn("resolution_720p", codes(misleading))
        self.assertLess(misleading["confidence"], honest_720["confidence"] - 0.05)

        # Candidates with low-value flags are still ranked/listed, just lower.
        seen: set[str] = set()
        picked = sa.rank_candidates(
            [
                make_candidate("Hamilton Commentary", id="flagged", channel="Random", duration=180),
                make_candidate("Hamilton Highlights", id="cleaner", channel="Random", duration=180),
            ],
            "Hamilton",
            "highlights",
            5,
            seen,
        )
        self.assertEqual({item["id"] for item in picked}, {"flagged", "cleaner"})
        self.assertEqual(picked[0]["id"], "cleaner")
        self.assertIn("quality", picked[0])

        # First-person commentary wording in a news/event description is
        # flagged and skipped by auto-download, while product/tech official
        # descriptions are not.
        event_intent = verify.parse_intent("Kerch Bridge strike December 2026", "bridge damage")
        commentary_desc = make_candidate(
            "Kerch Bridge - December 18, 2026 Attack", id="desc",
            channel="Casey Jones - Professional Engineer", verified=False, duration=386,
            width=1920, height=1080,
            description="In this video, I break down the latest Ukraine attack on the Kerch Bridge.",
        )
        desc_result = verify.verify_candidate(commentary_desc, event_intent)
        desc_quality = verify.quality_info(commentary_desc, event_intent)
        self.assertIn("commentary", desc_quality["flags"])
        self.assertIn("low_value_title", codes(desc_result))
        desc_gate = sa._auto_download_gate(
            {**commentary_desc, "confidence": desc_result["confidence"], "quality": desc_quality},
            min_confidence=0.6, min_height=1080,
        )
        self.assertFalse(desc_gate["allowed"])
        self.assertTrue(any("commentary" in reason for reason in desc_gate["reasons"]))

        verified_desc = make_candidate(
            "Kerch Bridge attack: what we know", id="vdesc", channel="Reuters", verified=True,
            description="In this video, watch the latest on the Kerch Bridge attack.",
        )
        self.assertNotIn("commentary", verify.quality_info(verified_desc, event_intent)["flags"])

        product_intent = verify.parse_intent("humanoid robots 2026")
        brand_desc = make_candidate(
            "Figure 03 Humanoid Robot", id="brand-desc", channel="Figure",
            description="In this video we introduce Figure 03, our humanoid robot.",
            width=1920, height=1080,
        )
        self.assertNotIn("commentary", verify.quality_info(brand_desc, product_intent)["flags"])

    def test_generic_broll_scoring_and_end_card_flags(self) -> None:
        intent = verify.parse_intent("rainy city street at night b-roll")
        self.assertEqual(intent.kind, "generic")
        good = verify.verify_candidate(
            make_candidate(
                "Rainy City Street at Night | Free Stock Footage", id="good",
                channel="Street Stock", verified=True, duration=45,
            ),
            intent,
        )
        end_card = verify.verify_candidate(
            make_candidate(
                "Rain | B-Roll #2 | Like & Share | Stay Tuned", id="end",
                channel="Random Clips", duration=45,
            ),
            intent,
        )
        irrelevant = verify.verify_candidate(
            make_candidate("Sunny beach vacation", id="bad", channel="Travel Vlog", duration=45),
            intent,
        )
        self.assertGreaterEqual(good["confidence"], 0.75)
        self.assertIn("subject_exact", codes(good))
        self.assertIn("end_card", verify.quality_info(make_candidate("Rain | B-Roll #2 | Like & Share | Stay Tuned"))["flags"])
        self.assertIn("low_value_title", codes(end_card))
        self.assertLess(end_card["confidence"], good["confidence"])
        self.assertLess(irrelevant["confidence"], 0.2)

    def test_deep_no_match_no_data_and_unavailable_are_neutral(self) -> None:
        intent = verify.parse_intent("Apollo 11", "moonwalk")
        candidate = make_candidate(
            "Apollo 11 Moonwalk", id="t", channel="NASA", verified=True, duration=180,
        )
        base = verify.verify_candidate(candidate, intent)
        lookups = [
            {"ok": True, "available": True, "status": "ok", "chapters_count": 1, "transcript": None,
             "matches": [], "subject_mentioned": False, "year_confirmed": False},
            {"ok": True, "available": False, "status": "no_data"},
            {"ok": False, "error": "yt-dlp timed out after 5s"},
        ]
        for lookup in lookups:
            updated = verify.apply_lookup(base, intent, lookup)
            self.assertEqual(updated["confidence"], base["confidence"])
            self.assertEqual(updated["score"], base["score"])
            self.assertEqual(updated["deep_delta"], 0.0)
            if lookup.get("status") == "no_data":
                expected = "deep_no_data"
            elif not lookup.get("ok"):
                expected = "deep_unavailable"
            else:
                expected = "deep_no_match"
            self.assertIn(expected, codes(updated))
            signal = next(s for s in updated["signals"] if s["code"] == expected)
            self.assertEqual(signal["weight"], 0.0)


class NewsAuthenticityAndContentTypeTests(unittest.TestCase):
    def test_kerch_commentary_vs_france24_authentic_gate_angle_synonyms_and_override(self) -> None:
        intent = verify.parse_intent("Kerch Bridge strike December 2026", "explosions")
        france_candidate = make_candidate(
            "Ukraine strikes Crimea bridge again", id="france24",
            channel="FRANCE 24 English", verified=True, duration=120, width=1920, height=1080,
            categories=["News & Politics"], tags=["ukraine", "crimea", "kerch bridge"],
            description="Latest news from the ground.", thumbnail="https://img.example/france.jpg",
        )
        kyiv_candidate = make_candidate(
            "Kerch bridge ATTACKED again! What happened?", id="kyiv",
            channel="Kyiv Insights", verified=True, duration=600, width=1920, height=1080,
            description="In this video I break down the latest attack.",
            thumbnail="https://img.example/kyiv.jpg",
        )
        denys_candidate = make_candidate(
            "Update from Ukraine | Kerch Bridge rail halted", id="denys",
            channel="Denys Davydov", verified=True, duration=725, width=1920, height=1080,
        )
        frontline_candidate = make_candidate(
            "Kerch Bridge rail halted after strike", id="frontline",
            channel="Ukraine Frontline", verified=True, duration=1070, width=1920, height=1080,
        )
        random_verified = make_candidate(
            "Kerch Bridge attack raw footage", id="random",
            channel="Random Verified Creator", verified=True, duration=120, width=1920, height=1080,
        )

        france = verify.verify_candidate(france_candidate, intent)
        france_quality = verify.quality_info(france_candidate, intent)
        self.assertIn("angle_synonym", codes(france))
        self.assertNotIn("angle_missing", codes(france))
        self.assertIn("news_agency_channel", codes(france))
        self.assertEqual(france_quality["content_type"], "news_agency")
        self.assertTrue(france_quality["authentic_source"])
        self.assertTrue(france_quality["authentic_required"])
        self.assertEqual(france_quality["flags"], [])
        self.assertTrue(france_quality["needs_visual_review"])
        self.assertEqual(france_quality["thumbnail"], "https://img.example/france.jpg")
        france_gate = sa._auto_download_gate(
            {**france_candidate, "confidence": france["confidence"], "quality": france_quality},
            min_confidence=0.6, min_height=1080,
        )
        self.assertTrue(france_gate["allowed"])
        self.assertTrue(france_gate["authentic_source"])
        self.assertEqual(france_gate["content_type"], "news_agency")

        for candidate, expected_flag in (
            (kyiv_candidate, "channel_commentary"),
            (denys_candidate, "commentary_family"),
            (frontline_candidate, "channel_commentary"),
        ):
            result = verify.verify_candidate(candidate, intent)
            quality = verify.quality_info(candidate, intent)
            self.assertIn(expected_flag, quality["flags"], quality["flags"])
            self.assertEqual(quality["content_type"], "commentary_analysis")
            self.assertFalse(quality["authentic_source"])
            self.assertLess(result["confidence"], france["confidence"])
            gate = sa._auto_download_gate(
                {**candidate, "confidence": result["confidence"], "quality": quality},
                min_confidence=0.6, min_height=1080,
            )
            self.assertFalse(gate["allowed"])
            self.assertTrue(any("--download-commentary" in reason for reason in gate["reasons"]))
            self.assertTrue(any("commentary" in reason for reason in gate["reasons"]))
        self.assertIn("description", {f["where"] for f in verify.detect_low_value_flags(kyiv_candidate, intent)})
        self.assertTrue(any("commentary" in f["label"] for f in verify.detect_low_value_flags(kyiv_candidate, intent)))

        random_result = verify.verify_candidate(random_verified, intent)
        random_quality = verify.quality_info(random_verified, intent)
        self.assertEqual(random_quality["content_type"], "other")
        self.assertFalse(random_quality["authentic_source"])
        random_gate = sa._auto_download_gate(
            {**random_verified, "confidence": random_result["confidence"], "quality": random_quality},
            min_confidence=0.6, min_height=1080,
        )
        self.assertFalse(random_gate["allowed"])
        self.assertTrue(any("--download-commentary" in reason for reason in random_gate["reasons"]))

        # Explicit override permits commentary that the default gate skips.
        kyiv_result = verify.verify_candidate(kyiv_candidate, intent)
        kyiv_quality = verify.quality_info(kyiv_candidate, intent)
        override_gate = sa._auto_download_gate(
            {**kyiv_candidate, "confidence": kyiv_result["confidence"], "quality": kyiv_quality},
            min_confidence=0.6, min_height=1080, download_commentary=True,
        )
        self.assertTrue(override_gate["allowed"], override_gate["reasons"])
        self.assertTrue(override_gate["download_commentary"])

        # Channel-name pattern families are detected as commentary flags.
        for channel in ("Military Update", "Geopolitics Desk", "Ukraine Frontline", "OSINT Analysis"):
            quality = verify.quality_info(make_candidate("Kerch Bridge latest", channel=channel), intent)
            self.assertIn("channel_commentary", quality["flags"], channel)
        # Trusted agencies/archives are never flagged as commentary families.
        for channel in ("FRANCE 24 English", "Reuters", "AP Archive", "BBC News"):
            quality = verify.quality_info(make_candidate("Kerch Bridge latest", channel=channel, verified=True), intent)
            self.assertNotIn("channel_commentary", quality["flags"], channel)

    def test_expanded_news_agency_and_archive_matching(self) -> None:
        for name in (
            "AP", "Associated Press", "AP News", "Reuters", "AFP", "Agence France-Presse",
            "Getty", "PA", "PA Media", "BBC", "BBC News", "DW", "DW News",
            "France 24", "France 24 English", "Guardian", "The Guardian", "Sky News",
            "Al Jazeera", "Al Jazeera English", "WION",
        ):
            self.assertIsNotNone(verify._match_news_agency(name), name)
        for name in (
            "AP Archive", "Library of Congress", "LOC", "NASA", "NASA Johnson", "NARA",
            "National Archives", "British Pathé", "Getty Images", "BBC Archive",
            "Internet Archive", "Prelinger Archives",
        ):
            self.assertIsNotNone(verify._match_archive_institution(name), name)

    def test_apollo_archive_prior_kids_classification_and_gate(self) -> None:
        intent = verify.parse_intent("Apollo 11", "moon landing")
        ap_candidate = make_candidate(
            "WATCH: Footage from the 1969 Apollo 11 moon landing", id="ap",
            channel="Associated Press", verified=True, duration=180, width=1920, height=1080,
            categories=["News & Politics"], tags=["apollo 11", "nasa"],
            description="Raw footage from Apollo 11.", thumbnail="https://img.example/ap.jpg",
        )
        ap_archive_candidate = make_candidate(
            "Apollo 11 Moonwalk Montage", id="aparchive",
            channel="AP Archive", verified=True, duration=120, width=1280, height=720,
            categories=["News & Politics"], tags=["apollo 11"],
        )
        nasa_candidate = make_candidate(
            "Apollo 11 Moonwalk Montage", id="nasa",
            channel="NASA Johnson", verified=True, duration=120, width=1280, height=720,
            categories=["Education"], tags=["nasa", "apollo 11"],
        )
        peekaboo_candidate = make_candidate(
            "Historic Apollo 11 Moon Landing | Space War Between US and Russia | Neil Armstrong | Dr. Binocs Show",
            id="peekaboo", channel="Peekaboo Kidz", verified=True, duration=352,
            width=1920, height=1080, categories=["Education"],
            tags=["kids", "animation", "cartoon", "peekaboo kidz", "dr binocs"],
            description=(
                "Apollo 11 was the American spaceflight that first landed humans on the Moon. "
                "Learn more with Dr. Binocs. SUBSCRIBE to Peekaboo Kidz for fun learning videos!"
            ),
        )

        ap = verify.verify_candidate(ap_candidate, intent)
        ap_quality = verify.quality_info(ap_candidate, intent)
        self.assertIn("news_agency_channel", codes(ap))
        self.assertEqual(ap_quality["content_type"], "news_agency")
        self.assertTrue(ap_quality["authentic_source"])
        self.assertGreater(ap["confidence"], 0.9)

        ap_archive = verify.verify_candidate(ap_archive_candidate, intent)
        ap_archive_quality = verify.quality_info(ap_archive_candidate, intent)
        self.assertIn("archive_institution_channel", codes(ap_archive))
        self.assertEqual(ap_archive_quality["content_type"], "archive_institution")
        self.assertTrue(ap_archive_quality["authentic_source"])

        nasa = verify.verify_candidate(nasa_candidate, intent)
        nasa_quality = verify.quality_info(nasa_candidate, intent)
        self.assertIn("archive_institution_channel", codes(nasa))
        self.assertEqual(nasa_quality["content_type"], "archive_institution")
        self.assertTrue(nasa_quality["authentic_source"])
        nasa_gate = sa._auto_download_gate(
            {**nasa_candidate, "confidence": nasa["confidence"], "quality": nasa_quality},
            min_confidence=0.6, min_height=720,
        )
        self.assertTrue(nasa_gate["allowed"], nasa_gate["reasons"])

        peekaboo = verify.verify_candidate(peekaboo_candidate, intent)
        peekaboo_quality = verify.quality_info(peekaboo_candidate, intent)
        self.assertIn("kids_edutainment", peekaboo_quality["flags"])
        self.assertEqual(peekaboo_quality["content_type"], "kids_edutainment")
        self.assertFalse(peekaboo_quality["authentic_source"])
        self.assertIn("kids_edutainment_source", codes(peekaboo))
        self.assertIn("low_value_title", codes(peekaboo))
        self.assertGreater(ap["confidence"], peekaboo["confidence"])
        self.assertGreater(nasa["confidence"], peekaboo["confidence"])
        peekaboo_gate = sa._auto_download_gate(
            {**peekaboo_candidate, "confidence": peekaboo["confidence"], "quality": peekaboo_quality},
            min_confidence=0.6, min_height=1080,
        )
        self.assertFalse(peekaboo_gate["allowed"])
        self.assertTrue(any("kids_edutainment" in reason for reason in peekaboo_gate["reasons"]))

        # Archive/institution prior also applies to historical/entity queries.
        loc_intent = verify.parse_intent("San Francisco 1906 earthquake archive film")
        loc_candidate = make_candidate(
            "San Francisco earthquake and fire, April 18, 1906", id="loc",
            channel="Library of Congress", verified=True, duration=60, width=640, height=480,
        )
        random_candidate = make_candidate(
            "San Francisco earthquake and fire, April 18, 1906", id="rand",
            channel="Random Uploads", verified=False, duration=60, width=640, height=480,
        )
        loc = verify.verify_candidate(loc_candidate, loc_intent)
        random = verify.verify_candidate(random_candidate, loc_intent)
        self.assertIn("archive_institution_channel", codes(loc))
        self.assertGreater(loc["confidence"], random["confidence"] + 0.2)
        self.assertEqual(verify.quality_info(loc_candidate, loc_intent)["content_type"], "archive_institution")

        # Explicitly asking for kids content does not flag it.
        kids_intent = verify.parse_intent("Apollo 11 for kids cartoon")
        kids_quality = verify.quality_info(peekaboo_candidate, kids_intent)
        self.assertNotIn("kids_edutainment", kids_quality["flags"])

    def test_generic_chapters_ignored_filler_terms_and_deep_commentary_bounded(self) -> None:
        for title in (
            "Introduction", "Intro", "Welcome", "Welcome back", "Conclusion", "Outro", "Recap",
            "Introduction to moon landing", "Conclusion: Apollo 11", "Recap of the mission",
        ):
            self.assertTrue(verify.is_generic_chapter_title(title), title)
        self.assertFalse(verify.is_generic_chapter_title("Apollo 11 moon landing"))
        self.assertFalse(verify.is_generic_chapter_title("Moonwalk descent"))

        evidence = {
            "chapters": [
                {"title": "Introduction", "start": 0, "end": 10},
                {"title": "Introduction to moon landing", "start": 10, "end": 20},
                {"title": "Welcome", "start": 20, "end": 30},
                {"title": "Recap", "start": 30, "end": 40},
                {"title": "Apollo 11 moon landing", "start": 40, "end": 50},
            ],
            "transcript": {"language": "en", "kind": "manual", "cues": []},
        }
        matched = verify.match_evidence(evidence, ["moon landing"], subject_terms=["Apollo 11"])
        chapter_texts = [m["text"] for m in matched["matches"] if m["source"] == "chapter"]
        self.assertEqual(chapter_texts, ["Apollo 11 moon landing"])
        self.assertEqual(matched["chapter_hits"], 1)
        filler = verify.match_evidence(
            {"chapters": [{"title": "Archive footage", "start": 0}], "transcript": None},
            ["archive footage"],
        )
        self.assertEqual(filler["chapter_hits"], 0)

        cues = [{"start": i, "end": i + 1, "text": "neutral narration"} for i in range(230)]
        cues[0]["text"] = "Welcome back, in this video I break down the strike"
        flags = verify._scan_deep_commentary({"chapters": [], "transcript": {"cues": cues}})
        self.assertIn("deep_commentary", [flag["code"] for flag in flags])
        late = [{"start": i, "end": i + 1, "text": "neutral narration"} for i in range(230)]
        late[-1]["text"] = "In this video I break down the strike"
        self.assertEqual(verify._scan_deep_commentary({"chapters": [], "transcript": {"cues": late}}), [])
        self.assertEqual(
            verify._scan_deep_commentary({"chapters": [{"title": "Welcome back"}], "transcript": None}),
            [],
        )
        opinion_cues = [
            {"start": 0, "end": 1, "text": "I think this matters."},
            {"start": 1, "end": 2, "text": "In my opinion this is the key point."},
        ]
        self.assertIn(
            "deep_commentary",
            [flag["code"] for flag in verify._scan_deep_commentary({"chapters": [], "transcript": {"cues": opinion_cues}})],
        )

    def test_deep_commentary_signal_quality_and_agency_exemption(self) -> None:
        intent = verify.parse_intent("Kerch Bridge strike December 2026")
        lookup = {
            "ok": True, "status": "ok", "available": True, "chapters_count": 1,
            "transcript": {"language": "en", "kind": "manual", "cues": 10},
            "matches": [], "matched_terms": [], "subject_mentioned": False,
            "subject_matches": [], "year_confirmed": False,
            "low_value_flags": [{
                "code": "deep_commentary",
                "label": "first-person commentary wording in chapters/subtitles, not raw footage",
                "matched": "in this video",
                "where": "transcript",
            }],
        }
        commentary = make_candidate(
            "Kerch Bridge attack", id="comm", channel="Some Analyst", verified=False,
            duration=300, width=1920, height=1080,
        )
        base = verify.verify_candidate(commentary, intent)
        updated = verify.apply_lookup(base, intent, lookup)
        self.assertIn("deep_commentary", codes(updated))
        self.assertLess(updated["score"], base["score"])
        with_deep = {**commentary, "confidence": updated["confidence"], "signals": updated["signals"],
                     "deep": verify.summarize_lookup(lookup)}
        quality = verify.quality_info(with_deep, intent)
        self.assertIn("deep_commentary", quality["flags"])
        gate = sa._auto_download_gate({**with_deep, "quality": quality}, min_confidence=0.0, min_height=0)
        self.assertFalse(gate["allowed"])
        self.assertTrue(any("deep_commentary" in reason for reason in gate["reasons"]))

        reuters = make_candidate(
            "Kerch Bridge attack", id="reuters", channel="Reuters", verified=True,
            duration=120, width=1920, height=1080,
        )
        trusted_base = verify.verify_candidate(reuters, intent)
        trusted_updated = verify.apply_lookup(trusted_base, intent, lookup)
        self.assertNotIn("deep_commentary", codes(trusted_updated))


FAKE_PROBE_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
mode = os.environ.get("FAKE_PROBE_MODE", "full")
if mode == "fail":
    print("ERROR: Video unavailable", file=sys.stderr); sys.exit(1)
if mode == "formats":
    info = {
        "id": "abc123def45", "title": "Fake",
        "formats": [
            {"vcodec": "vp9", "width": 3840, "height": 2160},
            {"vcodec": "avc1", "width": 1280, "height": 720},
            {"vcodec": "none", "width": 0, "height": 0},
        ],
        "thumbnails": [{"url": "https://img.example/low.jpg"}, {"url": "https://img.example/high.jpg"}],
    }
elif mode == "noheight":
    info = {"id": "abc123def45", "title": "Fake", "formats": [{"vcodec": "none"}]}
else:
    info = {
        "id": "abc123def45", "title": "Fake",
        "tbr": 4500, "description": "Big Buck Bunny humanoid robot demo.",
        "width": 1920, "height": 1080, "thumbnail": "https://img.example/thumb.jpg",
        "channel": "FRANCE 24 English", "uploader_id": "UCfrance24",
        "categories": ["News & Politics"], "tags": ["ukraine", "kerch bridge"],
        "channel_is_verified": True,
    }
print(json.dumps(info))
'''


@unittest.skipIf(os.name == "nt", "fake yt-dlp script uses a POSIX shebang")
class ResolutionProbeTests(unittest.TestCase):
    def _write_fake(self, root: Path) -> Path:
        fake = root / "fake-yt-dlp-probe"
        fake.write_text(FAKE_PROBE_YTDLP, encoding="utf-8")
        fake.chmod(0o755)
        return fake

    def test_probe_reports_resolution_thumbnail_uses_skip_download_and_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = self._write_fake(root)
            cache = root / "cache"
            calls: list[list[str]] = []
            real_run = verify.subprocess.run

            def spy(command, *args, **kwargs):
                calls.append(list(command))
                return real_run(command, *args, **kwargs)

            with mock.patch.object(verify.subprocess, "run", side_effect=spy):
                result = verify.probe_video_resolution(
                    "https://www.youtube.com/watch?v=abc123def45", str(fake), cache_dir=cache, timeout=10
                )
            self.assertTrue(result["ok"])
            self.assertEqual(result["width"], 1920)
            self.assertEqual(result["height"], 1080)
            self.assertEqual(result["bitrate_kbps"], 4500.0)
            self.assertEqual(result["thumbnail"], "https://img.example/thumb.jpg")
            self.assertEqual(result["description"], "Big Buck Bunny humanoid robot demo.")
            self.assertEqual(result["channel"], "FRANCE 24 English")
            self.assertEqual(result["uploader_id"], "UCfrance24")
            self.assertEqual(result["categories"], ["News & Politics"])
            self.assertEqual(result["tags"], ["ukraine", "kerch bridge"])
            self.assertTrue(result["channel_is_verified"])
            self.assertFalse(result["cached"])
            self.assertEqual(len(calls), 1)
            command = calls[0]
            self.assertIn("--skip-download", command)
            self.assertIn("--dump-json", command)
            self.assertIn("--no-playlist", command)
            self.assertEqual(command[-2:], ["--", "https://www.youtube.com/watch?v=abc123def45"])
            self.assertNotIn("--write-info-json", command)
            self.assertTrue((cache / "probe-abc123def45.json").exists())

            with mock.patch.object(verify.subprocess, "run", side_effect=AssertionError("cache should be used")):
                again = verify.probe_video_resolution("abc123def45", str(fake), cache_dir=cache)
            self.assertTrue(again["ok"])
            self.assertTrue(again["cached"])
            self.assertEqual(again["height"], 1080)
            self.assertEqual(again["channel"], "FRANCE 24 English")
            self.assertEqual(again["uploader_id"], "UCfrance24")
            self.assertEqual(again["categories"], ["News & Politics"])
            self.assertEqual(again["tags"], ["ukraine", "kerch bridge"])
            self.assertTrue(again["channel_is_verified"])

    def test_probe_formats_fallback_and_failures_are_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = self._write_fake(root)
            with mock.patch.dict(os.environ, {"FAKE_PROBE_MODE": "formats"}):
                result = verify.probe_video_resolution("abc123def45", str(fake), cache_dir=root / "c1")
            self.assertTrue(result["ok"])
            self.assertEqual((result["width"], result["height"]), (3840, 2160))
            self.assertEqual(result["thumbnail"], "https://img.example/high.jpg")

            with mock.patch.dict(os.environ, {"FAKE_PROBE_MODE": "fail"}):
                failed = verify.probe_video_resolution("abc123def45", str(fake), cache_dir=root / "c2")
            self.assertFalse(failed["ok"])
            self.assertIn("Video unavailable", failed["error"] or "")
            self.assertFalse((root / "c2" / "probe-abc123def45.json").exists())

            with mock.patch.dict(os.environ, {"FAKE_PROBE_MODE": "noheight"}):
                noheight = verify.probe_video_resolution("abc123def45", str(fake), cache_dir=root / "c3")
            self.assertTrue(noheight["ok"])
            self.assertIsNone(noheight["height"])

            with mock.patch.object(verify.subprocess, "run", side_effect=verify.subprocess.TimeoutExpired(["yt-dlp"], 5)):
                timed = verify.probe_video_resolution("abc123def45", str(fake), cache_dir=root / "c4", timeout=5)
            self.assertFalse(timed["ok"])
            self.assertIn("timed out", timed["error"] or "")

            missing = verify.probe_video_resolution("abc123def45", None, cache_dir=root / "c5")
            self.assertFalse(missing["ok"])
            self.assertIn("yt-dlp", missing["error"] or "")
            empty = verify.probe_video_resolution("", str(fake))
            self.assertFalse(empty["ok"])


class FindQualityGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"SOURCE_ANYTHING_CACHE": str(self.root / "cache")})
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    @staticmethod
    def _fake_record(out_dir: Path, candidate: dict) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        name = f"{candidate['id']}.mp4"
        path = out_dir / name
        path.write_bytes(b"\x00" * 16)
        return {
            "entry": {
                "file": name,
                "title": candidate["title"],
                "publisher": candidate.get("channel") or "Some Channel",
                "creator": candidate.get("channel") or "Some Channel",
                "license": sa.NO_LICENSE,
                "license_url": None,
                "rights_note": sa.RIGHTS_NOTE,
                "section": None,
                "method": "yt-dlp",
                "source_url": candidate["url"],
                "downloaded_at": "2026-12-21T00:00:00Z",
                "bytes": 16,
                "duration": candidate.get("duration"),
            },
            "path": str(path),
        }

    def test_resolution_probe_enriches_finalists_and_reranks_by_quality(self) -> None:
        raw = [
            {
                "id": "good0000001", "title": "Lewis Hamilton Onboard Pole Lap",
                "channel": "FORMULA 1", "verified": True, "duration": 180, "views": 100,
                "url": "https://www.youtube.com/watch?v=good0000001",
            },
            {
                "id": "good0000002", "title": "Lewis Hamilton Onboard Pole Lap Monaco",
                "channel": "FORMULA 1", "verified": False, "duration": 180, "views": 500,
                "url": "https://www.youtube.com/watch?v=good0000002",
            },
        ]
        probes: list[str] = []

        def fake_probe(target, ytdlp=None, **kwargs):
            probes.append(str(target))
            if "good0000001" in str(target):
                return {
                    "ok": True, "width": 640, "height": 360, "thumbnail": None,
                    "resolution_source": "yt-dlp metadata probe", "cached": False, "error": None,
                }
            return {
                "ok": True, "width": 1920, "height": 1080,
                "thumbnail": "https://i.ytimg.com/vi/good0000002/hqdefault.jpg",
                "resolution_source": "yt-dlp metadata probe", "cached": False, "error": None,
            }

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(item) for item in raw]
        ), mock.patch.object(
            verify, "probe_video_resolution", side_effect=fake_probe
        ):
            payload = sa.run_find(
                "Lewis Hamilton", angles_arg="onboard", per_angle=2, sources=["youtube"], allow_install=False
            )
        self.assertEqual(len(probes), 2)
        verification = payload["verification"]
        self.assertEqual(verification["resolution_probes"], 2)
        self.assertEqual(verification["resolution_resolved"], 2)
        self.assertEqual(verification["resolution_probe_failures"], 0)
        onboard = payload["angles"][0]["candidates"]
        self.assertEqual([item["id"] for item in onboard], ["good0000002", "good0000001"])
        high, low = onboard
        self.assertEqual(high["width"], 1920)
        self.assertEqual(high["height"], 1080)
        self.assertEqual(high["resolution"], "1920x1080")
        self.assertEqual(high["quality"]["resolution"]["label"], "1920x1080")
        self.assertEqual(high["quality"]["resolution"]["source"], "yt-dlp metadata probe")
        self.assertIn("reported 1920x1080", high["quality"]["resolution"]["reason"])
        self.assertEqual(high["thumbnail"], "https://i.ytimg.com/vi/good0000002/hqdefault.jpg")
        self.assertIn("resolution_1080p", codes(high))
        self.assertIn("low_resolution", codes(low))
        self.assertGreater(high["confidence"], low["confidence"])
        self.assertTrue(high["auto_download"]["eligible"])
        self.assertFalse(low["auto_download"]["eligible"])
        self.assertTrue(any("below --min-height 1080px" in reason for reason in low["auto_download"]["reasons"]))
        self.assertTrue(
            any("use --min-height 480 (or 720) for archive footage" in reason for reason in low["auto_download"]["reasons"])
        )
        json.dumps(payload)
        text = sa.render_find_markdown(payload)
        self.assertIn("resolution 1920x1080 (yt-dlp metadata probe)", text)
        self.assertIn("resolution 640x360 (yt-dlp metadata probe)", text)
        self.assertIn("auto-download: skipped (resolution 640x360 below --min-height 1080px", text)
        self.assertIn("use --min-height 480 (or 720) for archive footage", text)

    def test_auto_download_gates_skip_flagged_lowres_lowconf_and_record_reasons(self) -> None:
        raw = [
            {
                "id": "flag0000001", "title": "F1 Onboard Pole Lap Explained",
                "channel": "FORMULA 1", "verified": True, "duration": 180, "views": 100,
                "width": 1920, "height": 1080,
                "url": "https://www.youtube.com/watch?v=flag0000001",
            },
            {
                "id": "good0000001", "title": "F1 Onboard Pole Lap | Monaco",
                "channel": "Some Channel", "verified": False, "duration": 180, "views": 100,
                "width": 1920, "height": 1080,
                "url": "https://www.youtube.com/watch?v=good0000001",
            },
            {
                "id": "lowr0000001", "title": "F1 Onboard Pole Lap Classic",
                "channel": "Some Channel", "verified": True, "duration": 180, "views": 100,
                "width": 640, "height": 360,
                "url": "https://www.youtube.com/watch?v=lowr0000001",
            },
            {
                "id": "bad00000001", "title": "Cooking pasta recipe",
                "channel": "Chef", "verified": False, "duration": 300, "views": 100,
                "url": "https://www.youtube.com/watch?v=bad00000001",
            },
        ]
        out_dir = self.root / "out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            candidate = next(item for item in raw if item["url"] == url)
            downloaded.append(url)
            return self._fake_record(Path(target_dir), candidate)

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(item) for item in raw]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            payload = sa.run_find(
                "F1", angles_arg="onboard", per_angle=5, sources=["youtube"],
                allow_install=False, download_n=5, out_dir=str(out_dir),
            )
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=good0000001"])
        self.assertEqual(len(payload["downloads"]), 1)
        self.assertTrue(Path(payload["manifest"]).exists())
        candidates = payload["angles"][0]["candidates"]
        self.assertEqual(len(candidates), 4, "gated candidates must stay listed")
        by_id = {item["id"]: item for item in candidates}
        self.assertEqual(by_id["flag0000001"]["quality"]["flags"], ["explainer"])
        self.assertFalse(by_id["flag0000001"]["auto_download"]["eligible"])
        self.assertFalse(by_id["lowr0000001"]["auto_download"]["eligible"])
        self.assertTrue(by_id["good0000001"]["auto_download"]["eligible"])
        self.assertFalse(by_id["bad00000001"]["auto_download"]["eligible"])
        skips = payload["download_skips"]
        self.assertEqual(len(skips), 3)
        by_skip_id = {str(skip["url"]).rsplit("=", 1)[-1]: skip for skip in skips}
        self.assertTrue(any("low-value title/channel flag" in reason for reason in by_skip_id["flag0000001"]["reasons"]))
        self.assertTrue(any("below --min-height 1080px" in reason for reason in by_skip_id["lowr0000001"]["reasons"]))
        self.assertTrue(any("below --min-confidence 0.60" in reason for reason in by_skip_id["bad00000001"]["reasons"]))
        self.assertEqual(by_skip_id["lowr0000001"]["height"], 360)
        self.assertIn("explainer", by_skip_id["flag0000001"]["flags"])
        json.dumps(payload)
        text = sa.render_find_markdown(payload)
        self.assertIn("### Auto-download skips (3)", text)
        self.assertIn("low-value title/channel flag", text)
        self.assertIn("below --min-height 1080px", text)
        self.assertIn("use --min-height 480 (or 720) for archive footage", text)
        self.assertIn("below --min-confidence 0.60", text)
        self.assertIn("quality flags: explainer", text)

    def test_custom_min_gates_disable_or_relax_but_flags_still_skip(self) -> None:
        lowres = make_candidate(
            "F1 Onboard Pole Lap Classic", id="low", channel="Some Channel", verified=True,
            duration=180, views=10, width=1280, height=720,
        )
        lowres["confidence"] = 0.9
        lowres["quality"] = verify.quality_info(lowres)
        blocked = sa._auto_download_gate(lowres, min_confidence=0.6, min_height=1080)
        self.assertFalse(blocked["allowed"])
        self.assertTrue(any("below --min-height 1080px" in reason for reason in blocked["reasons"]))
        self.assertTrue(
            any("use --min-height 480 (or 720) for archive footage" in reason for reason in blocked["reasons"])
        )
        relaxed = sa._auto_download_gate(lowres, min_confidence=0.6, min_height=720)
        self.assertTrue(relaxed["allowed"])
        disabled = sa._auto_download_gate(lowres, min_confidence=0.0, min_height=0)
        self.assertTrue(disabled["allowed"])

        unknown = make_candidate(
            "F1 Onboard Pole Lap Unknown Res", id="unk", channel="Some Channel", duration=180,
        )
        unknown["confidence"] = 0.9
        unknown["quality"] = verify.quality_info(unknown)
        unknown_gate = sa._auto_download_gate(unknown, min_confidence=0.6, min_height=1080)
        self.assertTrue(unknown_gate["allowed"])
        self.assertTrue(any("resolution unknown" in note for note in unknown_gate["notes"]))

        flagged = make_candidate(
            "F1 Onboard Pole Lap Explained", id="flag", channel="Some Channel", verified=True,
            duration=180, width=1920, height=1080,
        )
        flagged["confidence"] = 0.99
        flagged["quality"] = verify.quality_info(flagged)
        flag_gate = sa._auto_download_gate(flagged, min_confidence=0.0, min_height=0)
        self.assertFalse(flag_gate["allowed"])
        self.assertTrue(any("low-value title/channel flag" in reason for reason in flag_gate["reasons"]))

        lowconf = make_candidate(
            "F1 Onboard Pole Lap", id="lc", channel="Some Channel", duration=180,
            width=1920, height=1080,
        )
        lowconf["confidence"] = 0.3
        lowconf["quality"] = verify.quality_info(lowconf)
        lowconf_gate = sa._auto_download_gate(lowconf, min_confidence=0.6, min_height=1080)
        self.assertFalse(lowconf_gate["allowed"])
        self.assertTrue(any("confidence 0.30 below --min-confidence 0.60" in reason for reason in lowconf_gate["reasons"]))

    def test_generic_broll_floor_selects_clean_4k_and_blocks_low_value(self) -> None:
        # Intent-specific floor: generic/b-roll defaults to 0.42, entity/news keeps 0.60.
        generic = verify.parse_intent("rainy city street at night b-roll", "rain")
        entity = verify.parse_intent("Lewis Hamilton", "onboard")
        self.assertAlmostEqual(verify.min_confidence_for_intent(generic), 0.42)
        self.assertAlmostEqual(verify.min_confidence_for_intent(entity), 0.6)
        self.assertAlmostEqual(verify.min_confidence_for_intent(generic, 0.6), 0.6)
        self.assertAlmostEqual(verify.min_confidence_for_intent(entity, 0.3), 0.3)

        # The 4K "Rainy" loop qualifies for the "rain" angle and is download-eligible.
        loop = make_candidate(
            "Rainy Night City Street | 4K Relaxing Loop", id="clean4k0001",
            channel="Stock Loops", verified=True, duration=45, width=3840, height=2160,
        )
        loop_result = verify.verify_candidate(loop, generic)
        self.assertIn("angle_match", codes(loop_result))
        self.assertGreaterEqual(loop_result["confidence"], 0.85)
        loop_item = {**loop, "confidence": loop_result["confidence"],
                     "quality": verify.quality_info(loop, generic)}
        gate = sa._auto_download_gate(loop_item, intent=generic)
        self.assertTrue(gate["allowed"])
        self.assertAlmostEqual(gate["min_confidence"], 0.42)

        # Misleading 4K (really 720p) is blocked even with a relaxed height gate.
        fake_4k = make_candidate(
            "4K Free Stock Footage Rainy City Street", id="fake4k00001",
            channel="Stock", duration=45, width=1280, height=720,
        )
        fake_result = verify.verify_candidate(fake_4k, generic)
        fake_quality = verify.quality_info(fake_4k, generic)
        self.assertIn("misleading_resolution", fake_quality["flags"])
        fake_gate = sa._auto_download_gate(
            {**fake_4k, "confidence": fake_result["confidence"], "quality": fake_quality},
            intent=generic, min_height=720,
        )
        self.assertFalse(fake_gate["allowed"])
        self.assertTrue(any("misleading resolution claim" in r for r in fake_gate["reasons"]))

        # DPH-style 0.589 candidate clears the generic floor but not explicit 0.60/entity.
        dph = make_candidate(
            "Neon Rain Walk in the City at Night", id="dphwalk0001", channel="DPH",
            duration=45, width=1920, height=1080,
        )
        dph_item = {**dph, "confidence": 0.589, "quality": verify.quality_info(dph, generic)}
        self.assertTrue(sa._auto_download_gate(dph_item, intent=generic, min_height=1080)["allowed"])
        explicit = sa._auto_download_gate(dph_item, intent=generic, min_confidence=0.6, min_height=1080)
        self.assertFalse(explicit["allowed"])
        self.assertTrue(any("below --min-confidence 0.60" in r for r in explicit["reasons"]))
        entity_gate = sa._auto_download_gate(dph_item, intent=entity, min_height=1080)
        self.assertFalse(entity_gate["allowed"])
        self.assertTrue(any("below --min-confidence 0.60" in r for r in entity_gate["reasons"]))

    def test_1080p_clip_with_4k_title_claim_is_penalised_not_blocked(self) -> None:
        # A 4K title on a real 1080p clip is an overclaim to penalise, not an egregious fake.
        self.assertFalse(verify.misleading_resolution_is_egregious({"height": 2160, "label": "4K"}, 1080))
        self.assertFalse(verify.misleading_resolution_is_egregious({"height": 1440, "label": "1440p"}, 1080))
        self.assertTrue(verify.misleading_resolution_is_egregious({"height": 2160, "label": "4K"}, 720))
        self.assertTrue(verify.misleading_resolution_is_egregious({"height": 4320, "label": "8K"}, 1440))
        self.assertFalse(verify.misleading_resolution_is_egregious({"height": 1080, "label": "1080p"}, 1080))

        generic = verify.parse_intent("rainy city street at night b-roll", "neon")
        claimed = make_candidate(
            "Neon Rain Walk in the City at Night 4K", id="dph4k000001", channel="DPH",
            duration=45, width=1920, height=1080,
        )
        honest = make_candidate(
            "Neon Rain Walk in the City at Night", id="dphhd000001", channel="DPH",
            duration=45, width=1920, height=1080,
        )
        claimed_result = verify.verify_candidate(claimed, generic)
        honest_result = verify.verify_candidate(honest, generic)
        quality = verify.quality_info(claimed, generic)
        self.assertIn("misleading_resolution", quality["flags"])
        self.assertTrue(quality["resolution"]["misleading_claim"])
        self.assertFalse(quality["resolution"]["misleading_egregious"])
        self.assertLess(claimed_result["confidence"], honest_result["confidence"])
        item = {**claimed, "confidence": 0.574, "quality": quality}
        gate = sa._auto_download_gate(item, intent=generic, min_height=1080)
        self.assertTrue(gate["allowed"])
        self.assertTrue(any("penalised in ranking but not blocked" in note for note in gate["notes"]))
        self.assertFalse(any("misleading resolution claim:" in reason for reason in gate["reasons"]))

        # Even with a relaxed height gate, an egregious 4K-at-720p claim stays blocked.
        egregious = make_candidate(
            "4K Free Stock Footage Rainy City Street", id="fake7200001", channel="Stock",
            duration=45, width=1280, height=720,
        )
        egregious_quality = verify.quality_info(egregious, generic)
        self.assertTrue(egregious_quality["resolution"]["misleading_egregious"])
        egregious_gate = sa._auto_download_gate(
            {**egregious, "confidence": 0.9, "quality": egregious_quality}, intent=generic, min_height=720,
        )
        self.assertFalse(egregious_gate["allowed"])
        self.assertTrue(any("misleading resolution claim:" in reason for reason in egregious_gate["reasons"]))

        # Generic/b-roll resolution skips do not suggest lowering a gate for "archive footage".
        sd = make_candidate(
            "Rainy city street b-roll", id="rainsky00001", channel="Stock", duration=20,
            width=640, height=360,
        )
        sd_item = {**sd, "confidence": 0.9, "quality": verify.quality_info(sd, generic)}
        sd_gate = sa._auto_download_gate(sd_item, intent=generic, min_height=1080)
        self.assertFalse(sd_gate["allowed"])
        joined = " ".join(sd_gate["reasons"])
        self.assertIn("below --min-height 1080px", joined)
        self.assertNotIn("archive footage", joined)

    def test_run_find_generic_broll_downloads_loop_and_skips_blocked_candidates(self) -> None:
        raw = [
            {
                "id": "clean4k0001", "title": "Rainy Night City Street | 4K Relaxing Loop",
                "channel": "Stock Loops", "verified": True, "duration": 45, "views": 100,
                "width": 3840, "height": 2160,
                "url": "https://www.youtube.com/watch?v=clean4k0001",
            },
            {
                "id": "fake4k00001", "title": "4K Free Stock Footage Rainy City Street",
                "channel": "Stock", "verified": False, "duration": 45, "views": 50,
                "width": 1280, "height": 720,
                "url": "https://www.youtube.com/watch?v=fake4k00001",
            },
            {
                "id": "endcard0001", "title": "Rain | B-Roll #2 | Like & Share | Stay Tuned",
                "channel": "Clips", "verified": False, "duration": 45, "views": 50,
                "width": 3840, "height": 2160,
                "url": "https://www.youtube.com/watch?v=endcard0001",
            },
            {
                "id": "dphwalk0001", "title": "Neon Rain Walk in the City at Night",
                "channel": "DPH", "verified": False, "duration": 45, "views": 50,
                "width": 1920, "height": 1080,
                "url": "https://www.youtube.com/watch?v=dphwalk0001",
            },
        ]
        out_dir = self.root / "broll-out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            candidate = next(item for item in raw if item["url"] == url)
            downloaded.append(url)
            return self._fake_record(Path(target_dir), candidate)

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(item) for item in raw]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            payload = sa.run_find(
                "rainy city street at night b-roll", angles_arg="rain,neon", per_angle=5,
                sources=["youtube"], allow_install=False, download_n=1, out_dir=str(out_dir),
            )
        self.assertEqual(payload["angles"][0]["name"], "rain")
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=clean4k0001"])
        rain_candidates = payload["angles"][0]["candidates"]
        by_id = {item["id"]: item for item in rain_candidates}
        self.assertTrue(by_id["clean4k0001"]["auto_download"]["eligible"])
        self.assertAlmostEqual(by_id["clean4k0001"]["auto_download"]["min_confidence"], 0.42)
        self.assertFalse(by_id["fake4k00001"]["auto_download"]["eligible"])
        self.assertFalse(by_id["endcard0001"]["auto_download"]["eligible"])
        self.assertIn("misleading_resolution", by_id["fake4k00001"]["quality"]["flags"])
        self.assertIn("end_card", by_id["endcard0001"]["quality"]["flags"])
        self.assertTrue(any(
            "low-value title/channel flag" in reason
            for reason in by_id["endcard0001"]["auto_download"]["reasons"]
        ))
        self.assertTrue(any(
            "misleading resolution claim" in reason
            for reason in by_id["fake4k00001"]["auto_download"]["reasons"]
        ))
    def test_probe_failure_leaves_resolution_unknown_and_still_downloads(self) -> None:
        raw = [{
            "id": "good0000001", "title": "Lewis Hamilton Onboard Pole Lap",
            "channel": "FORMULA 1", "verified": True, "duration": 180, "views": 100,
            "url": "https://www.youtube.com/watch?v=good0000001",
        }]
        out_dir = self.root / "out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            downloaded.append(url)
            return self._fake_record(Path(target_dir), raw[0])

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(
            verify, "probe_video_resolution",
            return_value={
                "ok": False, "width": None, "height": None, "thumbnail": None,
                "resolution_source": "yt-dlp metadata probe", "cached": False,
                "error": "yt-dlp metadata probe timed out after 20s",
            },
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            payload = sa.run_find(
                "Lewis Hamilton", angles_arg="onboard", per_angle=1, sources=["youtube"],
                allow_install=False, download_n=1, out_dir=str(out_dir),
            )
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=good0000001"])
        self.assertEqual(payload["verification"]["resolution_probes"], 1)
        self.assertEqual(payload["verification"]["resolution_probe_failures"], 1)
        candidate = payload["angles"][0]["candidates"][0]
        self.assertTrue(candidate["auto_download"]["eligible"])
        self.assertTrue(any("resolution unknown" in note for note in candidate["auto_download"]["notes"]))
        quality = candidate["quality"]
        self.assertIsNone(quality["resolution"]["label"])
        self.assertEqual(quality["resolution"]["source"], "unavailable")
        self.assertIn("metadata probe failed", quality["resolution"]["reason"])

    def test_event_finalist_probe_metadata_drives_content_classification(self) -> None:
        raw = [{
            "id": "franc000001", "title": "Ukraine strikes Crimea bridge again",
            "channel": "Unknown Channel", "verified": False, "duration": 120, "views": 100,
            "url": "https://www.youtube.com/watch?v=franc000001",
        }]

        def fake_probe(target, ytdlp=None, **kwargs):
            return {
                "ok": True, "width": 1920, "height": 1080,
                "thumbnail": "https://img.example/france.jpg", "bitrate_kbps": 2500.0,
                "description": "Latest news on the Kerch Bridge strike.",
                "channel": "FRANCE 24 English", "uploader_id": "UCfrance24",
                "categories": ["News & Politics"], "tags": ["ukraine", "crimea", "kerch bridge"],
                "channel_is_verified": True,
                "resolution_source": "yt-dlp metadata probe", "cached": False, "error": None,
            }

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(verify, "probe_video_resolution", side_effect=fake_probe):
            payload = sa.run_find(
                "Kerch Bridge strike December 2026", angles_arg="explosions", per_angle=1,
                sources=["youtube"], allow_install=False,
            )
        candidate = payload["angles"][0]["candidates"][0]
        self.assertEqual(candidate["channel"], "FRANCE 24 English")
        self.assertTrue(candidate["verified"])
        self.assertTrue(candidate["channel_is_verified"])
        self.assertEqual(candidate["uploader_id"], "UCfrance24")
        self.assertEqual(candidate["categories"], ["News & Politics"])
        self.assertEqual(candidate["tags"], ["ukraine", "crimea", "kerch bridge"])
        self.assertEqual(candidate["quality"]["content_type"], "news_agency")
        self.assertTrue(candidate["quality"]["authentic_source"])
        self.assertTrue(candidate["quality"]["authentic_required"])
        self.assertTrue(candidate["quality"]["needs_visual_review"])
        self.assertEqual(candidate["quality"]["thumbnail"], "https://img.example/france.jpg")
        self.assertTrue(candidate["needs_visual_review"])
        self.assertIn("angle_synonym", codes(candidate))
        self.assertTrue(candidate["auto_download"]["eligible"], candidate["auto_download"]["reasons"])
        self.assertEqual(candidate["auto_download"]["content_type"], "news_agency")
        self.assertEqual(candidate["auto_download"]["thumbnail"], "https://img.example/france.jpg")
        self.assertTrue(candidate["auto_download"]["needs_visual_review"])

    def test_event_auto_download_skips_commentary_falls_through_and_marks_visual_review(self) -> None:
        raw = [
            {
                "id": "kyiv0000001", "title": "Kerch Bridge strike news report",
                "channel": "Kyiv Insights", "verified": True, "duration": 600, "views": 500000,
                "width": 1920, "height": 1080, "thumbnail": "https://img.example/kyiv.jpg",
                "url": "https://www.youtube.com/watch?v=kyiv0000001",
            },
            {
                "id": "franc000001", "title": "Ukraine strikes Crimea bridge again",
                "channel": "FRANCE 24 English", "verified": True, "duration": 1700, "views": 100000,
                "width": 1920, "height": 1080, "thumbnail": "https://img.example/france.jpg",
                "url": "https://www.youtube.com/watch?v=franc000001",
            },
        ]
        out_dir = self.root / "out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            candidate = next(item for item in raw if item["url"] == url)
            downloaded.append(url)
            return self._fake_record(Path(target_dir), candidate)

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(item) for item in raw]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            payload = sa.run_find(
                "Kerch Bridge strike December 2026", angles_arg="news report", per_angle=5,
                sources=["youtube"], allow_install=False, download_n=1, total_mb=0, out_dir=str(out_dir),
            )
        candidates = payload["angles"][0]["candidates"]
        # The blocked commentary candidate ranks first; the loop must skip it and download the agency.
        self.assertEqual(candidates[0]["id"], "kyiv0000001")
        self.assertFalse(candidates[0]["auto_download"]["eligible"])
        self.assertEqual(candidates[0]["quality"]["content_type"], "commentary_analysis")
        self.assertTrue(any(
            "--download-commentary" in reason for reason in candidates[0]["auto_download"]["reasons"]
        ))
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=franc000001"])
        self.assertEqual(len(payload["downloads"]), 1)
        entry = payload["downloads"][0]["entry"]
        self.assertEqual(entry["source_url"], "https://www.youtube.com/watch?v=franc000001")
        self.assertTrue(entry["needs_visual_review"])
        self.assertEqual(entry["thumbnail"], "https://img.example/france.jpg")
        self.assertEqual(entry["content_type"], "news_agency")
        self.assertTrue(entry["authentic_source"])
        record = payload["downloads"][0]
        self.assertTrue(record.get("needs_visual_review"))
        self.assertEqual(record.get("thumbnail"), "https://img.example/france.jpg")
        skips = payload["download_skips"]
        self.assertEqual(len(skips), 1)
        self.assertEqual(skips[0]["url"], "https://www.youtube.com/watch?v=kyiv0000001")
        self.assertTrue(skips[0]["needs_visual_review"])
        self.assertEqual(skips[0]["thumbnail"], "https://img.example/kyiv.jpg")
        self.assertTrue(any("commentary" in reason for reason in skips[0]["reasons"]))
        manifest = json.loads(Path(payload["manifest"]).read_text(encoding="utf-8"))
        asset = manifest["assets"][0]
        self.assertTrue(asset["needs_visual_review"])
        self.assertEqual(asset["thumbnail"], "https://img.example/france.jpg")
        self.assertEqual(asset["content_type"], "news_agency")
        text = sa.render_find_markdown(payload)
        self.assertIn("Ukraine strikes Crimea bridge again", text)
        self.assertIn("Auto-download skips (1)", text)

    def test_download_commentary_override_flag_and_cli_wiring(self) -> None:
        raw = [{
            "id": "kyiv0000001", "title": "Kerch bridge ATTACKED again! What happened?",
            "channel": "Kyiv Insights", "verified": True, "duration": 600, "views": 500000,
            "width": 1920, "height": 1080, "thumbnail": "https://img.example/kyiv.jpg",
            "url": "https://www.youtube.com/watch?v=kyiv0000001",
            "description": "In this video I break down the latest attack.",
        }]
        out_dir = self.root / "override-out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            downloaded.append(url)
            return self._fake_record(Path(target_dir), raw[0])

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            blocked = sa.run_find(
                "Kerch Bridge strike December 2026", angles_arg="explosions", per_angle=1,
                sources=["youtube"], allow_install=False, download_n=1, out_dir=str(out_dir),
            )
        self.assertEqual(blocked["downloads"], [])
        self.assertEqual(len(blocked["download_skips"]), 1)
        self.assertFalse(blocked["verification"]["download_commentary"])
        self.assertFalse(blocked["angles"][0]["candidates"][0]["auto_download"]["eligible"])

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            allowed = sa.run_find(
                "Kerch Bridge strike December 2026", angles_arg="explosions", per_angle=1,
                sources=["youtube"], allow_install=False, download_n=1,
                out_dir=str(self.root / "override-out2"), download_commentary=True,
            )
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=kyiv0000001"])
        self.assertEqual(len(allowed["downloads"]), 1)
        self.assertTrue(allowed["verification"]["download_commentary"])
        candidate = allowed["angles"][0]["candidates"][0]
        self.assertTrue(candidate["auto_download"]["eligible"], candidate["auto_download"]["reasons"])
        self.assertTrue(candidate["auto_download"]["download_commentary"])
        self.assertTrue(allowed["downloads"][0]["entry"]["needs_visual_review"])

        parser = sa.build_parser()
        defaults = parser.parse_args(["find", "Kerch Bridge"])
        self.assertFalse(defaults.download_commentary)
        args = parser.parse_args(["find", "Kerch Bridge", "--download-commentary"])
        self.assertTrue(args.download_commentary)
        stdout = io.StringIO()
        fake_payload = {
            "subject": "Kerch Bridge", "pack": None, "youtube_searched": False,
            "open_searched": False, "angles": [], "open": None, "errors": [],
            "downloads": [], "download_errors": [],
        }
        with mock.patch.object(sa, "run_find", return_value=fake_payload) as runner, contextlib.redirect_stdout(stdout):
            self.assertEqual(sa.cmd_find(args), 0)
        self.assertTrue(runner.call_args.kwargs["download_commentary"])


    def test_auto_min_height_accepts_archive_loc_640x480_and_nasa_720p(self) -> None:
        loc = {
            "id": "loc00000001",
            "title": "San Francisco earthquake and fire, April 18, 1906",
            "channel": "Library of Congress", "verified": False,
            "duration": 600, "views": 1000, "width": 640, "height": 480,
            "url": "https://www.youtube.com/watch?v=loc00000001",
        }
        nasa = {
            "id": "nasa0000001",
            "title": "Apollo 11 Moonwalk Montage",
            "channel": "NASA Johnson", "verified": True,
            "duration": 180, "views": 1000, "width": 1280, "height": 720,
            "url": "https://www.youtube.com/watch?v=nasa0000001",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloaded: list[str] = []

            def fake_download(url, target_dir, **kwargs):
                downloaded.append(url)
                return self._fake_record(Path(target_dir), loc if "loc" in url else nasa)

            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(loc)]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
                loc_payload = sa.run_find(
                    "1906 San Francisco earthquake", sources=["youtube"], allow_install=False,
                    download_n=1, out_dir=str(root / "loc"),
                )
            loc_candidate = loc_payload["angles"][0]["candidates"][0]
            self.assertEqual(loc_payload["verification"]["min_height"], 480)
            self.assertTrue(loc_payload["verification"]["archive_intent"])
            self.assertTrue(loc_candidate["auto_download"]["eligible"])
            self.assertEqual(loc_candidate["auto_download"]["min_height"], 480)
            self.assertIn("https://www.youtube.com/watch?v=loc00000001", downloaded)
            self.assertEqual(loc_payload["downloads"][0]["entry"]["file"], "loc00000001.mp4")

            with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
                sa, "yt_search", return_value=[dict(nasa)]
            ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
                nasa_payload = sa.run_find(
                    "Apollo 11", angles_arg="moonwalk", sources=["youtube"], allow_install=False,
                    download_n=1, out_dir=str(root / "nasa"),
                )
        nasa_candidate = nasa_payload["angles"][0]["candidates"][0]
        self.assertEqual(nasa_payload["verification"]["min_height"], 480)
        self.assertTrue(nasa_payload["verification"]["archive_intent"])
        self.assertTrue(nasa_candidate["auto_download"]["eligible"])
        self.assertEqual(nasa_candidate["auto_download"]["min_height"], 480)
        self.assertIn("https://www.youtube.com/watch?v=nasa0000001", downloaded)

    def test_explicit_min_height_overrides_archive_auto_and_zero_disables(self) -> None:
        loc = {
            "id": "loc00000001",
            "title": "San Francisco earthquake and fire, April 18, 1906",
            "channel": "Library of Congress", "verified": False,
            "duration": 600, "views": 1000, "width": 640, "height": 480,
            "url": "https://www.youtube.com/watch?v=loc00000001",
        }
        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(loc)]
        ):
            blocked = sa.run_find(
                "1906 San Francisco earthquake", sources=["youtube"], allow_install=False,
                min_height=1080,
            )
            disabled = sa.run_find(
                "1906 San Francisco earthquake", sources=["youtube"], allow_install=False,
                min_height=0,
            )
        blocked_candidate = blocked["angles"][0]["candidates"][0]
        self.assertEqual(blocked["verification"]["min_height"], 1080)
        self.assertFalse(blocked_candidate["auto_download"]["eligible"])
        reasons = " ".join(blocked_candidate["auto_download"]["reasons"])
        self.assertIn("below --min-height 1080px", reasons)
        self.assertIn("use --min-height 480 (or 720) for archive footage", reasons)
        self.assertEqual(disabled["verification"]["min_height"], 0)
        self.assertTrue(disabled["angles"][0]["candidates"][0]["auto_download"]["eligible"])

    def test_auto_fallback_selects_verified_sd_candidate_when_only_resolution_skip(self) -> None:
        raw = [{
            "id": "hd720000001",
            "title": "Lewis Hamilton Onboard Pole Lap",
            "channel": "FORMULA 1", "verified": True,
            "duration": 180, "views": 100, "width": 1280, "height": 720,
            "url": "https://www.youtube.com/watch?v=hd720000001",
        }]
        out_dir = self.root / "fallback-out"
        downloaded: list[str] = []

        def fake_download(url, target_dir, **kwargs):
            downloaded.append(url)
            return self._fake_record(Path(target_dir), raw[0])

        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(sa, "download_via_ytdlp", side_effect=fake_download):
            payload = sa.run_find(
                "Lewis Hamilton", angles_arg="onboard", sources=["youtube"], per_angle=1,
                download_n=1, out_dir=str(out_dir), allow_install=False,
            )
        self.assertEqual(downloaded, ["https://www.youtube.com/watch?v=hd720000001"])
        self.assertEqual(len(payload["downloads"]), 1)
        candidate = payload["angles"][0]["candidates"][0]
        self.assertTrue(candidate["auto_download"].get("fallback_selected"))
        self.assertTrue(any("auto fallback" in note.get("note", "") for note in payload["download_notes"]))
        skip_reasons = " ".join(
            reason for skip in payload["download_skips"] for reason in (skip.get("reasons") or [])
        )
        self.assertIn("use --min-height 480 (or 720) for archive footage", skip_reasons)

    def test_auto_reports_clear_remedy_when_only_unverified_sd_skipped(self) -> None:
        raw = [{
            "id": "sd720000001",
            "title": "Lewis Hamilton Onboard Pole Lap",
            "channel": "Some Channel", "verified": False,
            "duration": 180, "views": 100, "width": 1280, "height": 720,
            "url": "https://www.youtube.com/watch?v=sd720000001",
        }]
        out_dir = self.root / "report-out"
        with mock.patch.object(sa, "find_ytdlp", return_value="/fake/yt-dlp"), mock.patch.object(
            sa, "yt_search", return_value=[dict(raw[0])]
        ), mock.patch.object(sa, "download_via_ytdlp") as downloader:
            payload = sa.run_find(
                "Lewis Hamilton", angles_arg="onboard", sources=["youtube"], per_angle=1,
                download_n=1, out_dir=str(out_dir), allow_install=False,
            )
        downloader.assert_not_called()
        self.assertEqual(payload["downloads"], [])
        self.assertTrue(any(
            "skipped only on resolution" in error.get("message", "")
            and "use --min-height 480 (or 720) for archive footage" in error.get("message", "")
            for error in payload["download_errors"]
        ))


class ArchiveIntentTests(unittest.TestCase):
    def test_archive_intent_detection_and_min_height_resolution(self) -> None:
        self.assertTrue(verify.parse_intent("1906 San Francisco earthquake").archive)
        self.assertTrue(verify.parse_intent("1950s factory assembly line").archive)
        self.assertTrue(verify.parse_intent("Apollo 11 moonwalk").archive)
        self.assertTrue(verify.parse_intent("Library of Congress newsreel").archive)
        self.assertTrue(verify.parse_intent("British Pathé election").archive)
        self.assertTrue(verify.parse_intent("Lewis Hamilton", archive=True).archive)
        self.assertFalse(verify.parse_intent("Lewis Hamilton").archive)
        self.assertFalse(verify.parse_intent("Kerch Bridge strike December 2026").archive)
        self.assertEqual(verify.resolve_min_height("auto", archive=True), 480)
        self.assertEqual(verify.resolve_min_height("auto", archive=False), 1080)
        self.assertEqual(verify.resolve_min_height(720, archive=True), 720)
        self.assertEqual(verify.resolve_min_height(0, archive=True), 0)
        with self.assertRaises(ValueError):
            verify.resolve_min_height("bogus")
        with self.assertRaises(ValueError):
            verify.resolve_min_height(-5)

    def test_archive_source_match_for_loc_nasa_and_british_pathe(self) -> None:
        self.assertTrue(verify.archive_source_match({"channel": "Library of Congress"}))
        self.assertTrue(verify.archive_source_match({"channel": "NASA Johnson"}))
        self.assertTrue(verify.archive_source_match({"channel": "British Pathé"}))
        self.assertTrue(verify.archive_source_match({"title": "Apollo 11 (National Archives)"}))
        self.assertFalse(verify.archive_source_match({"channel": "Some Channel", "title": "Pole lap"}))


if __name__ == "__main__":
    unittest.main()

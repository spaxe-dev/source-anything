# Candidate verification (evidence-based ranking)

`sa.py find` used to rank YouTube candidates with title-keyword guesswork: subject tokens, view counts, duration and a verified-channel flag. That let wrong people, wrong seasons, wrong sport codes, fan edits and hour-long compilations climb the list.

`scripts/verify.py` replaces that with an **evidence-based verification layer**. It parses what the request actually asks for, scores every candidate from 0 to 1, attaches human-readable signals and reasons, dedupes across angles, and (with `--deep`) checks chapters and captions for the finalists.

**Responsibility:** verification is a sourcing aid, not clearance and not a gate. It records signals about identity fit from metadata; it never refuses, blocks or hides a candidate because confidence is low, and it makes no licence judgement. Low confidence means "check the frames and the source page before using this". The user decides licensing and is responsible for compliance — see [DISCLAIMER.md](../DISCLAIMER.md). No DRM, paywall, login or bot-challenge bypass is involved: deep mode only reads metadata and public subtitle tracks with `yt-dlp --skip-download`.

## What gets parsed from a request

`verify.parse_intent(subject, angle, user_words, pack=..., shots=...)` turns the subject, the shot angle, the `--pack` hint and optional `--words` into an intent:

| Field | Examples | Effect |
|---|---|---|
| Subject tokens | `Lewis Hamilton` → `lewis`, `hamilton`; `India vs Australia 2023 World Cup final` → `india`, `australia`, `world`, `cup`, `final` | Must appear in the title (or channel/description, at lower weight). Presentation noise (`best`, `top`, `shots`, `highlights`, `official`, `4k`, `season`, …) and years are removed first. |
| Aliases | `F1` ↔ `Formula 1`/`Formula One`; `Lionel Messi` ↔ `Messi`, `Leo Messi`; `Premier League` ↔ `EPL`; `Man Utd` ↔ `Manchester United`; `Apollo 11` ↔ `Apollo XI`; `Cristiano Ronaldo` ↔ `Ronaldo`, `CR7`; `USA` ↔ `United States`; `Six Nations` ↔ `6 Nations` | An alias match counts as the subject but scores slightly below the exact phrase (and is labelled so you can still check identity). |
| Years | `2023`, `1998` | Required in the title (or description at lower weight). A different year is a hard mismatch. |
| Seasons | `2023-24`, `2023/24`, `2023-2024`; `season 5`, `season two` | Range or numbered season must match. A different range/season is a hard mismatch. |
| Model numbers | `Pixel 10`, `Apollo 11`, `Top 10` | Required number; a sibling number in the same context (`Pixel 9`, `Apollo 13`, `Formula 2`) is flagged as a lookalike. |
| Matchups | `India vs Australia …`, `Hamilton vs Verstappen` | Both sides must appear. Only one side plus another opponent is flagged `wrong_matchup`. |
| Exclusions | `football not soccer`, `football, not women`, `cricket -women`, `… not 2019` | Titles/channels containing the excluded term are penalised. `not women` sets the women-exclusion flag; `not men's` requires women's. |
| Gender | `women's football`, `WSL`, `WNBA`, `USWNT`; `men's …` | Women's requests look for a women's marker; men's requests exclude women's markers. A men's title for a women's request is a hard mismatch. |
| Sport code | `football`, `soccer`, `NFL`, `rugby union`, `rugby league`, `cricket`, `NRL`, `basketball`, `F1`, `hockey`, plus `--pack` and angle hints (`touchdowns`, `wicket`, `dunks`, `pole lap`, …) | Candidates whose title/channel markers belong to a conflicting code (e.g. NFL under association football, NRL under rugby union, cricket under football) are penalised. `football not soccer` resolves to association football. Ambiguous words without hints accept both codes. |
| Angle terms | `onboard` (+ `cockpit`, `helmet cam`, `pov`), `pole lap` (+ `pole`, `qualifying`), `interview`, `wicket`, `goals`, `dunks`, `best moments`, … | Title should contain the angle or a listed synonym; otherwise `angle_missing`. |
| Duration expectation | `shots`/`best moments` → short clips (12–300 s ideal, >900 s is an overly long compilation); `highlights` 90–900 s; `interview`/`press conference`/`behind the scenes` 2–25 min; `documentary`/`full race`/`full match` long-form; default 45 s–15 min | Rewards duration fit and penalises shorts, tiny clips and bloated compilations. |
| Shorts | `#shorts`, `shorts`, `/shorts/` URLs | Penalised unless the angle asks for shorts/vertical clips. |

Extra constraints can be passed without polluting the search query:

```bash
python3 skills/source-anything/scripts/sa.py find "football" --pack football --words "not soccer, 2024"
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --per-angle 2
```

`--words` is parsed into the intent only; the YouTube query stays `subject + angle`.

## Signals and weights

Each candidate gets `confidence` (0..1), `score` (the additive sum below, kept for compatibility) and `signals`: a list of `{"code", "label", "weight"}`, sorted by absolute weight. Labels are written to be read by a human.

**Subject and identity**

| Code | Weight | Meaning |
|---|---|---|
| `subject_exact` | +2.4 | Title contains the exact subject phrase (and required year/season matches, if any). |
| `subject_alias` | +2.0 | Title matches a known alias of the subject (e.g. `Formula 1` for `F1`). |
| `subject_full` | +1.9 | Title mentions every subject term, not necessarily as one phrase. |
| `subject_in_channel` | +1.5 | Subject appears in the channel name instead of the title (e.g. official channel upload). |
| `subject_in_description` | +0.8 | Subject appears in the description only. |
| `subject_partial` | −1.2 to −3.2 | Only some subject terms appear; larger penalty for lower coverage. |
| `generic_name_only` | −1.6 | Multi-term subject where only one name term matches (`Hamilton` alone for `Lewis Hamilton`, `Lewis` alone for `Lewis Capaldi`). |
| `subject_missing` | −6.0 | Title, channel and description never mention the subject. |
| `number_match` / `lookalike_number` | +0.4 / −1.8 | Required model/top-N number present, or a lookalike (`Pixel 9`, `Apollo 13`, `Formula E`). |
| `matchup_match` / `wrong_matchup` | +0.5 / −2.8 | Both sides of a `vs` matchup appear, or only one does. |

**Time, sport, gender, exclusions**

| Code | Weight | Meaning |
|---|---|---|
| `year_match` / `year_in_description` | +0.8 / +0.35 | Required year in title / description. |
| `year_partial` / `year_unverified` | −1.0 / −0.8 | Some required years missing / year not shown. |
| `year_mismatch` | −3.5 | Title shows a different year. |
| `season_match` / `season_in_description` | +0.8 / +0.35 | Required season range in title / description. |
| `season_partial` / `season_unverified` | −1.2 / −0.9 | Only one year of the range, or no season shown. |
| `season_mismatch` | −3.5 | Title shows another season range or year. |
| `season_number_match` / `season_number_in_description` | +0.6 / +0.3 | `season N` matches. |
| `season_number_unverified` / `season_number_mismatch` | −0.6 / −3.0 | Season number absent / different. |
| `sport_match` / `wrong_sport_code` | +0.5 / −2.6 | Candidate sport markers agree with / contradict the expected code. |
| `excluded_term` | −4.5 (title/channel), −1.5 (description), cumulative cap −6.5 | Title contains a term the user excluded (`not soccer`). |
| `women_match` / `women_required_missing` | +0.6 / −1.3 | Women's marker present / missing for a women's request. |
| `wrong_gender` / `excluded_women` | −2.4 / −3.0 | Men's title for a women's request / women's title when women's is excluded. |

**Angle, duration, channel**

| Code | Weight | Meaning |
|---|---|---|
| `angle_match` / `angle_synonym` | +1.2 / +0.9 | Angle phrase or a listed synonym in the title. |
| `angle_in_description` / `angle_missing` | +0.3 / −1.8 | Angle terms only in description / absent from title. |
| `duration_fit` / `duration_ok` | +0.6 / +0.1 | Duration sits in the ideal / acceptable band for the angle. |
| `duration_unknown` / `duration_short` | −0.1 / −0.9 (−1.2 under 8 s) | No duration / shorter than ideal. |
| `duration_long` | −0.8 to −2.4 | Longer than the acceptable band. |
| `compilation_too_long` / `compilation_title` | −1.6 / −0.8 | Hour-long "best moments" compilations for a shots/clip request, or compilation phrasing. |
| `shorts_penalty` | −1.4 | Vertical short-form clip when not requested. |
| `verified_channel` | +0.9 | yt-dlp reports the channel as verified. |
| `official_channel` | +0.8 (+0.4 if already verified) | Channel matches the subject's own name, a known official alias (Formula 1, ICC, BCCI, FIFA, UEFA, Premier League, NBA, NFL, NASA, …) or an official channel for the expected sport. |
| `fan_upload` | −1.6 | Fan/edit/reupload/tribute/no-copyright markers in the channel or title (on a non-official channel). |

**Deep mode**

| Code | Weight | Meaning |
|---|---|---|
| `deep_chapter_match` | +0.55 | A chapter title matches the angle terms; the label includes the chapter timestamp. |
| `deep_transcript_match` | +0.35 | Captions contain the angle terms; the label includes the cue timestamp. |
| `deep_subject_mention` | +0.25 | Subject is mentioned in a chapter title or caption cue. |
| `deep_year_confirmed` | +0.25 | A required year/season appears in metadata, chapters or captions when the title lacked it. |
| `deep_no_match` | −0.35 | Chapters/subtitles exist but never mention the angle terms. |
| `deep_no_data` / `deep_unavailable` | 0 | No chapters/subtitles, or the lookup failed/timed out. Confidence is left unchanged. |

## Confidence

`score` is the sum of signal weights. `confidence` maps it through a logistic curve centred at 0.8 with slope 0.6:

```text
confidence = 1 / (1 + exp(-0.6 * (score - 0.8)))
```

While any **hard mismatch** signal is present (`wrong_sport_code`, `year_mismatch`, `season_mismatch`, `season_number_mismatch`, `wrong_matchup`, `excluded_term`, `excluded_women`, `lookalike_number`, `wrong_gender`), confidence is capped at **0.60** until the conflict is resolved.

Rough reading:

| Confidence | What it usually means |
|---|---|
| ≥ 0.85 | Strong metadata match: right entity, right angle, fit duration, and often a verified/official channel, matching year/season or deep evidence. Still check frames and the source page. |
| 0.65 – 0.85 | Probable fit; one thing is unverified (no year in title, fan/unverified channel, only one subject term, or deep evidence did not confirm the angle). |
| 0.45 – 0.65 | Uncertain: partial subject match, wrong angle, or a hard mismatch holding it at the cap. |
| < 0.45 | Weak: unrelated subject, lookalike, missing year/season, wrong sport code, excluded term, or an off-topic compilation. |

View counts are only a tie-breaker in sorting; they do not add confidence.

## Dedupe across angles

Candidates are deduped by **video id** (or URL) and by **normalised title**: lowercase, diacritics stripped, stopwords and presentation noise (`official`, `video`, `hd`, `4k`, `full`, `clip`, …) removed, tokens singularised. So `Lewis Hamilton Onboard Pole Lap (Official Video)` and `LEWIS HAMILTON - Onboard Pole Lap [4K HD]` collapse to `lewis hamilton onboard pole lap`.

In `find`, every candidate is verified against its own angle first, then all `(angle, candidate)` pairs are considered in confidence order across all angles: a video that surfaces under several angles is kept once, in the angle where it scores highest. `rank_candidates()` (used by callers and tests) keeps the same id/title dedupe through the `seen` set.

## `find` output

JSON candidates keep the old fields and add verification:

```json
{
  "id": "AI3JzYCL3K0",
  "title": "Lewis Hamilton's Stunning Pole Lap | 2018 Singapore Grand Prix",
  "channel": "FORMULA 1",
  "verified": true,
  "duration": 119,
  "url": "https://www.youtube.com/watch?v=AI3JzYCL3K0",
  "score": 6.0,
  "confidence": 0.958,
  "signals": [
    {"code": "subject_exact", "label": "title contains exact subject phrase 'lewis hamilton'", "weight": 2.4},
    {"code": "angle_match", "label": "angle match: 'pole lap'", "weight": 1.2}
  ],
  "deep": {
    "status": "ok",
    "chapters": 3,
    "transcript": {"language": "en", "kind": "auto", "cues": 102},
    "matches": [
      {"source": "transcript", "start": 37.2, "end": 41.0, "text": "…", "terms": ["overtake"], "score": 0.7}
    ],
    "subject_mentioned": true,
    "year_confirmed": false,
    "cached": false,
    "notes": [],
    "error": null
  }
}
```

The payload also carries `verification`: `{"engine": "verify", "deep": bool, "deep_checked": N, "intent": {...}}` with the parsed subject tokens, aliases, years, seasons, exclusions, gender flags, sport codes, matchup sides and duration target.

Markdown output shows `confidence 0.96` on each candidate line, a compact `signals:` line (top five by weight) and, with `--deep`, a `moments:` line such as `1:12–1:55 [chapter] "Onboard pole lap"`. A `Verification focus:` line summarises parsed constraints (year, season, exclusions, sport, shots).

Downloads are unchanged: the top candidates per angle are still offered to `--download` in ranked order, and no candidate is blocked by confidence.

## Deep mode (`--deep`)

```bash
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton" --pack motorsport --per-angle 2 --sources youtube --deep --json
```

For each finalist (the candidates selected per angle, after dedupe) deep mode runs one metadata-only `yt-dlp` command inside a temporary directory:

```text
yt-dlp --skip-download --no-warnings --no-playlist --ignore-errors \
  --write-info-json --write-subs --write-auto-subs \
  --sub-langs "en,en-US,en-GB,en-orig" --sub-format vtt \
  -o "<tmp>/%(id)s.%(ext)s" -- "https://www.youtube.com/watch?v=<id>"
```

- **Never downloads the video**: `--skip-download`; only `<id>.info.json` (chapters, description, upload date, subtitle availability) and English `.vtt` subtitle files are kept, then the temp dir is deleted.
- **Bounded**: `timeout=45` seconds per video (subprocess timeout). Finalists are checked in parallel with up to six workers. Cold deep runs cost roughly 4–7 s per video; cached ids are instant.
- **Manual captions preferred** over automatic captions; subtitle files are capped at 4 MB and 6,000 cues. Rolling duplicate caption lines are collapsed and inline timing/style tags stripped.
- **Graceful**: missing chapters, missing subtitles, non-zero `yt-dlp` exits caused by one unavailable subtitle track, timeouts, missing binary and non-YouTube URLs all return a normal result with `status` `"no_data"` or `"error"` — `find` never fails because of deep mode.
- **Cache**: successful evidence is cached per video id as JSON under `<cache>/verify/<id>.json`, where `<cache>` is `SOURCE_ANYTHING_CACHE` or `~/.cache/source-anything` (same root as `sa.py`). Cached evidence is re-matched against each angle's query terms, so one lookup serves every angle. Delete that folder to refresh. Errors are not cached.
- **What is matched**: angle terms and their synonyms (e.g. `onboard`, `on-board`, `on board`, `helmet cam`, `cockpit`, `driver cam`, `pov`) against chapter titles and caption cues. For a plain subject search (no angle), the subject and its aliases are used. Subject mentions are checked separately. Matches are merged into short segments and reported as `deep.matches` with `source` (`chapter` or `transcript`), `start`, `end`, `text`, `terms` and `score`; the candidate's `confidence` and `score` are recomputed with the deep signals (and the hard-mismatch cap still applies). Candidates within an angle are re-sorted by the updated confidence.
- **Using a moment**: pass its span to `sa.py download URL --section START-END` (needs `ffmpeg`), or inspect the page yourself first.

Programmatic helper:

```python
import verify

lookup = verify.lookup_video_moments(
    "https://www.youtube.com/watch?v=VIDEO_ID",
    ["onboard", "pole lap"],
    ytdlp="/path/to/yt-dlp",
    subject_terms=["Lewis Hamilton"],
    years=[2024],
    timeout=45,
    cache_dir=None,          # defaults to <SOURCE_ANYTHING_CACHE>/verify
)
lookup["status"]             # "ok" | "no_data" | "error"
lookup["matches"]            # [{"source", "start", "end", "text", "terms", "score"}, ...]
lookup["subject_mentioned"]  # bool
lookup["year_confirmed"]     # bool
```

Lower-level pieces are public too: `verify.fetch_video_evidence(target, ytdlp, ...)` (cached chapters + captions evidence), `verify.match_evidence(evidence, query_terms)` (pure timestamp matcher), `verify.parse_vtt(text)` (WebVTT/SRT parser), `verify.parse_intent(...)`, `verify.verify_candidate(candidate, intent)`, `verify.apply_lookup(result, intent, lookup)`, `verify.candidate_keys(candidate)` and `verify.dedupe_candidates(...)`.

## Limits

- **No vision model, no frame or audio inspection.** Verification reads titles, channel names, descriptions, durations, verified flags, chapter titles and captions only. It cannot see whether the right person is on screen, whether the kit/sponsor/car is the right year, whether the clip is watermarked, letterboxed, vertical or low quality. The contact-sheet and source-page checks in [search-playbooks.md](search-playbooks.md) §8 still apply.
- **Still heuristic.** Weights, thresholds, aliases, angle synonyms, sport markers and official-channel names are hand-tuned tables in `scripts/verify.py`, not a learned model. Niche nicknames, non-English titles, transliterations, rebrands and new competitions can be missed; add them to the tables and tests when you find a gap.
- **Titles lie.** Clickbait, mislabelled reuploads, recaps covering several years, or a title mentioning a team only in passing can still score well or poorly. `year_unverified` and `women_required_missing` are soft because titles often omit context that descriptions or the footage itself confirm.
- **Caption coverage is uneven.** Many videos (especially short sports clips) have no chapters or subtitles; deep mode then reports `no_data` and does not change confidence. Automatic captions are noisy, English-only by default (`--sub-langs` can be widened through the helper but not the CLI), can mishear names, and are truncated at the size/cue caps. `deep_no_match` is a mild signal because an onboard lap can be real without anyone saying "onboard".
- **Deep mode only checks finalists.** Candidates down the ranking are not checked; raising `--per-angle` checks more videos and takes longer. It only applies to YouTube ids.
- **Official/fan classification is approximate.** The verified flag is strong evidence; the official-channel list covers common leagues, teams, drivers, federations and brands but not every broadcaster or team. Broadcasters are usually caught via the verified flag rather than `official_channel`; fan channels without obvious markers can pass as neutral.
- **Confidence is not licence, quality or permission.** A 0.97 official clip is still © its owner; a 0.5 fan clip may be the only footage of the moment. Signals are recorded to inform your choice, never to gatekeep it. Licence signals live in [rights.md](rights.md).

## Tests

`tests/test_verify.py` covers intent parsing, pure scoring cases (correct entity vs wrong person, lookalike names and model numbers, wrong year/season, wrong sport code, exclusions, gender, matchups, official vs fan uploads, shorts and compilations, angle synonyms), dedupe by id and normalised title, deep lookups against a fake `yt-dlp` script (manual/auto captions, missing chapters/subtitles, timeout, non-zero exits, caching, `--skip-download` flags) and mocked `find` integration including `--deep` re-ranking and Markdown/JSON output. Run everything with:

```bash
python3 -m unittest discover -s tests -v
```

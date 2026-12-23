# Candidate verification (evidence-based ranking)

`sa.py find` used to rank YouTube candidates with title-keyword guesswork: subject tokens, view counts, duration and a verified-channel flag. That let wrong people, wrong seasons, wrong sport codes, fan edits and hour-long compilations climb the list.

`scripts/verify.py` replaces that with an **evidence-based verification layer**. It parses what the request actually asks for (classifying entity vs event/news vs generic-footage requests and product/tech topics), scores every candidate from 0 to 1, attaches human-readable signals and reasons, dedupes across angles, probes finalist metadata-only (resolution plus yt-dlp `categories`, `tags`, `channel`, `uploader_id`, `description` and `channel_is_verified`), classifies source content type, and (with `--deep`) checks chapters and captions for the finalists. Metadata ranking is paired with **real-frame visual evidence** from `scripts/visual.py` (`sa.py preview`, automatic post-download contact sheets and `sa.py review`) so a rank or thumbnail is never presented as visual verification.

**Responsibility:** verification is a sourcing aid, not clearance and not a gate. It records signals about identity fit from metadata and from sampled frames; it never refuses, blocks or hides a candidate because confidence is low, and it makes no licence judgement. Low confidence means "open the contact sheet and check the source page before using this". The user decides licensing and is responsible for compliance — see [DISCLAIMER.md](../DISCLAIMER.md). No DRM, paywall, login or bot-challenge bypass is involved: deep mode reads metadata and public subtitle tracks with `yt-dlp --skip-download`; visual previews sample public media/thumbnail URLs or read local files.

## What gets parsed from a request

`verify.parse_intent(subject, angle, user_words, pack=..., shots=...)` turns the subject, the shot angle, the `--pack` hint and optional `--words` into an intent:

| Field | Examples | Effect |
|---|---|---|
| Subject tokens | `Lewis Hamilton` → `lewis`, `hamilton`; `India vs Australia 2023 World Cup final` → `india`, `australia`, `world`, `cup`, `final` | Must appear in the title (or channel/description, at lower weight). Presentation noise (`best`, `top`, `shots`, `highlights`, `official`, `4k`, `season`, …) and years are removed first. |
| Request kind / domain | `Tel Aviv protests December 2026` → `kind: event`, `domain: news`; `rainy city street b-roll` → `kind: generic`; `city street at night` with `--pack broll` → `kind: generic`; `humanoid robots 2026` → `kind: entity`, `domain: product_tech`; `Lewis Hamilton` → `kind: entity` | News/event requests strip event/issue words and month names out of the hard subject into `soft_tokens`/`date_tokens`; generic requests treat presentation markers (`b-roll`, `aerial`, `timelapse`, …) as soft and relax partial-match penalties. A subject made only of presentation markers (e.g. `b-roll`) leaves no hard subject tokens so angles drive selection. `--pack broll` marks entity-style subjects as generic b-roll (clear event/news subjects keep event classification) and uses the shots/clip duration target. Product/tech requests use brand-channel and third-party-news signals. |
| Aliases and variants | `F1` ↔ `Formula 1`/`Formula One`; `Lionel Messi` ↔ `Messi`, `Leo Messi`; `Premier League` ↔ `EPL`; `Man Utd` ↔ `Manchester United`; `Apollo 11` ↔ `Apollo XI`; `Kerch Bridge` ↔ `Crimean Bridge`; `France` ↔ `French`, `Israel` ↔ `Israeli`, `rainy` ↔ `rain`; USA/UK/UAE/NZ and country demonyms | An alias/demonym match counts as the subject but scores slightly below the exact phrase (and is labelled so you can still check identity). |
| Soft event/date terms | `Kerch Bridge strike December 2026` → core `kerch bridge`, soft `strike`, date `december`, year `2026`; `France cost-of-living protests December 2026` → core `france`, soft `cost`, `living`, `protests`; `Tel Aviv clashes` matches the protest group via `clashes`/`protest`/`rally`/`unrest` | Event/issue terms (strike/attack, protest/clashes, conflict, election, disaster, cost-of-living, summit, legal, launch, casualty, aid, news) score as soft matches with synonyms and a small missing-term note, never as required tokens. Month names are soft date terms. `--words` tokens never become soft. |
| Years | `2023`, `1998`; event/product-tech requests with `2026` | Required in the title (or description at lower weight). A different year is a mismatch. For event/news and product/tech requests a year absent from title/description gets weight `0.0` (soft note) and a year in the description gets a small bonus, so relevant clips without the year in the title are not buried. |
| Seasons | `2023-24`, `2023/24`, `2023-2024`; `season 5`, `season two` | Range or numbered season must match. A different range/season is a hard mismatch. |
| Model numbers | `Pixel 10`, `Apollo 11`, `Top 10` | Required number; a sibling number in the same context (`Pixel 9`, `Apollo 13`, `Formula 2`) is flagged as a lookalike. |
| Matchups | `India vs Australia …`, `Hamilton vs Verstappen` | Both sides must appear. Only one side plus another opponent is flagged `wrong_matchup`. |
| Exclusions | `football not soccer`, `football, not women`, `cricket -women`, `… not 2019` | Titles/channels containing the excluded term are penalised. `not women` sets the women-exclusion flag; `not men's` requires women's. |
| Gender | `women's football`, `WSL`, `WNBA`, `USWNT`; `men's …` | Women's requests look for a women's marker; men's requests exclude women's markers. A men's title for a women's request is a hard mismatch. |
| Sport code | `football`, `soccer`, `NFL`, `rugby union`, `rugby league`, `cricket`, `NRL`, `basketball`, `F1`, `hockey`, plus `--pack` and angle hints (`touchdowns`, `wicket`, `dunks`, `pole lap`, …) | Candidates whose title/channel markers belong to a conflicting code (e.g. NFL under association football, NRL under rugby union, cricket under football) are penalised. `football not soccer` resolves to association football. Ambiguous words without hints accept both codes. |
| Angle terms | `onboard` (+ `cockpit`, `helmet cam`, `pov`), `pole lap` (+ `pole`, `qualifying`), `interview`, `wicket`, `goals`, `dunks`, `best moments`, `rain` (+ `rainy`, `raining`, `rainfall`), `neon` (+ `neon-lit`, `neon lights`), `city street`, `hands`, `night`, `traffic`, …; event angles like `explosions`/`strikes`/`clashes` also match strike/attack/explosion/damage and protest/clash synonyms | Title should contain the angle or a listed synonym/lemma variant. Token-level lemmas cover `rain`/`rainy`/`raining`, `neon-lit`/`neon lights`, `glow`/`glowing`, `crowd`/`crowded`, etc. For entity/sport/news requests a missing angle is `angle_missing` (`−1.8`), softened from `−1.8` to `−0.3` for known news agencies/archives/official channels and to `−0.5` when the full subject plus an event term already match. For generic/b-roll requests (`--pack broll`, `b-roll` subject) angle terms are soft visual hints: `−0.3` when the subject is fully covered, `−0.8` when subject evidence is partial. Explicit `--words` constraints stay hard subject tokens either way. |
| Duration expectation | `shots`/`best moments` → short clips (12–300 s ideal, >900 s is an overly long compilation); `highlights` 90–900 s; `interview`/`press conference`/`behind the scenes` 2–25 min; `documentary`/`full race`/`full match` long-form; default 45 s–15 min | Rewards duration fit and penalises shorts, tiny clips and bloated compilations. |
| Shorts | `#shorts`, `shorts`, `/shorts/` URLs | Penalised unless the angle asks for shorts/vertical clips. |

Extra constraints can be passed without polluting the search query:

```bash
python3 skills/source-anything/scripts/sa.py find "football" --pack football --words "not soccer, 2024"
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --per-angle 2
```

`--words` is parsed into the intent only; the YouTube query stays `subject + angle`. **Explicit `--words` constraints stay hard:** `--words "protests, not gaza"` requires `protests` in the title even though `protests` is a soft event word inside the subject, and keeps exclusions/years strict.

## Resolution, quality flags and auto-download gates

Candidates are never hidden and confidence never blocks a listing. Auto-selection by `find --download N` is gated by the documented rules below; explicit `sa.py download URL` remains allowed for any listed candidate.

| Flag / rule | Default | Behaviour |
|---|---|---|
| `--min-confidence X` | `auto`: `0.60` entity/news/sport, `0.42` generic/b-roll | Candidates with `confidence < X` stay listed with `auto_download.eligible: false` and a reason, but `--download` skips them. When the flag is omitted, `verify.min_confidence_for_intent(intent, explicit)` picks the floor: `0.60` for entity/news/sport requests and `0.42` for generic/b-roll requests (`kind: generic`, including `--pack broll`). An explicit `--min-confidence X` (including `0.60` or `0`) overrides the default; `0` disables the floor. Each candidate's `auto_download.min_confidence` records the effective floor. |
| `--min-height P\|auto` | `auto` | Source-height gate for YouTube `--download` and open `--download-open` auto-selection. Known heights below the effective floor stay listed but are skipped with a reason (`resolution 640x480 below --min-height 1080px; use --min-height 480 (or 720) for archive footage` for entity/news/archive requests; generic/b-roll skips omit the archive-footage hint); unknown resolution (including failed probes) is **not** silently treated as low-res — it passes with `resolution unknown; --min-height could not be verified`. `auto` uses 1080px for modern entity/news/product requests and 480px for historical/archive intent (years <= 1995, archive/newsreel/historical wording, archive institutions such as Library of Congress/NASA/British Pathé/NARA/Prelinger, or `--archive`) and for archive-source candidates. Explicit `P` overrides; `0` disables. When every high-confidence candidate is skipped only on resolution, auto mode selects the best verified/archive candidate as a recorded fallback (`auto_download.fallback_selected`, `download_notes`) or reports the remedy in `download_errors`. |
| `--archive` | off | Force archive/historical intent for the run: `--min-height auto` resolves to 480px and open ranking favours original archival sources over Archive reuploads. |
| Low-value title/channel flags | always flagged | Titles/channels matching commentary, reaction, explainer/“explained”, infographic/vector, static-card/slideshow, blurred/copyright-card or end-card/“Like & Share”/“Stay Tuned” wording are penalised (`low_value_title`, max `−2.0`) and skipped by `--download`. Misleading resolution claims (`misleading_resolution`: title says 4K/1080p while measured metadata is lower) are always flagged and penalised (`−0.7`), but auto-download blocks only egregious overclaims (e.g. 4K at <=720p, 8K at <=1440p, or claimed height >=3× actual) or candidates already below `--min-height`; a 4K-titled 1920×1080 clip gets a recorded note and remains eligible. Channel-name commentary/OSINT/analysis families (`Insights`, `Frontline`, `Update from`, `Explains`, `Analysis`, `Geopolitics`, `Military Update`, `OSINT`, …), first-person/opinion description wording and, with `--deep`, bounded chapter/subtitle commentary cues add blocking commentary flags for event/news queries; kids/edutainment/animation metadata (`kids_edutainment`) is blocked for factual/history queries. Blocked candidates remain listed and explicitly downloadable after checking frames. A flag is skipped when the user explicitly asked for that concept (e.g. subject contains `explained` or asks for kids content). |
| Authentic-source gate (event/news) | on | Event/news auto-download (`intent.kind == "event"` or `intent.domain == "news"`) requires a known news agency/outlet, archive/institution (`archive_institution_channel`) or verified official channel (`authentic_source: true`). Commentary/OSINT/analysis and unverified non-agency sources stay listed but are skipped with a reason suggesting `--download-commentary` or an explicit `sa.py download URL`. `--download-commentary` opts back into commentary auto-download. |
| `--download-commentary` | off | Explicit override for the event/news authentic-source preference and commentary-related low-value flags during `find --download`. Does not bypass confidence, resolution, duration or kids/blur/card gates; explicit `sa.py download URL` never needed it. |
| Content-type classification | recorded on every candidate | `quality.content_type` (also top-level `content_type`, `authentic_source`) is one of `news_agency`, `archive_institution`, `kids_edutainment`, `commentary_analysis`, `stock` or `other`, with `quality.content_type_label`, `quality.content_type_reasons`, `authentic_required` and `needs_visual_review: true`. Known news agencies/outlets (AP, Reuters, AFP, AP Archive, Getty, PA, BBC, DW, France 24, Guardian, Sky, Al Jazeera, WION, …), archives/institutions (Library of Congress/LOC, NASA/NASA Johnson, NARA/National Archives, British Pathé, AP Archive, Internet Archive, Prelinger, …) and verified official channels are authentic; commentary/OSINT channel-name families, title/description first-person wording, kids/edutainment/animation metadata (`categories`/`tags`/`channel`/`description`) and stock/b-roll wording are classified and demoted. |

**Resolution probe (metadata only).** Flat `yt-search` entries carry no width/height or rich metadata, so after finalists are selected `find` runs a bounded `yt-dlp --skip-download --no-playlist --no-warnings --dump-json -- URL` probe for finalists lacking resolution (20 s timeout each, at most 24 per run, six workers, success cached per video id in `<cache>/verify/probe-<id>.json`). It never downloads media. Width/height come from `width`/`height` or the largest non-audio `formats[]` entry; optional bitrate (`tbr`/`vbr`), a bounded `description`, `channel`, `uploader_id`, `categories`, `tags`, `channel_is_verified` and a `thumbnail` URL are attached for classification and manual/agent inspection (Source Anything does not inspect pixels). Candidates are re-verified with the measured metadata and re-sorted within each angle:

- `quality.resolution` exposes `width`, `height`, `label` (e.g. `1920x1080`), `height_label`, optional `bitrate_kbps` (from yt-dlp `tbr`/`vbr` metadata when available), `source` (`yt-dlp metadata probe`, `search metadata` or `unavailable`), `reason` (e.g. `yt-dlp metadata probe reported 1920x1080`, or why it is unknown), `claimed` (from title tokens like `4K`/`1080p`), `misleading_claim` and `misleading_egregious`.
- `quality` also exposes `thumbnail`, `needs_visual_review: true`, `content_type`, `content_type_label`, `content_type_reasons`, `authentic_source` and `authentic_required`. Auto-downloaded candidates/entries carry `thumbnail` + `needs_visual_review: true` so an agent can contact-sheet check frames before editing.
- `quality.flags` lists low-value flags (commentary, commentary families, kids/edutainment, deep commentary, reaction, explainer, infographic, static-card, blurred, end-card) and `misleading_resolution` when the title claims `4K`/`1080p`/etc. but measured height is lower (`−0.7` signal). Resolution signals add small quality weighting: `resolution_uhd` +0.5, `resolution_1440p` +0.4, `resolution_1080p` +0.3, `resolution_720p` 0.0, `low_resolution` −0.7; unknown resolution adds no signal (neutral).
- `auto_download` on each candidate records `eligible`, `reasons`, `notes`, thresholds used, `download_commentary`, `authentic_required`, `authentic_source`, `content_type`, `thumbnail` and `needs_visual_review`. Skipped auto-downloads are recorded in JSON `download_skips[]` (source, angle, url, title, confidence, height, flags, content type, thumbnail, reasons) and rendered under `### Auto-download skips` in Markdown, so you can see exactly why a clip was not fetched.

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
| `subject_partial` | −0.5 to −2.2 (event −0.5 to −1.5; generic −0.5 to −1.7; entity −1.2 to −3.2) | Only some subject terms appear; event/generic requests use gentler penalties. |
| `generic_name_only` | −1.6 | Multi-term **entity** subject where only one name term matches (`Hamilton` alone for `Lewis Hamilton`, `Lewis` alone for `Lewis Capaldi`). |
| `subject_missing` | −6.0 | Title, channel and description never mention the subject. |
| `number_match` / `lookalike_number` | +0.4 / −1.8 | Required model/top-N number present, or a lookalike (`Pixel 9`, `Apollo 13`, `Formula E`). |
| `matchup_match` / `wrong_matchup` | +0.5 / −2.8 | Both sides of a `vs` matchup appear, or only one does. |
| `event_term_match` | +0.45 first group, +0.25 each extra (title; half in channel/description, cap +0.95) | Soft event/issue term or synonym matches (`protests` ↔ `clashes`/`rally`, `strike` ↔ `attack`/`damage`, `cost of living` ↔ `inflation`/`prices`). |
| `event_terms_missing` | −0.35 | Event request has soft event/issue terms but none appear in title/channel/description (mild relevance signal, never a hard gate). |
| `date_match` / `date_unverified` | +0.3 / 0 | Month/date term appears in metadata / does not appear (soft note, no penalty). |

**Time, sport, gender, exclusions**

| Code | Weight | Meaning |
|---|---|---|
| `year_match` / `year_in_description` | +0.8 / +0.35 (+0.6 / +0.4 for event/news and product/tech) | Required year in title / description. |
| `year_partial` / `year_unverified` | −1.0 / −0.8; event/news and product/tech: −0.25 / **0.0** | Some required years missing / year not shown. Soft requests get a neutral/gentle `year_unverified` so clips without the year in the title are not buried; deep lookup can still confirm it. |
| `year_mismatch` | −3.5 (−2.5 for event/news and product/tech) | Title shows a different year. |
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
| `angle_match` / `angle_synonym` | +1.2 / +0.9 | Angle phrase, synonym or lemma variant in the title (e.g. `rain` matches `Rainy`/`Raining`; event angles like `explosions` match `strikes`/strike/attack/explosion/damage and protest/clash families). |
| `angle_in_description` / `angle_missing` | +0.3 / −0.3 to −1.8 | Angle terms only in description / absent from title. Entity/sport/news requests keep the strict −1.8 penalty (softened to −0.3 for known news agencies/archives/official channels and −0.5 when the full subject plus an event term already match); generic/b-roll requests treat angles as soft hints (−0.3 with full subject coverage, −0.8 partial). |
| `duration_fit` / `duration_ok` | +0.6 / +0.1 | Duration sits in the ideal / acceptable band for the angle. |
| `duration_unknown` / `duration_short` | −0.1 / −0.9 (−1.2 under 8 s) | No duration / shorter than ideal. |
| `duration_long` | −0.8 to −2.4 | Longer than the acceptable band. |
| `compilation_too_long` / `compilation_title` | −1.6 / −0.8 | Hour-long "best moments" compilations for a shots/clip request, or compilation phrasing. |
| `shorts_penalty` | −1.4 | Vertical short-form clip when not requested. |
| `verified_channel` | +0.9 (+1.0 for event/news requests) | yt-dlp reports the channel as verified. |
| `official_channel` | +0.8 (+0.4 if already verified) | Channel matches the subject's own name, a known official alias (Formula 1, ICC, BCCI, FIFA, UEFA, Premier League, NBA, NFL, NASA, Tesla, Figure, UBTECH, Xiaomi, …) or an official channel for the expected sport. |
| `news_agency_channel` | +0.5 verified / +0.3 unverified event/news; +0.45 verified / +0.3 unverified otherwise | Channel matches a known news agency/outlet (Reuters, AP, AFP, BBC/DW/France 24, Guardian, Sky, Al Jazeera, WION, PA, Getty, Times of Israel, etc.) or archive-style outlet. Credibility prior applies to entity/historical queries too, not only event/news. |
| `archive_institution_channel` | +0.6 verified / +0.4 unverified event/news; +0.8 verified / +0.6 unverified otherwise | Channel matches a known archive/institution (Library of Congress/LOC, NASA/NASA Johnson, NARA/National Archives, British Pathé, AP Archive, Getty Images, BBC Archive, Internet Archive, Prelinger, Smithsonian, …) — gives authentic-source prior across domains. |
| `commentary_source` | −0.6 | Event/news/history/archive candidate classified as commentary/OSINT/analysis content; prefer raw agency/archive footage. |
| `kids_edutainment_source` | −0.8 | Factual/history/archive candidate classified as kids/edutainment/animation (unless the request explicitly asks for kids content); also adds the blocking `kids_edutainment` flag. |
| `official_brand_channel` | +1.6 | Product/tech topic whose channel exactly matches a known official company/brand channel (Figure, Tesla, UBTECH, Boston Dynamics, Unitree, Xiaomi, OpenAI, Samsung, …), even when the subject is a topic (`humanoid robots`) rather than the brand. |
| `third_party_news_channel` | −0.5 | Product/tech request where the channel looks like a third-party news/blog/outlet (TechCrunch, SCMP, …) rather than the official company/brand source. |
| `low_value_title` | −1.0 each, cumulative cap −2.0 | Title/channel flags: commentary, commentary_family (Update from/Frontline/Insights/Geopolitics/Military Update/OSINT/Analysis…), reaction, explainer/“explained”, infographic/vector, static-card/slideshow, blurred/copyright-card, end-card/“Like & Share”/“Stay Tuned”, kids_edutainment, deep_commentary. |
| `resolution_uhd` / `resolution_1440p` / `resolution_1080p` / `resolution_720p` / `low_resolution` | +0.5 / +0.4 / +0.3 / 0.0 / −0.7 | Measured source height from metadata probe or candidate fields; unknown resolution adds nothing. |
| `misleading_resolution` | −0.7 | Title claims `4K`/`1080p`/`720p` etc. but measured height is lower (e.g. “4K” delivering 720p). |
| `fan_upload` | −1.6 | Fan/edit/reupload/tribute/no-copyright markers in the channel or title (on a non-official channel). |

**Deep mode**

| Code | Weight | Meaning |
|---|---|---|
| `deep_chapter_match` | +0.30 | A non-generic chapter title substantively matches the angle/query terms (generic labels like Introduction, Intro, Welcome, Conclusion, Outro, Recap and filler-only hits like “archive footage” are ignored); the label includes the chapter timestamp. Chapter weight is lower than transcript weight. |
| `deep_transcript_match` | +0.45 | Captions contain the angle terms; the label includes the cue timestamp. Primary transcript evidence outweighs a chapter mention. |
| `deep_subject_mention` | +0.40 | Subject is mentioned in a chapter title or caption cue. |
| `deep_commentary` | −0.8 | Bounded scan (first 200 cues/30 chapters) finds first-person/opinion commentary wording (`in this video`, `welcome back`, `my analysis`, repeated `I think`/`in my opinion`) for an event/news/history query on a non-agency source; also adds the blocking `deep_commentary` flag. |
| `deep_year_confirmed` | +0.25 | A required year/season appears in metadata, chapters or captions when the title lacked it. |
| `deep_no_match` | 0 | Chapters/subtitles exist but never mention the angle terms. Absence is not contradictory evidence, so confidence stays neutral (soft note only). |
| `deep_no_data` / `deep_unavailable` | 0 | No chapters/subtitles, or the lookup failed/timed out. Confidence is left unchanged. |

Missing or unavailable evidence never lowers confidence; only positive matches add evidence. An actual factual contradiction (wrong year, wrong sport code, lookalike number, excluded term, etc.) still comes from the metadata signals above and can cap confidence.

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
  "width": 1920,
  "height": 1080,
  "resolution": "1920x1080",
  "resolution_source": "yt-dlp metadata probe",
  "signals": [
    {"code": "subject_exact", "label": "title contains exact subject phrase 'lewis hamilton'", "weight": 2.4},
    {"code": "angle_match", "label": "angle match: 'pole lap'", "weight": 1.2}
  ],
  "quality": {
    "resolution": {
      "width": 1920, "height": 1080, "label": "1920x1080", "height_label": "1080p",
      "bitrate_kbps": 4500.0,
      "source": "yt-dlp metadata probe",
      "reason": "yt-dlp metadata probe reported 1920x1080",
      "claimed": null, "claimed_height": null, "misleading_claim": false
    },
    "flags": [], "flag_details": [], "flag_labels": [], "thumbnail": "https://i.ytimg.com/…",
    "needs_visual_review": true,
    "content_type": "news_agency", "content_type_label": "news/agency",
    "content_type_reasons": ["known news agency/outlet channel: Reuters"],
    "authentic_source": true, "authentic_required": false
  },
  "content_type": "news_agency",
  "authentic_source": true,
  "needs_visual_review": true,
  "auto_download": {
    "eligible": true, "reasons": [], "notes": [], "min_confidence": 0.6, "min_height": 1080,
    "min_height_mode": "auto", "download_commentary": false, "authentic_required": false,
    "authentic_source": true, "content_type": "news_agency",
    "thumbnail": "https://i.ytimg.com/…", "needs_visual_review": true
  },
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

The payload also carries `verification`: `{"engine": "verify", "deep": bool, "deep_checked": N, "resolution_probes": N, "resolution_resolved": N, "resolution_probe_failures": N, "min_height": P, "min_height_requested": "auto"|P, "min_height_mode": "auto"|"explicit", "archive_intent": bool, "total_mb": N, "dry_run": bool, "intent": {...}}` with the parsed subject tokens, kind/domain, archive intent, core subject, soft/date tokens, aliases, years, seasons, exclusions, gender flags, sport codes, matchup sides and duration target. Top-level `download_skips` lists auto-download skips with reasons (including `total_budget` skips with `projected_bytes`); `download_notes` carries soft notes such as unknown-size or auto-fallback decisions, and `budget` summarises `total_mb`/`used_bytes`/`remaining_bytes`/`skips`.

Markdown output shows resolution and `confidence 0.96` on each candidate line, a compact `signals:` line (top five by weight), `quality flags:` and `auto-download: skipped (...)` lines when relevant, and with `--deep` a `moments:` line such as `1:12–1:55 [chapter] "Onboard pole lap"`. A `Verification focus:` line summarises parsed constraints (kind/domain, soft/date terms, year, season, exclusions, sport, shots). When `--download` skips candidates, an `### Auto-download skips` section lists title, confidence, height, flags and each reason.

Auto-download in `find --download N` skips candidates that fail the effective `--min-confidence` floor (auto: `0.60` entity/news/sport, `0.42` generic/b-roll; explicit override wins), the `--min-height P|auto` gate (known heights below the effective floor; unknown resolution passes with a note), the projected `--total-mb` budget (default 500 MB; sizes come from declared bytes, probed bitrate × duration or a height-based estimate and over-budget items record `projected_bytes` and a clear reason), low-value title/channel flags, egregious misleading resolution claims (non-egregious overclaims are penalised and noted only), or the event/news authentic-source requirement, then continues to the next eligible candidate per angle (a blocked commentary rank 1 or a failed/403 download falls through to the next eligible candidate; earlier per-angle errors are kept in `download_errors` and marked `fallback_succeeded: true` once a later pick succeeds); skipped candidates remain in the list and in JSON, and auto-downloaded candidates/entries carry `thumbnail` + `needs_visual_review: true`; successful downloads get real-frame contact sheets and `visual` evidence automatically (see "Visual evidence and review" below), pending a recorded review verdict. Auto mode also selects a high-confidence verified/archive candidate as a recorded fallback when every candidate for that angle was skipped only on resolution, or reports the remedy. Explicit `sa.py download URL` is not affected by these gates and remains unlimited by default; `--download-commentary` opts into commentary auto-download for event/news. `find --dry-run` runs the same planning path and returns `plan` (source, angle, title, URL, `projected_bytes`, `estimated_size_source`, pick reason/notes) plus `projected_total_bytes`/`projected_total_mb` without downloading media or writing files. For example a clean 4K `Rainy Night City Street` loop with angle `rain` matches via lemma canonicalisation and clears the generic floor, a 1920×1080 clip whose title claims 4K is penalised but eligible, and a `4K` clip whose metadata is 720p stays blocked by the misleading-claim gate. A DPH-style `0.589` candidate clears the generic `0.42` floor but fails an explicit `--min-confidence 0.60` or an entity/news query.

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
- **What is matched**: angle terms and their synonyms (e.g. `onboard`, `on-board`, `on board`, `helmet cam`, `cockpit`, `driver cam`, `pov`) against chapter titles and caption cues. For a plain subject search (no angle), the subject and its aliases are used. Subject mentions are checked separately. Generic chapter labels (`Introduction`, `Intro`, `Welcome`, `Conclusion`, `Outro`, `Recap`, and prefixed forms like `Introduction to moon landing`) and filler-only matches (`archive footage`) are ignored; chapter matches require substantive subject/event/angle terms. Matches are merged into short segments and reported as `deep.matches` with `source` (`chapter` or `transcript`), `start`, `end`, `text`, `terms` and `score`; a bounded scan of the first 200 caption cues / 30 chapters also records `low_value_flags` (first-person/opinion commentary wording) for event/news/history sources. The candidate's `confidence` and `score` are recomputed with the deep signals (chapter +0.30 < transcript +0.45; subject +0.40; commentary −0.8; and the hard-mismatch cap still applies). Candidates within an angle are re-sorted by the updated confidence.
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

## Visual evidence and review (real frames)

`scripts/visual.py` extracts actual decoded frames with ffmpeg/ffprobe, builds a contact sheet, measures objective pixel properties, fetches thumbnails when needed and records review verdicts. It is standard-library Python; ffmpeg/ffprobe are optional external tools.

### Commands

```bash
# Before downloading: real frames from a local file, direct URL or yt-dlp-supported URL
python3 skills/source-anything/scripts/sa.py preview "https://www.youtube.com/watch?v=ID" --out previews
python3 skills/source-anything/scripts/sa.py preview footage/clip.mp4 --out footage/clip --samples 6 --columns 3 --frame-width 320
python3 skills/source-anything/scripts/sa.py preview "URL" --out previews --start 10 --end 20 --thumbnail-only

# After downloading: automatic contact sheet -> open the JPEG with your image viewer -> record the verdict
python3 skills/source-anything/scripts/sa.py review footage/clip --file clip.mp4 \
  --verdict pass --matches "raw moonwalk, Apollo 11, 1969" --notes "6 frames checked; no watermark"
python3 skills/source-anything/scripts/sa.py review footage/clip --file clip.mp4 \
  --verdict reject --issues "wrong year (2024 kit), burned-in channel logo"
```

| Flag | Default | What it does |
|---|---|---|
| `preview --out DIR` | `previews` | Output directory; each target gets `previews/<slug>-<hash>/frame-01.jpg…`, `frame-02.jpg…` and `contact-sheet.jpg` (rows/columns in JSON). |
| `preview --samples N` | `6` | Frames per target (1–12). Local/direct files sample evenly across the range; URL previews download up to six spread-out segments, extract three candidate frames per segment and keep the best detail/entropy frame so one frame per surviving segment appears on the sheet. Each frame's timestamp/timecode is recorded. |
| `preview --columns N` | `3` | Contact-sheet grid columns (1–4). |
| `preview --frame-width PX` | `320` | Width of each extracted frame (160–960); height keeps aspect ratio. |
| `preview --start SECONDS` / `--end SECONDS` | full file | Sample only this interval. |
| `preview --thumbnail-only` | off | For URLs, fetch only the uploader thumbnail/poster and skip low-res preview segments; evidence is explicitly marked `thumbnail_only`. |
| `preview --no-install` | off | Do not auto-install yt-dlp if absent. |
| `review --file FILE` | single asset | Asset file name inside `sources.json` (required when the folder has multiple assets). The positional argument may be the output folder or the downloaded media file. |
| `review --verdict pass\|reject\|uncertain` | required | Visual verdict after actually inspecting the contact sheet. `pass` is refused for `thumbnail_only` uploader artwork and requires `--matches`. |
| `review --matches TEXT` | — | What the frames show (subject/person, kit/year, angle, etc.); required for `pass`. |
| `review --issues TEXT` | — | Visible problems (wrong entity/year/kit, watermark, blur/static, bars). Required (or `--notes`) for `reject`/`uncertain`. |
| `review --notes TEXT` | — | Additional review notes. |
| `review --reviewer NAME` | `agent` | Reviewer label stored with the verdict. |
| `--json` | off | Machine-readable output for either command. |
| `find` / `download --no-contact-sheet` | off | Skip automatic post-download contact sheets; explicit `preview` still works later. |

### Automatic evidence after downloads

When ffmpeg **and** ffprobe are on `PATH`, every successful `find --download`, `--download-open`, `--download-research` or `download` file gets a contact sheet under `<out>/previews/<slug>-<hash>/` before `sources.json`/`CREDITS.md` are written. Manifest entries gain:

| Field | Meaning |
|---|---|
| `visual.evidence_type` | `video_frames` (decoded frames from the video; remote previews use low-res preview segments), `image` (single still), `thumbnail_only` (uploader artwork only — not frames) or `unavailable` (ffmpeg/ffprobe missing or extraction failed). |
| `visual.frame_origin` | `local_download`, `local_file`, `remote_direct_url`, `remote_lowres_preview_clips`, `uploader_thumbnail` or `still_image`. |
| `visual.contact_sheet` / `frame_dir` / `frames` | Relative paths plus per-frame index, `timestamp`, `timecode` and `metrics` (per-frame brightness/contrast, `entropy`, `detail`, `laplacian_variance`, `signature_grid` + 8×8 `signature`, low-detail/severe-blank flags). Paths are relative to the manifest/output directory. |
| `visual.dropped_frames` | Frames removed from the sheet before tiling: `near_duplicate` (signature distance <=10.0) or `severe_blank` (dark/near-uniform or near-zero entropy), with original index/timecode and duplicate reference. At least one frame is always kept. |
| `visual.same_shot_pairs` | Kept frame pairs that still look like the same shot (signature distance <=18.0), with `left_index`/`right_index`, timecodes and `signature_distance`; a same-shot warning is added to `warnings`. Pairwise warnings do not drop frames. Distant pairs (>10 s apart) where both frames are low-information/blank are suppressed, so dark signatures do not masquerade as a repeated shot. |
| `visual.segment_frame_selection` | For multi-candidate preview segments: per-segment `source_index`/label, `candidate_frames` count, `selected_timecode` and selected `detail`/`entropy`. Each segment contributes its highest-quality candidate; other candidates are removed before sheet assembly. |
| `visual.segment_errors` / `targets[].segment_errors` | Failed preview segment downloads after the shifted-offset retry (also mirrored in `warnings`; legacy `preview_segment_errors` kept for compatibility). Empty when all segments succeeded or the target was a local/direct URL. |
| `visual.sheet_sha256` / `sheet_bytes` | Contact-sheet hash and size; `review` refuses a verdict if the sheet changed after extraction. |
| `visual.media` | Decoded width, height, duration, codecs, frame-rate and format from ffprobe. |
| `visual.mechanical` | Objective pixel checks from decoded raw frames: `frames_analyzed`, `mean_brightness`, `brightness_std`, `min/max_frame_brightness`, `dark_frame_ratio`, `mean_detail`, `mean_motion`, `static_frame_ratio`, `letterbox_pct`/`pillarbox_pct`, `warnings`. |
| `visual.warnings` | Combined mechanical + extraction/fallback + per-frame warnings (e.g. mostly black, low detail/possible blurred card, near-static, bars, dropped near-duplicate/blank frames, low-information frames kept, same-shot/similar frames, thumbnail-only, low-res preview segments, failed preview segments). |
| `visual.needs_visual_review` / `review` | Starts `true`/`null`; `sa.py review` records `verdict`, `reviewed_at`, `reviewer`, `sheet_sha256`, `frames_reviewed`, `matches`, `issues`, `notes`. `needs_visual_review` stays true unless the verdict is `pass`. |
| top-level `contact_sheet` | Convenience path copied from `visual.contact_sheet`. |

`CREDITS.md` shows the contact-sheet path plus "Visual review: pending" or the recorded verdict/matches/issues, and `find`/`download` Markdown prints the sheet path under each downloaded file. Images (`.jpg`, `.png`, `.webp`, …) get a single still "image" visual check instead of a multi-frame video sheet. If ffmpeg/ffprobe are absent or extraction fails, the entry records `visual.evidence_type: "unavailable"` with an error and keeps `needs_visual_review: true`; the download itself is never dropped.

### How frames are sampled

- Local files and direct URLs: timestamps are evenly distributed with half-step margins across the clip (or `--start`/`--end`), e.g. six frames at 0.25, 0.75, 1.25, 1.75, 2.25 and 2.75 s for a 3 s clip. Each frame is scaled to `--frame-width` and tiled into one JPEG with 8 px padding/margins.
- yt-dlp-supported URLs: `preview` probes metadata, then downloads up to six short best-available ≤480p preview segments (best video ≤480p MP4/fallback, at most ~1.6 s each) with window centres spread from **10% to 90%** of the requested range (one centred window when the range is very short). Each segment is extracted as **three candidate frames**; per-frame metrics pick the informative frame with the highest detail+entropy and keep only that one, so the sheet has one frame per surviving segment without repeated frames from the same shot. A segment download that fails is retried once at a **shifted offset** (`preview segment N failed transiently; retrying once at shifted offset ...s ...`); if the retry also fails, it is recorded in target/visual `segment_errors` (legacy `preview_segment_errors`) and warnings, and surviving segments still produce frames. If no segment yields media, the uploader-thumbnail fallback is used. Each frame records its original-video timestamp using the segment offset. Per-frame near-duplicate (signature distance <=10.0) and severe-blank drops then run on the selected segment frames; low-information kept frames warn, and similar/same-shot kept pairs are reported in `same_shot_pairs` (distance <=18.0), suppressing distant (>10 s) pairs where both frames are low-information.
- If preview segments or ffmpeg/ffprobe are unavailable but yt-dlp metadata has a thumbnail, `preview` saves the uploader thumbnail into a **separate** `previews/<slug>-thumbnail-<hash>/` directory as a single `thumbnail_only` frame and emits a prominent warning; it never overwrites a folder holding sampled video frames. Uploader thumbnails are often clickbait/edited artwork and are **never** presented as sampled video frames.
- A direct media URL without a known extension is tried through yt-dlp metadata; local paths must exist. Plain HTML pages that yt-dlp cannot resolve return a clear error — use `inspect`/`download` or pass the media URL.

### Mechanical pixel checks vs actual review

`visual.analyze_pixels` decodes up to 24 luminance frames at 96×54 with ffmpeg and computes:

- `dark_frame_ratio` — share of sampled frames with mean luma below 12; 0.8+ warns "mostly dark/black frames".
- `mean_detail` — mean horizontal+vertical luma edge energy; below 1.5 warns "very low pixel detail (possible blank, blurred or static card)".
- `mean_motion` / `static_frame_ratio` — mean consecutive-frame luma difference and share of transitions below 0.35; near-zero motion over 3+ frames warns "near-static frame sequence (possible freeze/static image)".
- `letterbox_pct` / `pillarbox_pct` — contiguous fully dark edge rows/columns across sampled frames; 8%+ warns about bars. An almost entirely black clip reports black, not fake bars.

These are objective warnings from pixels, not judgements of subject, quality or rights. **The agent or person must visually inspect the contact sheet** (entity/person, kit/sponsor/year, watermark/caption, crop/orientation, odd frames) and run `sa.py review`. On `pass` (requires `--matches` describing what was seen; refused for `thumbnail_only`), `needs_visual_review` becomes false and the verdict + sheet hash is recorded. On `reject`/`uncertain`, provide `--issues` or `--notes`; the entry remains flagged for attention. If a preview was generated with `sa.py preview` for a local file inside a folder with `sources.json`, the evidence is attached back to that asset so `review` can be run immediately.

### Limits of visual evidence

- No built-in semantic vision model. The CLI does not know "Lewis Hamilton", "Apollo 11" or "spoiled milk" from pixels; it extracts real frames, flags objective anomalies and stores the agent/person's verdict. Identity, era/kit and endorsement judgement is done by the viewer.
- No audio inspection, speech analysis or content moderation.
- URL previews sample short low-resolution preview segments; sharpness and resolution checks on the final download still come from ffprobe/decoded frames of the actual file. Low-res segments may hide fine text/watermarks; use frame-level review of the downloaded file for final quality.
- Mechanical checks use luminance at 96×54, so they can miss subtle blur/artifacts, watermarks, wrong logos or letterbox padding blended into a dark scene; they can also flag intentionally dark/static/letterboxed cinematic footage. Per-frame signature dedupe (threshold 10.0/255) can drop a genuinely similar but distinct cut, same-shot warnings (threshold 18.0/255) can flag legitimate slow pans or repeated framing, and severe-blank removal can drop a very dark scene; treat warnings/drops as prompts to inspect/download the actual file, not automatic verdicts. A preview range with very few distinct shots will still show repeated framing because only one frame is kept per spread segment, and the best-detail/entropy frame can still be a dark/blurred moment if every candidate in that segment is poor. Preview segment downloads can still fail after the shifted single retry (quota/403/network); `segment_errors`/warnings record that fewer segments were sampled and `segment_frame_selection` shows what was chosen.
- Contact sheets are local evidence files, not legal proof of ownership, identity or licence.

## Limits

- **Visual evidence is real frames + mechanical checks + viewer review, not a built-in vision model.** Metadata ranking still reads titles, channels, descriptions, durations, verified flags, chapter titles and captions; `visual.py` separately decodes frames, builds a contact sheet, measures objective pixel warnings and records a verdict only when an agent/person looks and calls `sa.py review`. Do not present an unreviewed sheet or `thumbnail_only` fallback as visually verified. The contact-sheet and source-page checks in [search-playbooks.md](search-playbooks.md) §8 still apply.
- **Still heuristic.** Weights, thresholds, aliases, demonyms, event-term groups, angle synonyms, sport markers, official-channel/news-agency/brand names and quality patterns are hand-tuned tables in `scripts/verify.py`, not a learned model. Niche nicknames, non-English titles, transliterations, rebrands and new competitions can be missed; add them to the tables and tests when you find a gap.
- **Titles lie.** Clickbait, mislabelled reuploads, recaps covering several years, or a title mentioning a team only in passing can still score well or poorly. A static “BLURRED TO AVOID COPYRIGHT ISSUES” card with an ordinary title cannot be detected from metadata alone; `--min-confidence` and title flags reduce risk, and frames still need checking. `year_unverified` and `women_required_missing` are soft because titles often omit context that descriptions or the footage itself confirm.
- **Resolution probing is expected metadata, not a decode.** The probe reports source height from yt-dlp metadata (cached per video id, bounded timeout/concurrency); a title can still claim 4K and deliver 720p (flagged `misleading_resolution`), an unknown resolution passes `--min-height` with a note, and download-time caps (`--max-height`) still decide the actual encoded file. `--min-height auto` detects archive/historical intent from years <= 1995, archive/footage wording, archive-institution names/sources and `--archive` (heuristic; explicit `--min-height P` always overrides), so authentic SD archive footage such as Library of Congress 1906 films or NASA 720p moonwalk reels is not rejected by a modern 1080p default. Budget projections are estimates; actual downloaded bytes are counted afterwards and `--total-mb 0` disables the find budget.
- **Caption coverage is uneven.** Many videos (especially short sports clips and trailers) have no chapters or subtitles; deep mode then reports `no_data` and does not change confidence. Automatic captions are noisy, English-only by default (`--sub-langs` can be widened through the helper but not the CLI), can mishear names, and are truncated at the size/cue caps. `deep_no_match` is neutral because an onboard lap or trailer can be correct without anyone saying "onboard".
- **Deep mode only checks finalists.** Candidates down the ranking are not checked; raising `--per-angle` checks more videos and takes longer. It only applies to YouTube ids.
- **Official/fan and content-type classification is approximate.** The verified flag is strong evidence; the official-channel list covers common leagues, teams, drivers, federations, brands and news outlets but not every broadcaster or team. Broadcasters are usually caught via the verified flag rather than `official_channel`; fan channels without obvious markers can pass as neutral. Content-type classification is heuristic: known agency/archive lists, channel-name commentary families, kids/edutainment tags/categories and first-person wording catch common cases but can miss new channels or non-English metadata. Event classification is heuristic: ambiguous single words can be treated as subjects, and explicit `--words` constraints remain hard.
- **Confidence is not licence, quality or permission.** A 0.97 official clip is still © its owner; a 0.5 fan clip may be the only footage of the moment. Signals are recorded to inform your choice; auto-download gates are selection preferences, never a licence-based gate or a restriction on explicit downloads. Licence signals live in [rights.md](rights.md).

## Tests

`tests/test_visual.py` covers frame/timestamp planning, contact-sheet assembly and relative paths, thumbnail-only warnings, partial/all extraction failures, multi-source preview offsets, mechanical pixel metrics/warnings (black, static, letterbox, detail/motion), stricter near-duplicate dropping (<=10), same-shot pair warnings (<=18) with distant low-information suppression, best-detail/entropy selection per preview segment, one-frame-per-segment remote sampling, shifted-offset preview-segment retry/failure handling and `segment_errors`, thumbnail download magic/type/size checks against a local loopback server, review verdict validation and sheet hash checks, automatic post-download manifest/CREDITS integration, preview/review CLI flows and remote preview fallback logic. `tests/test_verify.py` covers intent parsing (including entity/event/generic classification, soft event/date terms, demonyms and hard `--words`), pure scoring cases (correct entity vs wrong person, lookalike names and model numbers, wrong year/season, news/event calibration and verified news agencies, Kerch commentary vs FRANCE 24 authentic-source gates and `--download-commentary` override, Apollo Peekaboo Kidz vs Associated Press/NASA/AP Archive content classification and kids demotion, product/tech official brand channels, quality title flags and resolution/misleading-claim signals, wrong sport code, exclusions, gender, matchups, official vs fan uploads, shorts and compilations, angle synonyms and event term synonyms), dedupe by id and normalised title, generic chapter filtering and bounded deep commentary cues, neutral deep no-match/no-data behavior, probe metadata (resolution, categories, tags, channel, uploader_id, channel_is_verified) caching/failures, deep lookups against a fake `yt-dlp` script (manual/auto captions, missing chapters/subtitles, timeout, non-zero exits, caching, `--skip-download` flags) and mocked `find` integration including resolution/metadata re-ranking, commentary fall-through to agencies, auto-download gates/skip reporting with thumbnail + `needs_visual_review`, `--deep` re-ranking and Markdown/JSON output. Run everything with:

```bash
python3 -m unittest discover -s tests -v
```

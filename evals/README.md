# Source Anything evals

A small, stdlib-only measurement and regression layer for the Source Anything toolkit. It exists to answer two separate questions:

1. **Does the harness/scorer behave as expected on fixed data?** — offline fixture mode (default, no network, deterministic).
2. **How does the bundled `sa.py find` actually perform on real searches today?** — opt-in live mode (bounded, metadata-only, network).

It does **not** judge whether footage is legally reusable, visually good, or free to use. Source Anything records licence signals only; the user makes the licensing call. No copyrighted media, downloaded clips, thumbnails or real result URLs are stored in this directory.

## Files

| Path | Purpose |
|---|---|
| `evals/cases.jsonl` | 87 diverse eval cases, one JSON object per line. |
| `evals/fixtures/offline_results.json` | Hand-authored **mock** candidate results + observations for offline scoring (all URLs use `example.invalid`). |
| `scripts/run_evals.py` | Offline/live runner, scorers, local loopback fixture checks, JSON + Markdown reports. |
| `evals/report.md`, `evals/report.json` | Generated **offline fixture baseline** (deterministic, labelled with date/commit). |
| `evals/live-report.md`, `evals/live-report.json` | Generated **live baseline** from a bounded real run (date/commit, network-dependent). |
| `scripts/check_docs.py`, `tests/test_docs_consistency.py` | Docs/CLI drift guardrails (links, versions, frontmatter, flags, gatekeeping phrases). |
| `tests/test_evals.py` | Unit/integration tests for the dataset, scorer, runner, live command construction and local fixtures. |

## Quick start

```bash
# Offline fixture mode (default; no network) -> evals/report.md + evals/report.json
python3 scripts/run_evals.py

# Offline + local loopback CLI checks for embedded/direct/section downloads
python3 scripts/run_evals.py --check-fixtures --out /tmp/eval-report.md --json-out /tmp/eval-report.json

# Bounded live run (opt-in; metadata only, no downloads)
python3 scripts/run_evals.py --mode live --limit 8 --timeout 120 --rate-limit 2 \
  --out /tmp/live-report.md --json-out /tmp/live-report.json

# Docs consistency and CLI --help flag coverage
python3 scripts/check_docs.py

# Unit tests (offline)
python3 -m unittest discover -s tests -v
```

Useful runner flags: `--ids id1,id2` (explicit live cases), `--yt-dlp /path/to/yt-dlp` (sets `YT_DLP` for child `sa.py` calls), `--per-angle`, `--open-limit`, `--live-sources`, `--scorer`, `--fail-under-top3-usable`, `--max-wrong-entity-rate`, `--fail-under-behavior-pass`, `--fail-under-research-guard`, `--fail-under-license-order`, `--fail-under-quality-pass`, `--fail-under-confidence-gate`.

## Dataset

`evals/cases.jsonl` has **87 cases** (79 need live sources; 8 are local-fixture behaviour cases):

| Category | Cases | Category | Cases |
|---|---|---|---|
| `multi-angle` (packs, custom angles, "best shots"/"top moments") | 3 | `launches` (keynotes, launch events) | 5 |
| `motorsport` (F1, MotoGP, WRC) | 4 | `archives` (Prelinger, NASA, 1928/1966/1906/LOC 640x480) | 6 |
| `cricket` | 4 | `people` | 4 |
| `football` (association football) | 4 | `products` | 4 |
| `american-football` | 4 | `places` | 5 |
| `rugby` (union + league) | 4 | `non-english` (Spanish/Japanese/Hindi/French/Portuguese) | 6 |
| `basketball` | 3 | `no-result` (fictional/impossible queries) | 4 |
| `niche-sport` (kabaddi, snooker, surfing, volleyball, PWHL, Gaelic football) | 6 | `embedded-pages` / `downloads` (local fixtures) | 5 / 3 |
| `research-guard` (news/generic research mis-resolution + off-topic homepage media) | 3 | `open-licensing` (licence/quality-aware open ordering) | 3 |
| `quality-filter` (low-resolution/blur-card/explainer/commentary/kids/archive/b-roll guards) | 5 | `confidence-gate` (confidence calibration/auto-download gating) | 2 |

Behaviours: `find_plain` 62, `find_grouped` 4, `find_best_shots_auto` 2, `find_open_only` 7, `no_result_graceful` 4, `embedded_static` 2, `embedded_js` 1, `embedded_iframe` 1, `embedded_empty` 1, `direct_download` 1, `section_download` 1, `section_missing_tools` 1.

### Case schema

| Field | Meaning |
|---|---|
| `id` | Unique slug. |
| `category` | One of the categories above. |
| `request` | Realistic user ask. |
| `subject` | Search subject passed to `sa.py find` (or `fixture:...` label for local behaviour cases). |
| `expected_entity` | The exact entity/edition/artifact expected. In the default scorer, the exact phrase protects legitimate head-to-head titles from a forbidden-term veto. |
| `aliases` | Accepted entity indicators (case/accent/punctuation-insensitive; ASCII word boundaries so `men's` does not match inside `women's`, CJK substrings still match). |
| `forbidden_terms` | Wrong-entity / wrong-code / wrong-edition indicators. |
| `expected_sources` | Source kinds expected to be useful or queried (`youtube`, `wikimedia`, `openverse`, `archive`, `nasa`, `embedded-page`, `direct-url`, `yt-dlp`). |
| `expected_behavior` | Behaviour enum (see above): find shape, no-result, embedded extraction, direct/section download. |
| `live_needed` | `true` when a meaningful check requires live upstream sources; `false` for local-fixture behaviour cases. |
| `query_flags` | Extra CLI flags for live `find` (for example `["--pack", "motorsport"]`, `["--angles", "wicket,celebration,crowd"]`, `["--kind", "image", "--sources", "wikimedia,openverse"]`). |
| `expected_subject`, `expected_pack`, `expected_angles` | Structural expectations the CLI JSON must report (for example best-shots trimming to `Lewis Hamilton` + `generic` pack). |
| `live_default` | Included in the bounded default live subset (10 cases spanning categories; unchanged at 10 — the new guard cases are opt-in via `--ids`; override the subset with `--ids`). |
| `live_sources` | Optional override for `--sources` in live runs; open-only cases set their own `--sources` in `query_flags`. |
| `local_fixture`, `expected_observed` | For local behaviour cases: loopback fixture name and the observed keys/values the CLI must produce. |
| `research_guard` | Offline/harness guard for research cases: `forbidden_terms` (rejected in entity/description/candidate text), `require_subject_terms` (expected subject terms), `forbid_entity_resolution: true` for generic queries, `forbid_homepage_media: true` to reject off-topic non-official homepage candidates. |
| `licence_ordering` | Licence-aware open ordering expectation: `expected_top` (`"known"` = open or CC-BY, `"open"` = CC0/PD/PDM/public-domain only) and `forbid_unknown_above_known` semantics. |
| `min_height`, `quality_forbidden_terms`, `require_top_quality` | Resolution/quality gate: candidate `height`/`width`/`resolution`/`formats` is compared with `min_height`; title+snippet are checked against quality-forbidden terms (e.g. `blurred`, `explainer`, `commentary`); `require_top_quality: true` makes the top pick's quality part of the behaviour check. |
| `min_confidence`, `auto_download_expectation` | Confidence calibration/auto-download gate: the harness computes the first candidate that is usable, not wrong-entity, quality-ok and at/above `min_confidence`; `"allow"` expects one to be selected, `"block"` expects none. |

New guard-case fixtures carry candidate metadata (`height`/`resolution`, `confidence`, `license`, `license_spdx`, `license_scope`, `license_confidence`, `license_source`) and research observations (`observed.research_entity`, `observed.research_candidates`) so the harness can exercise the failure modes without network calls or media. Offline fixtures are still hand-authored mocks and do not prove live quality.

### Adding a case

1. Append one JSON line to `evals/cases.jsonl` with every required field: `id, category, request, subject, expected_entity, aliases, forbidden_terms, expected_sources, expected_behavior, live_needed` (plus `query_flags`, `expected_subject`, `expected_pack`, `expected_angles` for find cases).
2. Use exact entity names and a few narrow aliases. Prefer specific forbidden terms (wrong athlete, wrong sport code, wrong edition/team, wrong brand); remember a forbidden term only flags a candidate when the exact `expected_entity` phrase is absent, so head-to-head titles such as "A vs B" still pass when the expected entity appears verbatim.
3. For no-result cases use `expected_behavior: "no_result_graceful"` with fictional or impossible subjects and forbidden terms for the real things search engines might return instead.
4. Add a matching mock result to `evals/fixtures/offline_results.json` under `results.<id>` with `status`, `exit_code`, `latency_ms: null`, `candidates`, `errors`, `observed` (`subject`, `pack`, `angle_names`, `sources`, plus `research_entity`/`research_candidates` for research cases). Mock candidates may be realistic text, but URLs must stay on `example.invalid` and no media belongs in the repo. Keep failure examples intentional (a wrong-entity hit, an empty miss, a source error, a noisy no-result) so metrics exercise every bucket. Guard cases should set the relevant case field (`research_guard`, `licence_ordering`, `min_height`/`quality_forbidden_terms`/`require_top_quality`, `min_confidence`/`auto_download_expectation`) and candidate metadata.
5. For a local CLI behaviour case use `expected_behavior` in the embedded/download set, add `local_fixture` from `FIXTURE_CHECK_IDS` in `scripts/run_evals.py`, supply `expected_observed`, and mirror it in the offline fixture.
6. Run `python3 scripts/run_evals.py --check-fixtures` and `python3 -m unittest tests.test_evals -v`; update the labelled baselines with a real run rather than hand-editing numbers.

## Scorer

The default scorer (`heuristic-keyword-v1`) is deliberately small:

- A candidate is **wrong_entity** if a `forbidden_terms` entry appears and the exact `expected_entity` phrase does not appear.
- A candidate is **usable** if an alias appears and it is not wrong_entity.
- Text scored is `title + snippet` only (channel names and URLs are not scored).
- Matching normalises case, diacritics (NFKD, combining marks stripped), curly quotes/dashes and whitespace, and uses ASCII alphanumeric word boundaries around terms.

This is a fast keyword heuristic, not an LLM judge: it cannot tell whether the frame shows the right kit, season, venue or quality, and broad aliases can produce false positives. On top of the keyword verdict, the harness evaluates optional case guards from fixture/candidate metadata: research entity/candidate relevance (`research_guard`), licence-class ordering (`licence_ordering`), resolution/content quality (`min_height`, `quality_forbidden_terms`, `require_top_quality`) and confidence/auto-download gating (`min_confidence`, `auto_download_expectation`). These guards are metadata checks, not visual verification. The scorer itself is pluggable:

```bash
python3 scripts/run_evals.py --scorer /path/to/my_scorer.py
python3 scripts/run_evals.py --scorer /path/to/my_scorer.py:score_candidate
```

```python
# my_scorer.py — return a dict or a bool (bool = usable, wrong_entity False)
def score_candidate(case, candidate):
    text = (candidate.get("title") or "").lower()
    if "clickbait" in text:
        return {"usable": False, "wrong_entity": False, "reason": "clickbait"}
    return {"usable": True, "wrong_entity": False, "reason": "plugin heuristic"}
```

## Offline fixture mode

Offline mode never touches the network. It loads mock candidate lists from `evals/fixtures/offline_results.json`, applies the scorer to the first three candidates, and checks the structural/behaviour expectations. It fails fast (exit 2) if a case has no fixture, so the dataset and fixtures cannot drift silently.

The fixtures intentionally include failures so the report exercises each bucket: wrong-entity confusions (Lewis Capaldi, Linda Lovelace, rugby-league Ireland, MLB instead of Koshien, a real Cricket World Cup for the Martian query, ...), an empty search miss with a mock archive 503 (`archive-1928-amsterdam-olympics`), a miss with only wrong places (`place-hawa-mahal-jaipur`), a news research query mis-resolved to Hapoel Tel Aviv F.C. (`research-news-tel-aviv-protests-2026`), and an unknown-licence Archive reupload ranked above Wikimedia PD/CC films (`open-license-order-sf-1906-earthquake`). The quality and confidence-gate fixtures record clean guards (top pick 1080p/not blurred, low-confidence commentary blocked, verified news clip allowed), while unit tests in `tests/test_evals.py` feed bad low-resolution, blur-card, bad-licence-order, mis-resolution and confidence-gate cases to prove the harness catches them. **The offline baseline is a harness/scorer regression baseline, not a measurement of real retrieval quality.**

## Live mode (opt-in)

Live mode runs the real bundled CLI:

```bash
python3 scripts/run_evals.py --mode live --yt-dlp /path/to/yt-dlp --limit 10 \
  --timeout 120 --per-angle 2 --open-limit 3 --rate-limit 1.5 --check-fixtures \
  --out evals/live-report.md --json-out evals/live-report.json
```

- Calls `sa.py find <subject> ... --no-install --json` only — **no `--download` / `--download-open`**, so no media is fetched.
- Without `--ids`, runs the first `--limit` (default 10) cases flagged `live_default`; use `--ids` to pick others. The 10-case default live subset is unchanged; the new `research-guard` (e.g. `research-news-tel-aviv-protests-2026`), `open-licensing`, `quality-filter` and `confidence-gate` cases are opt-in via `--ids` so the bounded default stays small. For live guard cases the CLI JSON must expose the relevant candidate metadata (height/resolution, confidence, licence signals, research entity/candidates); offline fixtures supply it directly.
- Injects `--per-angle 2`, `--open-limit 3`, `--sources youtube,wikimedia,archive` unless the case sets its own flags (open-only cases keep their `--sources`).
- Each command has a hard timeout (`--timeout`, default 120s; process group killed on POSIX), a sleep between cases (`--rate-limit`), and `SOURCE_ANYTHING_NO_INSTALL=1` so nothing is auto-installed. `--yt-dlp` sets `YT_DLP` for the child process; otherwise `YT_DLP`/`PATH` are used as-is.
- `--check-fixtures` also runs the local loopback fixture checks (see below) and adds those 8 behaviour cases to the live report.

Top-3 candidate order for grouped searches interleaves shot-angle groups round-robin (rank 1 from each angle, then rank 2, ...), followed by open-source results in API order, so a multi-angle top-3 is not dominated by one angle.

## Local fixture checks (`--check-fixtures`)

A loopback `127.0.0.1` HTTP server (no external network) serves a static HTML page with `<video><source>` + CC licence link, a JS-player-config page, a YouTube iframe page, an empty page, a page with a visible Rights & Access statement and a tiny fake MP4 header. The runner then executes the real `sa.py` CLI with yt-dlp disabled via a non-existent `YT_DLP` override:

- `inspect --json` on the static/JS/iframe/empty/rights pages;
- `download ... --embedded --limit 1` on the static page and on the rights-statement page (checks licence/rights detection, page-level scope/rights basis, `embedded-direct` method, `sources.json`, `CREDITS.md`);
- `download <direct mp4>` (checks `direct` method, rights note and manifest disclaimer);
- `download <mp4> --section 00:04:25-00:04:43` with a fake yt-dlp (POSIX only, needs `ffmpeg` on `PATH`) to verify `--download-sections *00:04:25-00:04:43` is forwarded and the section is recorded in `sources.json`;
- the same section request with yt-dlp unavailable, verifying a clean exit 1 error and no leftover files.

Offline mode uses the supplied mock observations for these cases unless `--check-fixtures` is passed. Live mode only evaluates them when `--check-fixtures` is passed. On Windows the fake-yt-dlp section check is skipped (and is excluded from denominators).

## Metrics

All rates are over evaluated, non-skipped cases. Precision is 4 decimal places in JSON, one decimal place as a percentage in Markdown.

| Metric | Definition |
|---|---|
| **Top-3 usable rate** | Of find cases (`find_plain`, `find_grouped`, `find_best_shots_auto`, `find_open_only`), the share with at least one usable candidate among the top 3. Errored/timed-out cases stay in the denominator and count as not usable. |
| **Wrong-entity rate** | Of find + no-result cases, the share with at least one wrong-entity candidate among the top 3. Reported as `wrong_entity_cases / wrong_entity_denominator` in JSON. |
| **No-result / graceful-failure rate** | Of `no_result_graceful` cases, the share that exit 0, produce valid JSON, and have neither a usable nor a wrong-entity candidate in the top 3. (Noise that matches neither alias nor forbidden term does not fail the case, but wrong entities do.) |
| **Research guard pass rate** | Of cases with `research_guard`, the share whose resolved research entity matches the subject and avoids forbidden terms and whose downloadable research candidates are on-subject, not forbidden and not an off-topic non-official homepage lead. |
| **Licence-order pass rate** | Of cases with `licence_ordering`, the share where the top candidate has the expected licence class (`open` or `known` = open/CC-BY) and no unknown/platform candidate outranks a known open/CC candidate. |
| **Quality gate pass rate** | Of cases with `require_top_quality`, the share whose top pick is not below `min_height` and not matched by a `quality_forbidden_terms` term (and is not a wrong entity). `quality_bad_top3_candidates` also counts low-quality candidates across all evaluated cases. |
| **Confidence gate pass rate** | Of cases with `auto_download_expectation`, the share where the simulated gate (usable, not wrong-entity, quality-ok, confidence >= `min_confidence`) is non-empty for `allow` and empty for `block`. |
| **Behaviour pass rate** | Of evaluated cases, the share that match expected CLI behaviour: subject trimming, pack/angle names, exit 0 for find; embedded candidate kinds/URL paths/licence link; download method/provenance; clean failure with no leftovers for missing tools; plus any research/licence/quality/confidence guard failures. |
| **Source error count** | Sum of CLI-reported error entries across evaluated cases (plus runner timeout/crash entries), and the number of cases with at least one. No-result cases can be graceful while still reporting an upstream error. |
| **Latency** | Wall-clock milliseconds per evaluated case: count, mean, median, p95, max. Unavailable (`null`) in offline fixture-only mode. |
| **Cases evaluated / skipped / errored** | Skipped cases are excluded from denominators; errored cases are counted in metrics unless skipped. |

`--fail-under-top3-usable`, `--max-wrong-entity-rate`, `--fail-under-behavior-pass`, `--fail-under-research-guard`, `--fail-under-license-order`, `--fail-under-quality-pass` and `--fail-under-confidence-gate` turn a run into a threshold gate (exit 1 on failure); CI uses the first three on offline mode only.

## Baselines

Baselines are generated by `scripts/run_evals.py` and labelled with UTC date, code commit and dirty/clean state in the report header. The dirty/clean check ignores changes to the generated report files themselves, so regenerating a baseline on a clean code commit still reads clean. Do not hand-edit numbers; re-run after changing cases, fixtures, scoring or live behaviour. `evals/report.*` is the offline fixture regression baseline; `evals/live-report.*` is a dated live weather report.

### Offline fixture baseline

- **Command:** `python3 scripts/run_evals.py --out evals/report.md --json-out evals/report.json`
- **Date / commit / harness:** see the header of [`report.md`](report.md) — generated 2026-12-22 16:04 UTC at code commit `dddac46` (clean; generated report outputs are excluded from the dirty check), Python 3.14.10, Linux x86_64, dataset sha256 `08d8099be40b…`.
- **Nature:** hand-authored mock candidates — harness/scorer regression only, **not** live retrieval quality.
- **Metrics for the 87-case dataset:**

| Metric | Result |
|---|---|
| Top-3 usable rate | 96.0% (72/75) |
| Wrong-entity rate (top 3) | 12.7% (10/79) |
| No-result / graceful-failure rate | 75.0% (3/4) |
| Research guard pass rate | 66.7% (2/3) — Tel Aviv fixture intentionally mis-resolves to Hapoel |
| Licence-order pass rate | 66.7% (2/3) — the legacy SF 1906 fixture intentionally ranks unknown-licence Archive above Wikimedia PD/CC; the new resolution fixture keeps the 1080p PD original top |
| Quality gate pass rate | 100.0% (8/8) |
| Confidence gate pass rate | 100.0% (3/3) |
| Behaviour pass rate | 96.5% (84/87) |
| Source error count | 1 across 1 case |
| Latency | mean 283.2 ms · median 234.5 ms · p95/max 480.6 ms (8 local-loopback fixture cases) |

### Live baseline

- **Command:** `python3 scripts/run_evals.py --mode live --yt-dlp /tmp/yt-dlp --limit 10 --timeout 120 --per-angle 2 --open-limit 3 --rate-limit 1.5 --out evals/live-report.md --json-out evals/live-report.json`
- **Date / commit / subset / tool versions:** see the header and `live_commands` in [`live-report.json`](live-report.json) — generated 2026-12-21 21:40 UTC at code commit `bf0873b` (clean), Python 3.14.10, yt-dlp 2026.12.12, the 10 `live_default` cases, metadata only, no downloads. The default subset stays 10 cases; new guard cases are opt-in via `--ids`.
- **Nature:** real searches on that date. Results drift daily and with rate limits; this is a small, single sample.

| Metric | Result (this live run) |
|---|---|
| Top-3 usable rate | 100.0% (9/9) |
| Wrong-entity rate (top 3) | 10.0% (1/10) |
| No-result / graceful-failure rate | 0.0% (0/1) |
| Behaviour pass rate | 90.0% (9/10) |
| Source error count | 1 across 1 case (Openverse HTTP 429) |
| Latency (ms) | mean 14417.6 · median 15136.0 · p95 26422.2 · max 26422.2 (n=10) |

What failed in this run: `noresult-martian-cricket-world-cup` returned a real ICC Cricket World Cup 2015 highlight (Australia vs India semi-final), so it counted as the only wrong-entity hit and the no-result case and its behaviour check were not clean. All nine find cases had a usable candidate in the top 3; `people-ada-lovelace-image` reported an Openverse HTTP 429 but returned usable Wikimedia results.

**Run-to-run drift is real.** Across five runs of the same 10-case subset on 2026-12-21: three pre-merge runs measured top-3 usable 9/9, 9/9 and 8/9; wrong-entity 2/10, 1/10 and 2/10; graceful no-result 0/1, 1/1 and 0/1; source errors 5, 2 and 1; mean latency 7.7s, 5.7s and 6.4s. The two merged-build runs measured top-3 9/9 both times, wrong-entity 1/10 both times, a 0/1 graceful no-result both times, mean latency 14.6s and 14.4s, and one Openverse 429 each. The fictional no-result query still pulled a real ICC 2015 highlight. Treat live numbers as a weather report and re-run rather than assuming fixed values.

## Interpreting results

- **Offline numbers are not quality claims.** They verify that the scorer catches alias matches, forbidden-term vetoes, head-to-head exceptions, no-result noise, source errors, research mis-resolution/homepage guards, licence-aware ordering, low-resolution/blur-card filtering, confidence-gating and behaviour regressions in a deterministic way.
- **Live numbers are a weather report.** A small, dated, rate-limited sample can move 10+ points between runs because of YouTube ranking, upstream API errors or throttling. Compare runs with the same commit, subset and flags; read the wrong-entity and miss lists, not just the headline rate.
- **Wrong-entity rate matters more than raw recall for sourcing.** A usable-looking hit for the wrong edition, code or person is a failed shot; the case files list forbidden terms for exactly this reason.
- **No-result queries are hard.** Search engines rarely return empty; a nonexistent subject often returns adjacent real events. A low graceful rate means the CLI/agent must filter noise rather than trusting non-empty output.
- **Behaviour checks are structural.** They confirm flags, JSON shape, extraction of embedded media, provenance writing and clean failures, plus the optional metadata guards; they are not a substitute for reviewing real downloads.
- **Heuristic limits.** The keyword scorer reads titles/snippets only and has no vision or frame check. Guard checks read fixture/candidate metadata (resolution/height, confidence, licence class, research entity/candidate fields) and are mocked offline; they do not visually detect a blur card or judge whether a live clip is usable. Real-frame visual verification (`sa.py preview`/`review`, automatic contact sheets, mechanical pixel checks) and open-web discovery (`sa.py discover`, provider fan-out, bounded crawl/extraction) are exercised by unit/integration tests and dated live runs, not by this metadata-only offline scorer. Use contact sheets and human/agent review for real picks.

## CI

- `.github/workflows/ci.yml`: Ubuntu 24.04 / macOS / Windows × Python 3.9 / 3.12 / 3.14 — offline unit tests, `py_compile` on all scripts, `scripts/check_docs.py`, and offline evals with `--check-fixtures` + thresholds. No network calls in CI jobs; only loopback `127.0.0.1` fixture traffic. Windows skips the 35 POSIX-shebang fake-tool unit tests and the fake-tool section fixture; its offline eval still passes with 83/86 behaviour (the two intentional guard failures and the no-result fixture failure remain).
- `.github/workflows/live-evals.yml`: manual dispatch or weekly cron, no secrets, installs yt-dlp, runs the bounded live eval with `--check-fixtures`, uploads `evals/live-report.*` as artifacts. It does not commit results back.
- `tests/test_docs_consistency.py` also runs all docs checks, so drift fails unit tests as well as the explicit `check_docs.py` step.

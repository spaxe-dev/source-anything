# Source Anything evals report - offline fixture baseline

- **Mode:** Offline fixture mode: candidates are hand-authored mock results for scorer/harness regression; they are NOT a measurement of live retrieval quality.
- **Generated (UTC):** 2026-12-21T18:43:50Z
- **Code commit:** `5d20f93` (dirty working tree)
- **Environment:** Python 3.14.10 on Linux 7.3.8-arch1-1 (x86_64)
- **Dataset:** 72 cases in `evals/cases.jsonl` (sha256 `1d60e642e0d7`)
- **Scorer:** `heuristic-keyword-v1`
- **Fixture note:** Hand-authored mock/simulated candidate results for offline scorer regression. These are NOT live measurements and do NOT represent real retrieval quality; all URLs use example.invalid and no media is included.

## Headline metrics

| Metric | Value | Definition |
|---|---|---|
| Top-3 usable rate | 96.7% (59/61) | Find cases with at least one usable candidate in the top 3 |
| Wrong-entity rate (top 3) | 13.9% (9/65) | Find + no-result cases with any forbidden wrong-entity candidate in the top 3 |
| No-result / graceful-failure rate | 75.0% (3/4) | No-result cases that exit 0 with no usable and no wrong-entity candidate in the top 3 |
| Behaviour pass rate | 98.6% (71/72) | Evaluated cases matching expected CLI behaviour (pack/angles/sources, embedded extraction, download provenance) |
| Source error count | 1 across 1 case(s) | Sum of CLI-reported error entries (plus runner timeouts/crashes); not averaged |
| Latency (ms) | n/a | Offline fixture mode carries no timing; live mode measures wall-clock per case |
| Evaluated / skipped / errored | 72 / 0 / 0 of 72 cases | Skipped cases are excluded from rate denominators |

## By category

| Category | Evaluated | Top-3 usable (find) | Wrong-entity cases | No-result graceful | Behaviour pass |
|---|---|---|---|---|---|
| american-football | 4 | 4/4 | 0 | n/a | 4/4 |
| archives | 5 | 4/5 | 0 | n/a | 5/5 |
| basketball | 3 | 3/3 | 0 | n/a | 3/3 |
| cricket | 4 | 4/4 | 1 | n/a | 4/4 |
| downloads | 3 | n/a | 0 | n/a | 3/3 |
| embedded-pages | 4 | n/a | 0 | n/a | 4/4 |
| football | 4 | 4/4 | 1 | n/a | 4/4 |
| launches | 5 | 5/5 | 0 | n/a | 5/5 |
| motorsport | 4 | 4/4 | 0 | n/a | 4/4 |
| multi-angle | 3 | 3/3 | 1 | n/a | 3/3 |
| niche-sport | 6 | 6/6 | 0 | n/a | 6/6 |
| no-result | 4 | n/a | 1 | 3/4 | 3/4 |
| non-english | 6 | 6/6 | 2 | n/a | 6/6 |
| people | 4 | 4/4 | 1 | n/a | 4/4 |
| places | 5 | 4/5 | 1 | n/a | 5/5 |
| products | 4 | 4/4 | 0 | n/a | 4/4 |
| rugby | 4 | 4/4 | 1 | n/a | 4/4 |

## Wrong-entity hits in top 3

- `multiangle-hamilton-best-shots`: Lewis Capaldi - Someone You Loved (Live at Glastonbury)
- `cricket-stadium-crowd-image`: Baseball stadium crowd at night.jpg
- `football-messi-2022-world-cup-final`: Cristiano Ronaldo Al Nassr Goals 2024
- `rugby-ireland-six-nations-2024`: Ireland vs France rugby league test highlights 2024
- `people-ada-lovelace-image`: Linda Lovelace movie poster
- `place-hawa-mahal-jaipur`: Taj Mahal Agra sunrise tour 4K; Udaipur City Palace.jpg; Delhi street food morning
- `nonenglish-boca-river-superclasico`: Real Madrid vs Barcelona | El Clasico 2024 Highlights
- `nonenglish-koshien-2024-japanese`: MLB 2024 開幕戦 ハイライト
- `noresult-martian-cricket-world-cup`: ICC Cricket World Cup 2023 Final Highlights

## Find cases without a usable top-3 candidate

- `archive-1928-amsterdam-olympics` (ok): 0 usable of 0 candidates
- `place-hawa-mahal-jaipur` (ok): 0 usable of 3 candidates

## No-result cases

- `noresult-martian-cricket-world-cup`: not clean (status ok, usable top-3 0, wrong-entity top-3 1)
- `noresult-westeros-premier-league`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)
- `noresult-underwater-badminton-1823`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)
- `noresult-jupiter-lacrosse-2025`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)

## Behaviour failures

- `noresult-martian-cricket-world-cup` (no_result_graceful): no-result query not clean: status=ok usable_top3=0 wrong_entity_top3=1

## Source errors

- `archive-1928-amsterdam-olympics` [open:archive/video]: HTTP 503 from archive.org (mock upstream error)

## How to read this

- These numbers score fixed, hand-authored mock candidates. They show that the harness and scorer behave as expected and give a deterministic regression baseline; they say nothing about live search quality.
- A wrong-entity hit needs a forbidden term without the exact expected entity; an unusable miss has no accepted alias in the top 3.
- Source Anything records licence signals only. Nothing here grants a licence or measures whether a clip is legally reusable.

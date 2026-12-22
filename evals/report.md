# Source Anything evals report - offline fixture baseline

- **Mode:** Offline fixture mode: candidates are hand-authored mock results for scorer/harness regression; they are NOT a measurement of live retrieval quality. Local-loopback CLI fixture checks replaced the supplied observations for the 8 behaviour cases.
- **Generated (UTC):** 2026-12-22T16:04:09Z
- **Code commit:** `dddac46` (clean)
- **Environment:** Python 3.14.10 on Linux 7.3.8-arch1-1 (x86_64)
- **Dataset:** 87 cases in `evals/cases.jsonl` (sha256 `08d8099be40b`)
- **Scorer:** `heuristic-keyword-v1`
- **Fixture note:** Hand-authored mock/simulated candidate results for offline scorer regression. These are NOT live measurements and do NOT represent real retrieval quality; all URLs use example.invalid and no media is included. Local-loopback CLI checks replaced the supplied observations for the behaviour cases.

## Headline metrics

| Metric | Value | Definition |
|---|---|---|
| Top-3 usable rate | 96.0% (72/75) | Find cases with at least one usable candidate in the top 3 |
| Wrong-entity rate (top 3) | 12.7% (10/79) | Find + no-result cases with any forbidden wrong-entity candidate in the top 3 |
| No-result / graceful-failure rate | 75.0% (3/4) | No-result cases that exit 0 with no usable and no wrong-entity candidate in the top 3 |
| Research guard pass rate | 66.7% (2/3) | Research cases whose resolved entity and downloadable research candidates match the subject and avoid forbidden wrong entities |
| Licence-order pass rate | 66.7% (2/3) | Open-licence ordering cases where an open/CC candidate outranks unknown/platform candidates and sits on top |
| Quality gate pass rate | 100.0% (8/8) | Quality-constrained cases whose top pick is not below min_height or matched by a quality-forbidden term |
| Confidence gate pass rate | 100.0% (3/3) | Auto-download gate cases where the simulated gate allows/blocks as expected at min_confidence |
| Behaviour pass rate | 96.5% (84/87) | Evaluated cases matching expected CLI behaviour (pack/angles/sources, embedded extraction, download provenance) plus research/licence/quality/confidence guards |
| Source error count | 1 across 1 case(s) | Sum of CLI-reported error entries (plus runner timeouts/crashes); not averaged |
| Latency (ms) | mean 283.2 · median 234.5 · p95 480.6 · max 480.6 | Wall-clock per evaluated case (n=8) |
| Evaluated / skipped / errored | 87 / 0 / 0 of 87 cases | Skipped cases are excluded from rate denominators |

## By category

| Category | Evaluated | Top-3 usable (find) | Wrong-entity cases | No-result graceful | Behaviour pass |
|---|---|---|---|---|---|
| american-football | 4 | 4/4 | 0 | n/a | 4/4 |
| archives | 6 | 5/6 | 0 | n/a | 6/6 |
| basketball | 3 | 3/3 | 0 | n/a | 3/3 |
| confidence-gate | 2 | 2/2 | 0 | n/a | 2/2 |
| cricket | 4 | 4/4 | 1 | n/a | 4/4 |
| downloads | 3 | n/a | 0 | n/a | 3/3 |
| embedded-pages | 5 | n/a | 0 | n/a | 5/5 |
| football | 4 | 4/4 | 1 | n/a | 4/4 |
| launches | 5 | 5/5 | 0 | n/a | 5/5 |
| motorsport | 4 | 4/4 | 0 | n/a | 4/4 |
| multi-angle | 3 | 3/3 | 1 | n/a | 3/3 |
| niche-sport | 6 | 6/6 | 0 | n/a | 6/6 |
| no-result | 4 | n/a | 1 | 3/4 | 3/4 |
| non-english | 6 | 6/6 | 2 | n/a | 6/6 |
| open-licensing | 3 | 3/3 | 0 | n/a | 2/3 |
| people | 4 | 4/4 | 1 | n/a | 4/4 |
| places | 5 | 4/5 | 1 | n/a | 5/5 |
| products | 4 | 4/4 | 0 | n/a | 4/4 |
| quality-filter | 5 | 5/5 | 0 | n/a | 5/5 |
| research-guard | 3 | 2/3 | 1 | n/a | 2/3 |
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
- `research-news-tel-aviv-protests-2026`: ושתזיע החולצה האדומה! Hapoel Tel Aviv players volunteer at farm; Hapoel Tel Aviv F.C. | Club history and community projects; Hapoel Tel Aviv training session December 2026

## Find cases without a usable top-3 candidate

- `archive-1928-amsterdam-olympics` (ok): 0 usable of 0 candidates
- `place-hawa-mahal-jaipur` (ok): 0 usable of 3 candidates
- `research-news-tel-aviv-protests-2026` (ok): research guard: research entity matched forbidden term 'Hapoel': Hapoel Tel Aviv F.C.

## No-result cases

- `noresult-martian-cricket-world-cup`: not clean (status ok, usable top-3 0, wrong-entity top-3 1)
- `noresult-westeros-premier-league`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)
- `noresult-underwater-badminton-1823`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)
- `noresult-jupiter-lacrosse-2025`: graceful (status ok, usable top-3 0, wrong-entity top-3 0)

## Behaviour failures

- `noresult-martian-cricket-world-cup` (no_result_graceful): no-result query not clean: status=ok usable_top3=0 wrong_entity_top3=1
- `research-news-tel-aviv-protests-2026` (find_plain): research guard: research entity matched forbidden term 'Hapoel': Hapoel Tel Aviv F.C.
- `open-license-order-sf-1906-earthquake` (find_open_only): licence ordering: top candidate licence class 'unknown' does not satisfy expected_top='known'

## Source errors

- `archive-1928-amsterdam-olympics` [open:archive/video]: HTTP 503 from archive.org (mock upstream error)

## Research, licence, quality and confidence guards

- `research-news-tel-aviv-protests-2026`: research guard: FAIL research entity matched forbidden term 'Hapoel': Hapoel Tel Aviv F.C.
- `research-generic-rainy-city-broll`: research guard: pass
- `research-apollo-11-homepage-off-topic`: research guard: pass
- `open-license-order-sf-1906-earthquake`: licence order: top=unknown -> FAIL top candidate licence class 'unknown' does not satisfy expected_top='known'
- `open-license-order-apollo-11`: licence order: top=open -> pass
- `quality-f1-podium-blur-card`: quality: pass
- `quality-apollo-11-low-res`: quality: pass
- `confidence-gate-kerch-low-confidence`: confidence gate: pass
- `confidence-gate-paris-protests-verified`: quality: pass; confidence gate: pass
- `quality-kerch-commentary-vs-agency`: quality: pass
- `quality-apollo-kids-vs-archive`: quality: pass
- `archive-loc-1906-640x480`: quality: pass
- `open-quality-sf-1906-resolution`: licence order: top=open -> pass; quality: pass
- `quality-broll-rainy-neon-4k`: quality: pass; confidence gate: pass

## How to read this

- These numbers score fixed, hand-authored mock candidates. They show that the harness and scorer behave as expected and give a deterministic regression baseline; they say nothing about live search quality.
- A wrong-entity hit needs a forbidden term without the exact expected entity; an unusable miss has no accepted alias in the top 3.
- Guard cases evaluate fixture metadata (research entity/candidates, licence class ordering, resolution and quality terms, confidence gate) to catch harness/scorer regressions; they are not live suitability claims.
- Source Anything records licence signals only. Nothing here grants a licence or measures whether a clip is legally reusable.

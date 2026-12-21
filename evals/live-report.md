# Source Anything evals report - live baseline

- **Mode:** Live mode: actual `sa.py find` metadata searches (no downloads) with strict limits; results are time-sensitive and depend on network/upstream availability.
- **Generated (UTC):** 2026-12-21T18:45:52Z
- **Code commit:** `478022a` (clean)
- **Environment:** Python 3.14.10 on Linux 7.3.8-arch1-1 (x86_64)
- **Dataset:** 72 cases in `evals/cases.jsonl` (sha256 `1d60e642e0d7`)
- **Scorer:** `heuristic-keyword-v1`
- **Live limits:** timeout 120s/case, per-angle 2, open-limit 3, rate-limit 1.5s, default sources `youtube,wikimedia,archive`
- **yt-dlp:** `/tmp/yt-dlp`

## Headline metrics

| Metric | Value | Definition |
|---|---|---|
| Top-3 usable rate | 88.9% (8/9) | Find cases with at least one usable candidate in the top 3 |
| Wrong-entity rate (top 3) | 20.0% (2/10) | Find + no-result cases with any forbidden wrong-entity candidate in the top 3 |
| No-result / graceful-failure rate | 0.0% (0/1) | No-result cases that exit 0 with no usable and no wrong-entity candidate in the top 3 |
| Behaviour pass rate | 90.0% (9/10) | Evaluated cases matching expected CLI behaviour (pack/angles/sources, embedded extraction, download provenance) |
| Source error count | 1 across 1 case(s) | Sum of CLI-reported error entries (plus runner timeouts/crashes); not averaged |
| Latency (ms) | mean 6389.5 · median 4455.6 · p95 18666.2 · max 18666.2 | Wall-clock per evaluated case (n=10) |
| Evaluated / skipped / errored | 10 / 0 / 0 of 10 cases | Skipped cases are excluded from rate denominators |

## By category

| Category | Evaluated | Top-3 usable (find) | Wrong-entity cases | No-result graceful | Behaviour pass |
|---|---|---|---|---|---|
| archives | 1 | 1/1 | 0 | n/a | 1/1 |
| cricket | 1 | 1/1 | 0 | n/a | 1/1 |
| football | 1 | 1/1 | 0 | n/a | 1/1 |
| launches | 1 | 1/1 | 0 | n/a | 1/1 |
| multi-angle | 1 | 1/1 | 0 | n/a | 1/1 |
| niche-sport | 1 | 1/1 | 0 | n/a | 1/1 |
| no-result | 1 | n/a | 1 | 0/1 | 0/1 |
| non-english | 1 | 1/1 | 0 | n/a | 1/1 |
| people | 1 | 1/1 | 0 | n/a | 1/1 |
| rugby | 1 | 0/1 | 1 | n/a | 1/1 |

## Wrong-entity hits in top 3

- `rugby-ireland-six-nations-2024`: The BEST IRISH RUGBY GRAND SLAM Highlights | World's Best Team? | Six Nations 2023; RUGBY HIGHLIGHTS | All Tries Six Nations 2023 - Ireland
- `noresult-martian-cricket-world-cup`: Australia vs India | Semi-Final 2 | ICC Cricket World Cup 2015 | Full Match Highlights

## Find cases without a usable top-3 candidate

- `rugby-ireland-six-nations-2024` (ok): 0 usable of 2 candidates

## No-result cases

- `noresult-martian-cricket-world-cup`: not clean (status ok, usable top-3 0, wrong-entity top-3 1)

## Behaviour failures

- `noresult-martian-cricket-world-cup` (no_result_graceful): no-result query not clean: status=ok usable_top3=0 wrong_entity_top3=1

## Source errors

- `people-ada-lovelace-image` [open:openverse/image]: HTTP 429 from api.openverse.org

## How to read this

- Live numbers are a real measurement of the commands above on the generated date, but the subset is small, search results drift daily and upstream APIs rate-limit. Treat them as a weather report, not a guarantee.
- No media files are downloaded in live mode; only yt-dlp flat search metadata and open-source API results are read.
- Source Anything records licence signals only. Nothing here grants a licence or measures whether a clip is legally reusable.

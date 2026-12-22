# Open-source search: queries, ranking, limits

How `scout.py` and the open-source leg of `sa.py find` search Wikimedia Commons, Openverse, Internet Archive and NASA without API keys, plus the optional key-gated stock/creator lane (Pexels, Pixabay, Unsplash). Commands run from the repository root; from the skill folder drop the `skills/source-anything/` prefix.

**Responsibility:** Source Anything records licence signals and provenance only. It grants no licence, makes no clearance decision and does not withhold explicit downloads because a licence is unclear. Ranking and auto-selection prefer known open licences and better quality, but results are candidates to verify on the source page; the user is responsible for permissions, terms and compliance (see [DISCLAIMER.md](../DISCLAIMER.md)). Search stays within public APIs: no DRM, paywall, login or bot-challenge bypass, and no workaround for rate limits. Keys, auth and rate limits are never bypassed. When a source throttles or asks for a long wait, the error is surfaced and the search moves on.

## 1. Commands and flags

```bash
# One query across all open sources
python3 skills/source-anything/scripts/scout.py "cricket highlights" --kind video --limit 5

# Several aliases or spellings in one call, merged, deduped and ranked
python3 skills/source-anything/scripts/scout.py "India vs Australia 2023 World Cup final" \
  --query "2023 Cricket World Cup final" --queries "Cricket World Cup final|cricket world cup 2023" --kind video

# Same variants without a positional query
python3 skills/source-anything/scripts/scout.py --queries "Copa do Mundo 2014 final|World Cup 2014 final" --source archive --json

# Optional Wikimedia category query (filetype is added per kind)
python3 skills/source-anything/scripts/scout.py 'category:"Videos of cricket"' --kind video --source wikimedia

# Optional Openverse commercial/modification filter and opt-in Wikipedia langlink expansion
python3 skills/source-anything/scripts/scout.py "cricket" --kind image --source openverse --license-type commercial,modification
python3 skills/source-anything/scripts/scout.py "1998 FIFA World Cup final" --lang fr --source archive --kind video

# Open-source leg of find: same scout, then title-coverage/proximity filter and ranking
python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" \
  --sources wikimedia,openverse,archive,nasa --kind all --open-limit 5 --no-install --json

# Optional stock lane (lane 3): requires free provider keys; keyless mode works without them
PEXELS_API_KEY=... python3 skills/source-anything/scripts/sa.py find "rainy city street at night" \
  --sources stock --kind video --open-limit 5 --json
PEXELS_API_KEY=... python3 skills/source-anything/scripts/scout.py "rainy city street" \
  --source pexels --kind video --json

# Stock key setup: keys can live in the environment or a project .env (values never printed)
python3 skills/source-anything/scripts/sa.py doctor --check-stock
python3 skills/source-anything/scripts/sa.py doctor --check-stock --json
```

| Flag | Default | Behaviour |
|---|---|---|
| positional query | — | Joined with spaces; optional when `--query` or `--queries` is given. |
| `--query TEXT` | — | Additional query variant/alias; repeatable. `|` inside any query item splits variants. |
| `--queries "A|B|C"` | — | Pipe-separated variants; repeatable and combinable with the positional query and `--query`. |
| `--kind video\|image\|all` | `all` | `all` splits into separate video/image tasks so one kind can fail without losing the other. |
| `--source LIST` | `all` keyless | `wikimedia` (alias `commons`), `openverse`, `archive` (`ia`, `internetarchive`), `nasa`; optional `stock` (expands to configured stock keys, or all stock names so missing-key errors are explicit), `pexels`, `pixabay`, `unsplash`. Openverse and Unsplash are images only; `all` stays keyless. |
| `--limit N` | `6` | 1–25 results per source (and per source/kind task); applied after merge, dedupe and ranking. |
| `--timeout N` | `20` | Per-request timeout, clamped to 5–60 seconds. |
| `--license-type T[,T]` | none | Openverse `license_type` API filter: `all`, `all-cc`, `commercial`, `modification`. |
| `--lang` / `--expand-langs L[,L]` | off | Opt-in Wikipedia langlink expansion (max 4 codes); see section 4. |
| `--json` | off | Machine-readable payload, including enriched candidate evidence and the `stock` guidance block. |

`scout.py` exits 1 only when there are errors and no results; partial results with errors still exit 0. In `sa.py find`, `--sources` additionally accepts `stock`/`pexels`/`pixabay`/`unsplash`; default `all` automatically adds stock providers whose keys are configured (environment or project `.env`). Unconfigured requested stock providers are reported at top level under `errors` with the needed env var, a project `.env` / `doctor --check-stock` hint and the ready stock prompt; keyless coverage stays lanes 2 and 4.

## 2. Query planning and merge

- **Variants.** `plan_queries(query, extra_queries=None)` accepts a string or sequence for `query`, and an optional string/sequence for `extra_queries`. Every item may contain `|`-separated variants. Whitespace is collapsed, order is preserved and duplicates are removed case-insensitively. `scout(query, ...)` keeps its 0.2.1-era positional API `(query, kind, sources, limit, timeout, retries=1)`; optional `extra_queries`, `expand_langs` and `license_type` are additive.
- **Execution.** For each `(source, kind)` task and each query variant, the source runner is called; variants run concurrently in the existing thread pool. Each runner still receives `(query, kind, limit, timeout, retries)`; `license_type` is passed as a keyword to Openverse only when set.
- **Merge and dedupe.** Results from all variants of one `(source, kind)` are pooled, then `dedupe_results()` keeps the first occurrence. Dedupe checks canonical `media_url`, Internet Archive identifier (or `/details/<id>` from its page URL), canonical `page_url` when no media URL is present, and normalized `source + kind + title` (stock results use provider ID/media URLs because tags repeat). Media URL first matters for Openverse, where several images can share one landing page. Dedupe happens inside each source/kind merge, so different sources remain separate candidates.
- **Ranking and cap.** `rank_open_results(merged, queries)` sorts by licence tier first (open → conditional → unknown), then finer licence subtier (Public Domain/CC0 → CC-BY/BY-SA → other open terms → conditional → unknown), then score: title/metadata relevance + source prior + resolution/duration quality evidence + proximity + licence bonus, minus a low-resolution quality penalty and a small Archive-reupload adjustment. `min_coverage` gates titles on query-token coverage and `min_proximity` drops full-coverage titles whose tokens are scattered far apart. The task keeps the top `limit`. For `kind="all"`, the video and image lists of one source are round-robin interleaved and capped at `limit`.
- **Payload.** `scout()` returns `{"query": first_query, "queries": [...all variants...], "kind", "results", "errors", "stock"}`. Existing fields are unchanged; `queries` and `stock` are additive. Each result carries additive evidence fields where available: `identifier`, `width`, `height`, `duration`, `size_bytes`, `license_tier` (`open`/`conditional`/`unknown`) and `license_spdx`.

## 3. Per-source query behaviour

| Source | Query construction | Notes and limits |
|---|---|---|
| **Wikimedia Commons** | `_wikimedia_search_term(query, kind)`: appends `filetype:video` (video) or `filetype:bitmap` (image) unless the query already contains `filetype:`. A leading `category:"Name"` or `cat:Name` is rewritten to `incategory:"Name"`. Existing `incategory:`, `deepcat:` and explicit `filetype:` syntax is preserved. Always searches File namespace 6 (`gsrnamespace=6`). A query that starts with `File:` is looked up directly with `action=query&titles=...&prop=imageinfo` (no CirrusSearch). | `iiprop=url\|mime\|size\|extmetadata` supplies `width`, `height`, `size_bytes`, `duration`, licence, author and date. Wikimedia API-level busy errors (`cirrussearch-too-busy-error`, rate/maxlag codes) retry up to 5 total attempts (4 waits) with Retry-After-aware 2s/4s/8s/16s exponential backoff plus small jitter, capped at 30s, when `retries > 0`. If CirrusSearch is still busy, bounded non-search fallbacks run: Commons `action=query&generator=categorymembers` for category queries, the public MediaSearch REST endpoint (`/w/rest.php/v1/search/page`) followed by `action=query&titles=...&prop=imageinfo` for the returned File titles, and a Wikipedia/Wikidata Commons-file fallback (`P18` image, `P10` video, `P373` category). Fallback success is reported as a clear warning in `errors`; if every fallback fails the raised error includes the CirrusSearch code, attempt count and each fallback error. HTTP 429/5xx go through `get_json`. CirrusSearch often requires all terms, so long natural-language queries can legitimately return zero; pass shorter variants with `--query`. Recent successful results are cached in-process per `(kind, normalized query, limit)` for 300s (max 64 entries). |
| **Openverse** | `q` + `page_size`, plus `license_type` when requested (`all`, `all-cc`, `commercial`, `modification`; comma-separated). No `language` filter is sent. | Images only: the video task is skipped entirely, so `kind=all` creates only an image task. Adds `width`, `height`, `size_bytes` and a derived licence tier. Anonymous quota is tight; a 429 with a short `Retry-After` is retried within the bound and a long `Retry-After` stops immediately and reports the host, API detail and requested wait. |
| **Internet Archive** | Plain text: strip punctuation, tokenize Unicode words, drop multilingual stopwords, keep up to 10 tokens in order, require them all in `title:(...) AND mediatype:(movies\|image)`. Lucene syntax (`title:`, `subject:`, `description:`, `collection:`, `mediatype:`, `date:`, `language:`, `rights:`, `licenseurl:`, `identifier:`, `creator:`, or ` AND `/` OR `/` NOT `) is passed through with `mediatype` added only if absent. | If a plain title query returns zero docs, `_archive_fallbacks()` tries at most two relaxed queries: (1) title AND with the leading up to 4 significant tokens; (2) the same core tokens searched across title, subject and description. The `OR` joins fields only; query tokens stay ANDed — never an OR soup. Explicit Lucene gets no fallback. Video hits are enriched best-effort from `archive.org/metadata/<id>` (bounded concurrent `retries=0`) with a direct derivative `media_url`, `width`/`height`, `duration` and `size_bytes`; items with no video derivative get `auto_downloadable: false` and a `media_error` and are excluded from auto-download. Description matches are metadata-only and can be broad; ranking puts title matches first and `sa.py find`'s title-coverage/proximity gate drops most. |
| **NASA Image and Video Library** | `q` + `page_size = min(100, max(limit*3, limit+5))` and `media_type` when kind is image/video. | Rows are dropped when no query token appears in the title and less than 50% of query tokens appear in description, keywords, location, center, photographer or secondary creator, then grouped duplicates with the same `kind`, normalized title and date (YYYY-MM-DD) are collapsed to the first. Remaining rows are ordered by title/metadata relevance. This removes repeated same-shoot NASA items and keyword noise. `assets_url` is kept so `sa.py --download-open` can resolve renditions. |
| **Pexels (optional key)** | Official API: `/videos/search` or `/v1/search`, `Authorization: <PEXELS_API_KEY>`, `per_page` capped at 80. | Video + image. Picks the highest-resolution MP4 `video_file` as `media_url`; records `width`, `height`, `duration`, `size_bytes`, Pexels License/URL and `license_tier: open`. Missing key raises a clear `PEXELS_API_KEY` error; the key is never logged or returned. |
| **Pixabay (optional key)** | Official API: `/api/videos/` or `/api/`, `PIXABAY_API_KEY` as the documented query parameter, `per_page` clamped 3–50, `safesearch=true`. | Video + image. Chooses `large`→`medium`→`small`→`tiny` video rendition; records tags as title, `width`, `height`, `duration`, `size_bytes`, Pixabay Content License/URL and `license_tier: open`. |
| **Unsplash (optional key)** | Official API: `/search/photos`, `Authorization: Client-ID <UNSPLASH_ACCESS_KEY>` (fallback env `UNSPLASH_API_KEY`), `Accept-Version: v1`. | Images only (video task skipped). Records attribution author, item page URL, `width`/`height`, Unsplash License/URL and `license_tier: open`. |

### Licence tiers and quality ranking (flaw 6)

`license_profile(text, url, source)` classifies recorded licence evidence into three tiers for ranking and auto-selection (never a clearance decision):

- **`open`** — Public Domain / PDM / CC0, CC BY / CC BY-SA, NASA media guidelines, and named stock licences (Pexels, Pixabay, Unsplash, Mixkit, Coverr).
- **`conditional`** — CC variants containing NC or ND, free-form rights statements, or an unrecognized licence URL; recorded for the user, ranked below open and above unknown.
- **`unknown`** — no licence declared or `unknown …` placeholder.

Ranking sorts by `license_tier` first, then a finer `license_subtier` inside the open tier (Public Domain/CC0 > CC-BY/CC-BY-SA > other open terms such as stock/NASA guidelines), then by score = relevance + source prior + licence bonus + resolution/duration quality bonus + 0.35 × title proximity − `resolution_penalty` + `source_adjust`. `license_tier` values remain `open`/`conditional`/`unknown` for backward compatibility; the finer `license_subtier`, `resolution_tier`, `resolution_penalty`, `original_source` and `archive_reupload` fields are additive ranking evidence. Quality uses observed `width`/`height` and duration only (missing dimensions score 0). Low-resolution items carry a gating penalty (`-2.0` below 480p, `-0.75` at 480–719p, neutral at 720p+ or unknown) so an SD reupload cannot outrank a 1080p original on a tiny relevance edge; Archive items without institutional metadata (LOC/NASA/NARA/Prelinger/British Pathé) lose `-0.15` as reuploads while Wikimedia/NASA originals keep their source prior. `explain_open_result(item, query)` returns `score`, `relevance`, `coverage`, `title_precision`, `proximity`, `license_tier`, `license_subtier`, `license_subtier_rank`, `license_spdx`, `quality_score`, `resolution_tier`, `resolution_penalty`, `original_source`, `archive_reupload`, `width`, `height`, `duration` and a human `reason` such as `open licence [public_domain] (Public domain); 1920x1080 (1080p); 0:42; relevance 5.50; quality 0.40; wikimedia`. Ranking does not mutate result dicts; schema fields stay unchanged apart from the additive evidence attached by sources. Unknown-licence items remain visible and explicitly downloadable; auto-selection simply prefers known open/conditional items first.

## 4. Tokenisation, ranking and multilingual behaviour

### Tokens

`tokenize(text)` applies Unicode NFKD, strips combining marks (so `Atlético` matches `atletico`, `für` matches `fur`), case-folds, extracts Unicode word tokens and removes `STOPWORDS`. Stopwords cover English plus common French, Spanish, Portuguese, German, Italian and Dutch function words, and connectors such as `vs`, `v`, `versus`, `contre`, `contra`, `gegen`. Content words such as `final`, `finale`, `world`, `cup`, `copa`, `coupe` stay significant. Tokens containing non-ASCII characters also match as substrings of the joined title/metadata, which gives basic support for CJK text without spaces and inflected non-Latin forms. There is no stemming for Latin-script words.

### Ranking (`rank_open_results`)

`rank_open_results(results, query, *, min_coverage=0.0, min_proximity=0.0, limit=None)` returns the same dicts, unmutated and without adding score fields, sorted by licence tier, then score, with ties kept in input order.

- `query` may be a string or a list / pipe-separated set of alias or translation variants. Each result keeps its **best** variant score.
- For each variant, against title tokens: `3.0 * title_coverage + 2.0 * title_precision + 1.0 * title_phrase`, where coverage is matched query tokens / query tokens, precision is matched query tokens / title tokens, and phrase is 1 when all query tokens appear consecutively in the title.
- Metadata (fields present on the dict: `description`, `subject`, `keywords`, `provider`, `author`, `tags`) adds up to `0.25 * metadata_coverage + 0.25 * metadata_phrase`.
- Licence tier bonus (`open` +2.0, `conditional` +0.5, `unknown` 0), tier-first ordering and the finer open subtiers (`public_domain` 4 > `cc_by` 3 > `open_other` 2 > `conditional` 1 > `unknown` 0) make Public Domain/CC0 and CC-BY originals win over conditional/unknown Archive items. Resolution/duration evidence adds up to ~0.5 quality score; title proximity adds up to 0.35. Resolution acts as a gating quality factor: `_resolution_penalty` subtracts `2.0` below 480p (counted as SD) and `0.75` at 480–719p, with 0 for 720p+, and unknown dimensions neutral. Archive reuploads without LOC/NASA/NARA/Prelinger/British Pathé metadata get `-0.15`; original sources keep their prior. Quality cannot override the coarse licence tier, and relevance still decides when quality is comparable.
- Source reliability prior: Wikimedia Commons `0.50`, NASA `0.40`, Openverse `0.35`, Pexels `0.32`, Pixabay `0.30`, Unsplash `0.28`, Internet Archive `0.25`, unknown `0.0`.
- `min_coverage`: when > 0, a result is kept only if its best variant's **title** coverage is at least that fraction (with a small float tolerance). Metadata-only matches are dropped by a title gate.
- `min_proximity`: when > 0, a full-coverage title is dropped if its query tokens are scattered beyond the proximity floor (partial titles are still governed by `min_coverage`).

### `sa.py find` integration

`_filter_open_results(results, subject)` in `sa.py` keeps results whose title contains at least 60% of the subject's significant tokens (for at least one variant) and passes the 0.5 proximity floor for full-coverage titles, then orders them with `scout.rank_open_results` (open-licence tier first, then quality + relevance). Stock API results (Pexels/Pixabay/Unsplash) are provider-ranked already and bypass the title-coverage gate. If the subject has no significant tokens, results are returned as-is.

Before filtering, `run_find` copies results and attaches `rank_score`, `rank_reason` (the human "why" from `explain_open_result`), finer licence/resolution fields (`license_subtier`, `resolution_tier`, `resolution_penalty`, `original_source`, `archive_reupload`), `estimated_bytes`/`estimated_size_source` and `downloadable` (`open_result_has_usable_media`: http(s) `media_url`, or NASA `assets_url`; Archive items only after metadata enrichment supplied a direct derivative URL). Open results show `rank:` lines and `auto-download: skipped` / `download skipped:` notes in Markdown and the fields in JSON.

For `--download-open N`, `run_find` drops candidates lacking usable media (reporting `skipped_unusable`), applies the resolved `--min-height` gate to every usable open result (known height below the floor is recorded in `download_skips` with a reason and remedy hint and marked `download_skipped: resolution_limit`; unknown dimensions pass with `resolution unknown; --min-height could not be verified` in `open.download_notes`, `pick_reason` and `download_notes`), and **auto-selects only `license_tier: open` results by default**. Conditional/unknown-licence results stay in `open.results` but get `download_skipped: {reason: "license_tier", license_tier, message}` and a `download_skips` entry telling the user to pass `--allow-conditional` or download explicitly; `open.skipped_license_tier` counts them. With `--allow-conditional`, open-tier results are still tried first (better licence subtier/quality/relevance ordering) before conditional/unknown ones. If the top open-tier pick exceeds the remaining `--total-mb` budget, the loop tries the next fitting open-tier candidate and reports budget exhaustion in `download_errors`/`budget.skips`; it never silently falls through to a conditional/NC-ND item. Each pick records `pick_reason` (including resolution/quality and licence subtier) in `downloads[]`, `open_rank_reason`/`open_pick_reason`/`open_license_tier`/`open_width`/`open_height`/`open_duration` in the manifest entry, and Markdown shows `picked: …`. The same find `--total-mb` budget and `--dry-run` planning cover open picks (projected bytes come from declared `size_bytes` or duration × height estimate). Explicit `sa.py download` and `download_open_result` remain allowed for any licence tier and are not gated by `--min-height`, `--allow-conditional` or `--total-mb`: they record the signal for the user.

### Stock/creator lane (lane 3)

Keyless automated coverage is **lanes 2 and 4** (Wikimedia/Openverse/Archive/NASA, plus YouTube platform search in `find`). Lane 3 stock is optional and never a keyless scrape:

- **Pexels** (`PEXELS_API_KEY`) — official videos/photos search APIs; video files include resolution metadata.
- **Pixabay** (`PIXABAY_API_KEY`) — official video/image APIs; `safesearch=true`, `per_page` 3–50.
- **Unsplash** (`UNSPLASH_ACCESS_KEY`, fallback `UNSPLASH_API_KEY`) — official photo search only, with author/page attribution fields.
- **Mixkit / Coverr** — no public search API integrated; the CLI exposes site search URLs and an agent prompt instead. Do not scrape around auth or bot protections.

**Key setup (environment or project `.env`).** `scout.stock_api_key` and `sa.py find` read the optional keys from the process environment, falling back to a project `.env` in the current directory. The stdlib parser accepts `KEY=VALUE`, optional `export `, quoting and `#` comments, but only imports the known stock key names (`PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY`, `UNSPLASH_API_KEY`), so a `.env` cannot inject unrelated variables. Existing environment values always win (`load_project_env` never overrides them), key values are never printed or placed in payloads, and `.env` is listed in `.gitignore`. `sa.py doctor --check-stock` shows configured/missing providers (names and booleans only), whether a project `.env` was found and which key names it loaded, plus the keyless stock-search prompt; `--json` includes the same under `stock`. There is still no keyless stock video API: keyless automated coverage is Wikimedia/Openverse/Archive/NASA and YouTube.

Missing keys never break keyless mode: default `scout --source all` stays keyless; explicit `--source stock`/provider names, or `find --sources stock` without the key, produce a clear top-level error with the env var and `.env`/`doctor --check-stock` hint. Every `scout` and `find` payload includes a `stock` block (`configured`, `unconfigured`, `providers` with search URLs, `keyless_automated_lanes`, `note`, `prompt`). The Markdown output prints a “Stock lane (lane 3)” section with the prompt: visual query slots (subject + setting + shot type + light/mood), site search URLs, and citation/licence caveats (item page URL, creator, licence name/URL, restrictions; verify and record signals; not clearance). Provider tests mock HTTP; no key is logged or placed in results.

### Multilingual and alias expansion

Three keyless mechanisms exist, in increasing cost:

1. **Manual variants (no extra requests beyond the searches):** repeated `--query`, `--queries "A|B|C"`, positional query, or API `query=[...]` / `extra_queries=[...]`. Use this for translations, abbreviations, alternate spellings and aliases. All variants are searched on every selected source, merged by URL dedupe and scored against all variants.
2. **Always-on non-English stopword handling:** tokenisation and Archive plain-text queries drop the multilingual stopwords above, so `Coupe du monde 1998 finale` becomes `Coupe monde 1998 finale` and `Copa do Mundo 2014 final` becomes `Copa Mundo 2014 final`.
3. **Opt-in Wikipedia langlink expansion (`--lang` / `--expand-langs`, API `expand_langs`):**
   - Runs only when explicitly requested; normal searches make no Wikipedia calls.
   - Accepts comma-separated or list language codes (up to 4 valid codes, e.g. `fr`, `es`, `pt`, `zh-yue`); invalid codes are ignored and the CLI rejects an empty result.
   - `expand_query_langs(query, langs)` performs one English Wikipedia search (`srlimit=1`, main namespace) for the first query, then one `prop=langlinks` request per requested language for that page. Returned titles are appended as extra query variants, ranked and deduped like any other variant, and appear in `payload["queries"]`. Example: `1998 FIFA World Cup final` + `--lang fr` yields `Finale de la Coupe du monde de football 1998`.
   - If the Wikipedia search fails, the error is recorded as `{"source": "wikipedia", "message": ...}` and the original query still searches every media source. If one language request fails or has no link, that language is skipped silently (best-effort). An empty search result adds no variants and no error.
   - No language filter is sent to Wikimedia, Openverse, Internet Archive or NASA; expansion only adds title text. There is no Wikidata label lookup and no automatic translation of arbitrary phrases.

## 5. HTTP retries, rate limits and errors

`get_json(url, timeout=20, retries=1, max_sleep=10.0, headers=None)` is shared by every source and by expansion:

- Retries `429`, `500`, `502`, `503`, `504` and transient network/timeout exceptions up to `retries + 1` total attempts. This applies to Openverse and Internet Archive as well as Wikimedia.
- Honours `Retry-After` (numeric seconds or HTTP-date, header names case-insensitive) when it is at most `max_sleep` (10s). If the server asks for a longer wait, the request **stops immediately** — it does not sleep for hours or rotate identity — and raises `RuntimeError` with `HTTP <code> from <host>: <api detail> (retry after <N>s)`.
- Without `Retry-After`, HTTP retries wait `2.0 * (attempt + 1)` seconds; network retries wait `1.5 * (attempt + 1)`; both are capped at `max_sleep`.
- API error bodies (JSON `detail`/`message`/`error` or plain text) are truncated into the message so a caller sees why a source failed.
- User-Agent is descriptive and policy-compliant (`source-anything/<version> (open-source agent skill; keyless media scout; +project URL)`); `SOURCE_ANYTHING_UA` overrides it and `SOURCE_ANYTHING_CONTACT` appends a contact. No browser spoofing.
- `scout()` records errors per `(source, kind)` and collapses identical messages from multiple variants. `kind=all` keeps the other kind's results when one task fails. `sa.py find` copies scout errors into its top-level `errors` as `open:<source>/<kind>` and renders them under “Notes and errors”.
- Wikimedia CirrusSearch API busy replies (`cirrussearch-too-busy-error`, rate/maxlag) get up to five total attempts with Retry-After-aware 2s/4s/8s/16s backoff plus small jitter (cap 30s). When busy persists, `scout.py` tries the bounded MediaSearch REST + File-title lookup fallback (or `generator=categorymembers` for category queries, then Wikipedia/Wikidata), reports which fallback succeeded as a warning in the payload `errors`, and includes the API code, attempt count and fallback errors if everything fails. None of these fallbacks bypass a rate limit or change identity; they are public API paths with the same policy-compliant User-Agent and bounded timeouts/retries. Identical recent successful Wikimedia queries are served from a bounded in-process TTL cache (300s, 64 entries) instead of being re-requested.
- Stock provider keys are passed only in request headers (Pexels/Unsplash) or the documented query parameter (Pixabay), never logged or included in payloads.

## 6. Live smoke findings (2026-12-22)

Run from this worktree with network access, Python 3.14.10, default retries (1), on a shared IP. Times are wall-clock for the whole command including retries.

| Command | Result | Latency | Errors / notes |
|---|---|---|---|
| `scout.py "India vs Australia 2023 World Cup final" --kind all --limit 5 --json` | exit 0; 6 results: Wikimedia image `Cricket 6.jpg` (CC BY-SA 4.0), Internet Archive video `Cricket World Cup 2023 Final Australia V India Match Highlights ( 720p)` plus 4 metadata-only Archive image hits ranked below it; NASA 0. | 10.57s | Openverse `HTTP 429 ... Expected available in 81276 second… (retry after 81276s)` reported without sleeping. Wikimedia video returned zero for the long phrase; image search returned a low-relevance cricket photo. |
| `sa.py find "India vs Australia 2023 World Cup final" --sources wikimedia,openverse,archive,nasa --kind all --open-limit 5 --no-install --json` | exit 0; 1 open result: the Archive video match (`https://archive.org/details/cricket-world-cup-2023-final-australia-v-india-match-highlights-720p`). | 3.02s | Openverse 429 copied to top-level `errors` as `open:openverse/image`. The 0.6 title-coverage gate dropped the Wikimedia cricket photo and all metadata-only Archive fallback images. |
| `scout.py "Coupe du monde 1998 finale" --kind all --limit 5 --json` | exit 0; 5 Archive video results, led by `Francia Vs Paraguay Octavos de Final Copa Mundial de Fútbol 1998...` and `France 3 0 Brésil - Match Complet - CDM 98 - FOOTbyTOUF`; two of the five were loose metadata matches. | 9.28s | Wikimedia image `cirrussearch-too-busy-error` after retries; Openverse 429. French stopwords removed `du`. |
| `sa.py find "Coupe du monde 1998 finale" --sources wikimedia,openverse,archive,nasa --kind video --open-limit 5 --no-install --json` | exit 0; 0 open results. | 3.07s | No errors. The Spanish/English-titled Archive videos did not meet the 0.6 title-token gate for the French subject; pass aliases (`--query`) or use `--lang fr` when translating. |
| `scout.py "Copa do Mundo 2014 final" --kind all --limit 5 --json` | exit 0; 5 results: Wikimedia video `Boletim da Voz - 11 de julho.webm` (CC BY 3.0), Archive videos `Final copa del mundo 2014 - Argentina vs Alemania - hinchas` and `Alemania vs Argentina - Final Copa Del Mundo Brasil 2014 - Partido Completo`, plus 2 loose Archive image fallback hits. | 17.41s | Wikimedia image busy error; Openverse 429. |
| `sa.py find "Copa do Mundo 2014 final" --sources wikimedia,openverse,archive,nasa --kind video --open-limit 5 --no-install --json` | exit 0; 2 open results, both relevant Archive videos above. | 2.89s | No errors. |
| `scout.py "1998 FIFA World Cup final" --lang fr --source archive --kind video --limit 3 --json` | exit 0; `queries` = `["1998 FIFA World Cup final", "Finale de la Coupe du monde de football 1998"]`; 3 Archive video results (`1998 FIFA World Cup Final`, full match Brazil vs France, semi-final). | 37.25s | No errors. Expansion worked; latency came from Archive advanced search plus fallback steps on the translated query. Per-request `--timeout` caps each call, not total run time. |

Unit tests cover mocked 429/Retry-After/5xx/timeout backoff, Archive fallback ordering and metadata enrichment, licence/quality/proximity ranking, identifier/title dedupe, NASA noise/dedupe, Wikimedia busy retry/exhaustion, multi-query dedupe/ranking, stock provider mapping/guidance, langlink expansion and `kind=all` partial errors; see `tests/test_scout.py`.

## 7. Known limitations and etiquette

- **Openverse anonymous quota.** A shared IP can be throttled for many hours; the script stops when `Retry-After` is long and reports the API detail. Do not rotate identities or retry aggressively. Wait, use a registered Openverse token/you own route outside this keyless script, or move to Wikimedia/archive sources.
- **Wikimedia CirrusSearch busy.** Up to five attempts (2s/4s/8s/16s with jitter, cap 30s) often recover. If busy persists, bounded non-Cirrus fallbacks (MediaSearch REST + File-title lookup, category members, Wikipedia/Wikidata Commons files) keep the lane useful; results produced this way carry a fallback warning in `errors`. If every fallback also fails, the error combines the CirrusSearch code, attempt count and fallback errors. Pace requests, set `SOURCE_ANYTHING_UA`/`SOURCE_ANYTHING_CONTACT`, and prefer shorter query variants. Commons video coverage for recent events is sparse.
- **Internet Archive fallback.** Title-first queries are clean; the subject/description fallback can return metadata-only items and some advanced-searches are slow (seconds per request, multiplied by fallback steps). Video enrichment adds one metadata request per video hit (bounded, concurrent, `retries=0`); if metadata is unavailable the item has no `media_url` and is skipped by auto-download but remains explicitly downloadable. Explicit Lucene queries are never relaxed automatically. `sa.py find` drops metadata-only hits via the title gate, but standalone `scout.py` shows them at the bottom of their source group.
- **Licence tier gating is a selection preference, not clearance.** `license_tier` is derived from declared metadata; an “open” label can still be wrong or incomplete (for example a reupload of copyrighted footage marked public domain). Default open auto-download only selects `open`-tier picks, `--allow-conditional` opts into conditional/unknown auto-picks, and explicit downloads are never refused. Ordering/tiering does not verify ownership.
- **Stock lane needs optional keys or agent search.** There is no keyless stock-video API integrated; with no keys the CLI exposes a ready lane-3 prompt/site-search URLs and reports lanes 2/4 as automated coverage. Pexels/Pixabay/Unsplash terms still apply to downloaded clips; verify each item and record attribution/restrictions.
- **Translation is opt-in and lexical.** Without variants or `--lang`, a French query will not match Spanish/English titles semantically. Langlink expansion depends on English Wikipedia having an article for the phrase and langlinks for the requested codes; it is not general machine translation. Ranking has no embeddings, synonyms or stemming beyond accent folding, stopwords and non-ASCII substring matching.
- **NASA duplicate collapse.** Keeping the first same-title/same-day NASA asset limits repeated shots but can hide distinct frames from the same shoot; widen the query or link to the NASA asset page if you need every frame.
- **No licence filtering or gatekeeping.** Openverse `--license-type` is an optional search filter requested by the user, not a clearance check. Any source's licence metadata may be incomplete or wrong; open each candidate page before use and record the signal in `sources.json`.
- **Network variance.** Timeouts and 429s are environment-dependent. Follow the stop rules in `search-playbooks.md`: two failed queries or blocked attempts on a source, then switch source or wording.

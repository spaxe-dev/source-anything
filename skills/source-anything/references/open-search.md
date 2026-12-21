# Open-source search: queries, ranking, limits

How `scout.py` and the open-source leg of `sa.py find` search Wikimedia Commons, Openverse, Internet Archive and NASA without API keys. Commands run from the repository root; from the skill folder drop the `skills/source-anything/` prefix.

**Responsibility:** Source Anything records licence signals and provenance only. It grants no licence, makes no clearance decision and does not withhold candidates because a licence is unclear. Results are candidates to verify on the source page; the user is responsible for permissions, terms and compliance (see [DISCLAIMER.md](../DISCLAIMER.md)). Search stays within public APIs: no DRM, paywall, login or bot-challenge bypass, and no workaround for rate limits. When a source throttles or asks for a long wait, the error is surfaced and the search moves on.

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

# Open-source leg of find: same scout, then title-coverage filter and ranking
python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" \
  --sources wikimedia,openverse,archive,nasa --kind all --open-limit 5 --no-install --json
```

| Flag | Default | Behaviour |
|---|---|---|
| positional query | — | Joined with spaces; optional when `--query` or `--queries` is given. |
| `--query TEXT` | — | Additional query variant/alias; repeatable. `|` inside any query item splits variants. |
| `--queries "A|B|C"` | — | Pipe-separated variants; repeatable and combinable with the positional query and `--query`. |
| `--kind video\|image\|all` | `all` | `all` splits into separate video/image tasks so one kind can fail without losing the other. |
| `--source LIST` | `all` | `wikimedia` (alias `commons`), `openverse`, `archive` (`ia`, `internetarchive`), `nasa`. Openverse is images only. |
| `--limit N` | `6` | 1–25 results per source (and per source/kind task); applied after merge, dedupe and ranking. |
| `--timeout N` | `20` | Per-request timeout, clamped to 5–60 seconds. |
| `--license-type T[,T]` | none | Openverse `license_type` API filter: `all`, `all-cc`, `commercial`, `modification`. |
| `--lang` / `--expand-langs L[,L]` | off | Opt-in Wikipedia langlink expansion (max 4 codes); see section 4. |
| `--json` | off | Machine-readable payload. |

`scout.py` exits 1 only when there are errors and no results; partial results with errors still exit 0.

## 2. Query planning and merge

- **Variants.** `plan_queries(query, extra_queries=None)` accepts a string or sequence for `query`, and an optional string/sequence for `extra_queries`. Every item may contain `|`-separated variants. Whitespace is collapsed, order is preserved and duplicates are removed case-insensitively. `scout(query, ...)` keeps its 0.2.1-era positional API `(query, kind, sources, limit, timeout, retries=1)`; optional `extra_queries`, `expand_langs` and `license_type` are additive.
- **Execution.** For each `(source, kind)` task and each query variant, the source runner is called; variants run concurrently in the existing thread pool. Each runner still receives `(query, kind, limit, timeout, retries)`; `license_type` is passed as a keyword to Openverse only when set.
- **Merge and dedupe.** Results from all variants of one `(source, kind)` are pooled, then `dedupe_results()` keeps the first occurrence. Identity prefers canonical `media_url`, then canonical `page_url` (scheme/host lowercased, fragment dropped), then `source + kind + normalized title`. Media URL first matters for Openverse, where several images can share one landing page. Dedupe happens inside each source/kind merge, so different sources remain separate candidates.
- **Ranking and cap.** `rank_open_results(merged, queries)` sorts by relevance across all variants, then the task keeps the top `limit`. For `kind="all"`, the video and image lists of one source are round-robin interleaved and capped at `limit`.
- **Payload.** `scout()` returns `{"query": first_query, "queries": [...all variants...], "kind", "results", "errors"}`. Existing fields are unchanged; `queries` is additive.

## 3. Per-source query behaviour

| Source | Query construction | Notes and limits |
|---|---|---|
| **Wikimedia Commons** | `_wikimedia_search_term(query, kind)`: appends `filetype:video` (video) or `filetype:bitmap` (image) unless the query already contains `filetype:`. A leading `category:"Name"` or `cat:Name` is rewritten to `incategory:"Name"`. Existing `incategory:`, `deepcat:` and explicit `filetype:` syntax is preserved. Always searches File namespace 6 (`gsrnamespace=6`). | Wikimedia API-level busy errors (`cirrussearch-too-busy-error`, rate/maxlag codes) retry up to 3 attempts with 1.5s then 3s backoff when `retries > 0`; HTTP 429/5xx go through `get_json`. CirrusSearch often requires all terms, so long natural-language queries can legitimately return zero; pass shorter variants with `--query`. |
| **Openverse** | `q` + `page_size`, plus `license_type` when requested (`all`, `all-cc`, `commercial`, `modification`; comma-separated). No `language` filter is sent. | Images only: the video task is skipped entirely, so `kind=all` creates only an image task. Anonymous quota is tight; a 429 with a long `Retry-After` stops immediately and reports the host, API detail and requested wait. |
| **Internet Archive** | Plain text: strip punctuation, tokenize Unicode words, drop multilingual stopwords, keep up to 10 tokens in order, require them all in `title:(...) AND mediatype:(movies\|image)`. Lucene syntax (`title:`, `subject:`, `description:`, `collection:`, `mediatype:`, `date:`, `language:`, `rights:`, `licenseurl:`, `identifier:`, `creator:`, or ` AND `/` OR `/` NOT `) is passed through with `mediatype` added only if absent. | If a plain title query returns zero docs, `_archive_fallbacks()` tries at most two relaxed queries: (1) title AND with the leading up to 4 significant tokens; (2) the same core tokens searched across title, subject and description. The `OR` joins fields only; query tokens stay ANDed — never an OR soup. Explicit Lucene gets no fallback. Description matches are metadata-only and can be broad; ranking puts title matches first and `sa.py find`'s title-coverage gate drops them. |
| **NASA Image and Video Library** | `q` + `page_size = min(100, max(limit*3, limit+5))` and `media_type` when kind is image/video. | Rows are dropped when no query token appears in the title and less than 50% of query tokens appear in description, keywords, location, center, photographer or secondary creator, then grouped duplicates with the same `kind`, normalized title and date (YYYY-MM-DD) are collapsed to the first. Remaining rows are ordered by title/metadata relevance. This removes repeated same-shoot NASA items and keyword noise. `assets_url` is kept so `sa.py --download-open` can resolve renditions. |

## 4. Tokenisation, ranking and multilingual behaviour

### Tokens

`tokenize(text)` applies Unicode NFKD, strips combining marks (so `Atlético` matches `atletico`, `für` matches `fur`), case-folds, extracts Unicode word tokens and removes `STOPWORDS`. Stopwords cover English plus common French, Spanish, Portuguese, German, Italian and Dutch function words, and connectors such as `vs`, `v`, `versus`, `contre`, `contra`, `gegen`. Content words such as `final`, `finale`, `world`, `cup`, `copa`, `coupe` stay significant. Tokens containing non-ASCII characters also match as substrings of the joined title/metadata, which gives basic support for CJK text without spaces and inflected non-Latin forms. There is no stemming for Latin-script words.

### Ranking (`rank_open_results`)

`rank_open_results(results, query, *, min_coverage=0.0, limit=None)` returns the same dicts, unmutated and without adding score fields, sorted by score with ties kept in input order.

- `query` may be a string or a list / pipe-separated set of alias or translation variants. Each result keeps its **best** variant score.
- For each variant, against title tokens: `3.0 * title_coverage + 2.0 * title_precision + 1.0 * title_phrase`, where coverage is matched query tokens / query tokens, precision is matched query tokens / title tokens, and phrase is 1 when all query tokens appear consecutively in the title.
- Metadata (fields present on the dict: `description`, `subject`, `keywords`, `provider`, `author`) adds up to `0.25 * metadata_coverage + 0.25 * metadata_phrase`.
- Source reliability prior: Wikimedia Commons `0.50`, NASA `0.40`, Openverse `0.35`, Internet Archive `0.25`, unknown `0.0`. This only nudges comparable matches; relevance dominates.
- `min_coverage`: when > 0, a result is kept only if its best variant's **title** coverage is at least that fraction (with a small float tolerance). Metadata-only matches are dropped by a title gate.

### `sa.py find` integration

`_filter_open_results(results, subject)` in `sa.py` keeps only results whose title contains at least 60% of the subject's significant tokens (for at least one variant), then orders them with `scout.rank_open_results`. That is the same gate as before (ceiling-equivalent), now multilingual-token aware and ranked by source + metadata relevance. Output fields are unchanged. If the subject has no significant tokens, results are returned as-is. This is a relevance filter, not a licence gate; candidates and their licence signals are still surfaced.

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

`get_json(url, timeout=20, retries=1, max_sleep=10.0)` is shared by every source and by expansion:

- Retries `429`, `500`, `502`, `503`, `504` and transient network/timeout exceptions up to `retries + 1` total attempts.
- Honours `Retry-After` (numeric seconds or HTTP-date, header names case-insensitive) when it is at most `max_sleep` (10s). If the server asks for a longer wait, the request **stops immediately** — it does not sleep for hours or rotate identity — and raises `RuntimeError` with `HTTP <code> from <host>: <api detail> (retry after <N>s)`.
- Without `Retry-After`, HTTP retries wait `2.0 * (attempt + 1)` seconds; network retries wait `1.5 * (attempt + 1)`; both are capped at `max_sleep`.
- API error bodies (JSON `detail`/`message`/`error` or plain text) are truncated into the message so a caller sees why a source failed. `SOURCE_ANYTHING_UA` overrides the polite User-Agent for heavier use.
- `scout()` records errors per `(source, kind)` and collapses identical messages from multiple variants. `kind=all` keeps the other kind's results when one task fails. `sa.py find` copies scout errors into its top-level `errors` as `open:<source>/<kind>` and renders them under “Notes and errors”.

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

Unit tests cover mocked 429/Retry-After/5xx/timeout backoff, Archive fallback ordering, NASA noise/dedupe, Wikimedia busy retry, multi-query dedupe/ranking, langlink expansion and `kind=all` partial errors; see `tests/test_scout.py`.

## 7. Known limitations and etiquette

- **Openverse anonymous quota.** A shared IP can be throttled for many hours; the script stops when `Retry-After` is long and reports the API detail. Do not rotate identities or retry aggressively. Wait, use a registered Openverse token/you own route outside this keyless script, or move to Wikimedia/archive sources.
- **Wikimedia CirrusSearch busy.** Short retries (up to three attempts) often recover, but sustained traffic returns `cirrussearch-too-busy-error`. Pace requests, set a contactable `SOURCE_ANYTHING_UA`, and prefer shorter query variants. Commons video coverage for recent events is sparse.
- **Internet Archive fallback.** Title-first queries are clean; the subject/description fallback can return metadata-only items and some advanced-searches are slow (seconds per request, multiplied by fallback steps). Explicit Lucene queries are never relaxed automatically. `sa.py find` drops metadata-only hits via the title gate, but standalone `scout.py` shows them at the bottom of their source group.
- **Translation is opt-in and lexical.** Without variants or `--lang`, a French query will not match Spanish/English titles semantically. Langlink expansion depends on English Wikipedia having an article for the phrase and langlinks for the requested codes; it is not general machine translation. Ranking has no embeddings, synonyms or stemming beyond accent folding, stopwords and non-ASCII substring matching.
- **NASA duplicate collapse.** Keeping the first same-title/same-day NASA asset limits repeated shots but can hide distinct frames from the same shoot; widen the query or link to the NASA asset page if you need every frame.
- **No licence filtering or gatekeeping.** Openverse `--license-type` is an optional search filter requested by the user, not a clearance check. Any source's licence metadata may be incomplete or wrong; open each candidate page before use and record the signal in `sources.json`.
- **Network variance.** Timeouts and 429s are environment-dependent. Follow the stop rules in `search-playbooks.md`: two failed queries or blocked attempts on a source, then switch source or wording.

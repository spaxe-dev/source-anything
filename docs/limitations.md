# Limitations and workarounds

Current as of **Source Anything v0.3.0** (merged flaw-fix build, 2026-12-22; directory sources checked 2026-12-21). This file collects the real limits of the toolkit as shipped, with what to do about each. Nothing here is a roadmap promise.

**The stance does not change:** Source Anything is a sourcing tool. It records evidence and licence signals and provenance; it grants no licence, does not gatekeep and does not bypass access controls. See [DISCLAIMER.md](../DISCLAIMER.md). Dated live runs are in [showcase.md](showcase.md).

## 1. Research is bounded official-site discovery, not open-ended web browsing

**What it does.** `sa.py research` (and `find --research`) resolves named entities via Wikipedia/Wikidata (aliases, official website, YouTube channel, social handles), then probes official sites for press/media pages, sitemaps, RSS/Atom feeds and embedded media. Event/news and generic/b-roll requests are classified separately: they skip entity resolution and site probing and return provider leads only. Weak or ambiguous search matches are rejected/flagged rather than forced. Official-domain fallback requires Wikidata P856 or a clear entity-name link in the domain or URL path, with a blocklist for archives/news aggregators/government labs/unrelated institutions. It respects robots.txt, enforces caps (timeouts, 1 MB sitemap cap, response sizes, max 3 sites, 3 inspected pages), short-circuits blocked/TLS-failed/oversized probes, groups repeated probe errors, keeps `entity.youtube`/`entity.social` synced with resolved sources, and never bypasses challenges/logins/TLS verification. Optional search providers (SearXNG, Brave, Tavily via environment variables) add leads; keyless mode works without them.

**Limits.**

- No general web crawler, no JavaScript rendering (use `--render` only when you explicitly opt in to a backend), no social-platform scraping (profiles are recorded as sources; only video-platform links become candidates). One hop only from the homepage; sparse official sites can yield few pages. Example: `lewishamilton.com` is a landing page with social links, so live research returns one YouTube profile candidate plus official/reference sources.
- Without a configured search provider, leads outside the official domain come only from Wikipedia/Wikidata links and the fixed open-source search. Wikipedia/Wikidata can rate-limit repeated runs.
- Official-domain detection can fall back to a clear entity-linked outbound domain when Wikidata has no P856 (flagged `official: false` with lower confidence and subject-relevance short-circuiting); treat probable-official sources accordingly. Event/news and generic queries intentionally return no entity resolution or official-site candidates.
- Research media is harvested only from subject-relevant pages and preserves `page_title`/`page_origin`; root/homepage `og:video` without a subject match is skipped. Automatic research downloads are opt-in via `--download-research N` (default 0): `--download N` affects only YouTube per-angle downloads, and only `auto_download: true` candidates (confirmed official evidence plus subject/relevance match) are eligible. Leads, documents and channel/playlist links are never auto-downloaded; explicit `sa.py download URL` remains available for any chosen URL.
- Research downloads in `find` use ranked candidate order; a JS-only press page may fail embedded extraction and be reported before later candidates are tried.
- Search-provider integrations are tested with mocked HTTP shapes, not live API keys.

**Mitigation.** Use [research-playbook.md](../skills/source-anything/references/research-playbook.md) and the agent workflow in [SKILL.md](../skills/source-anything/SKILL.md); supply `--render` (with a backend installed) or the host agent's browser for JS-only pages; combine research with open/platform lanes and the source directory in [sources.md](../skills/source-anything/references/sources.md) and [sports.md](../skills/source-anything/references/sports.md).

## 2. Verification is heuristic, not visual

**What it does.** `verify.py` classifies requests as entity, event/news or generic footage; event words, months and years become soft signals unless made explicit with `--words`. It parses aliases/demonyms, years/seasons, model numbers, matchups, exclusions, sport code, angle and duration expectations, then scores each candidate with `confidence` 0–1 plus human-readable `signals`. Verified news agencies/official channels and product/tech brand channels get credit; low-value title/channel flags (commentary, explainer, reaction, infographic, static-card, blurred/end-card) are recorded. Finalists get a bounded metadata-only `yt-dlp --skip-download --dump-json` probe for width/height/bitrate/description/thumbnail (cached per video id), and `find --download` gates auto-selection with `--min-confidence` (default 0.60) and `--min-height` (default 1080); unknown resolution passes with a note. Hard mismatches (wrong entity, year/season, sport code, excluded term, wrong matchup) still cap confidence at 0.60; candidates are never hidden and explicit `sa.py download URL` remains allowed. `--deep` checks chapters and public English captions for finalists (metadata/subtitles only) and reports matching moments; missing/unavailable deep evidence stays neutral.

**Limits.**

- No frame, audio or vision inspection; titles can be clickbait or mislabelled. Alias, synonym, event-term, official-channel and brand tables are finite and hand-tuned; non-English titles and niche nicknames may be missed.
- Resolution and quality gates are metadata heuristics (title/channel wording, declared/probed format). A static or blurred card with ordinary wording can still pass; claimed resolution is compared with measured height, but pixels are not checked. Resolution probing covers YouTube finalists only (open/research candidates may have unknown resolution). The default `--min-height 1080` deliberately skips 720p/SD; pass `--min-height 720`, `480` or `0` for archives, and tune `--min-confidence` for event/news queries. A thumbnail URL may be exposed for manual/agent inspection without any claim that it was analysed.
- Deep mode covers finalists only, English captions only, and depends on chapters/subtitles existing; many clips have neither (`no_data` leaves confidence unchanged). Transcript caches have no TTL (delete `<cache>/verify` to refresh).
- Soft signals (year unverified, angle missing) tolerate titles lacking context, so verify frames, the source page and thumbnails before editing. `--download` falls through on download failure, not on a wrong match.

**Mitigation.** Use `--words "not soccer, 2024, women"` for constraints without changing the query; use `--deep` with a modest `--per-angle` to keep runtime bounded; check thumbnails/contact sheets, `ffprobe` codecs and the source page. Details and signal tables: [verification.md](../skills/source-anything/references/verification.md).

## 3. Open archives remain noisy and rate-limited

**What it does.** `scout.py` and `find` query Wikimedia Commons, Openverse (images only), Internet Archive and NASA without keys, plus optional key-gated stock providers (Pexels, Pixabay, Unsplash). They support multiple query variants/aliases, multilingual stopwords and optional Wikipedia-langlink expansion (`--lang`), dedupe by media URL/Archive identifier/page URL/normalized title, licence-tier + quality + proximity ranking, `license_tier`/dimension/duration evidence on candidates, Openverse `--license-type`, title-first Archive search with bounded fallback, metadata enrichment of Archive videos, and partial-error reporting. `find` reports open-source failures at top level (for example `open:openverse/image: HTTP 429 ...`), skips items without usable media in `--download-open`, and records `rank_reason`/`pick_reason`.

**Limits.**

- Openverse anonymous limits can return `429` for long periods; `scout.py` honors short `Retry-After` values and stops immediately on long waits. Wikimedia CirrusSearch intermittently returns `cirrussearch-too-busy-error` (retried up to four attempts with 1.5s/3s/6s backoff, then surfaced with the API code). Archive search can be slow and video metadata enrichment adds one bounded metadata request per video hit; its relaxed fallback returns loose metadata hits (ranked below title matches; `find`'s 60% coverage + 0.5 proximity gates drop most). NASA matches descriptions and may return loose results; same-title/same-day frames can collapse.
- Archive metadata-only fallback cannot find items that mention the subject only in full text unless you pass explicit Lucene (`title:`, `description:`, `subject:`, `collection:`). Many items have no licence field. Archive video without a resolvable derivative is excluded from `--download-open`; Archive image results are not auto-resolved; NASA signals are general usage guidelines, not per-item clearance.
- `license_tier` is derived from declared metadata; a declared public-domain/CC label can still be wrong or belong to a reupload. Ranking prefers open licences and better quality; it does not verify ownership. Unknown-licence results remain visible and explicit downloads are never refused.
- Keyless automated coverage is lanes 2 and 4. Stock lane 3 requires optional `PEXELS_API_KEY`/`PIXABAY_API_KEY`/`UNSPLASH_ACCESS_KEY` for API-backed sources; Mixkit and Coverr have no public search API and are exposed through the `stock` prompt/site-search URLs. Provider terms still apply.
- Translation via `--lang` needs an English Wikipedia article with langlinks; a French query may still miss Spanish/English-titled Archive items unless aliases are passed manually (`--query`/`--queries`).

**Mitigation.** Pass aliases/translations, narrow with `--sources`/`--kind`, use explicit `scout.py` queries for Archive and inspect item pages, set `SOURCE_ANYTHING_CONTACT` (or `SOURCE_ANYTHING_UA`), and avoid hammering APIs. See [open-search.md](../skills/source-anything/references/open-search.md) and [search-playbooks.md](../skills/source-anything/references/search-playbooks.md).

## 4. JavaScript-only players and optional rendering

**What it does.** Static `embed.py` extraction handles Open Graph/Twitter video meta, JSON-LD `VideoObject`, `<video>`/`<video-js>`/`<source>`, lazy `data-*` attributes, JWPlayer/video.js/Brightcove configs, nested JSON and inline configs, player iframes, escaped/relative URLs, trackers/favicons/thumbnails/audio filtering and trailer-aware ordering. Blob/MediaSource players are reported with `needs_render`/`render_reasons`. `sa.py inspect|download --render` optionally uses a user-installed **Playwright** or **Obscura** backend (non-stealth only) to capture DOM and network media URLs from public pages.

**Limits.**

- No backend is bundled or auto-installed. Without Playwright/Obscura, `--render` fails cleanly with install guidance; default static extraction never requires a browser. A normal non-stealth Obscura v0.2.9 build was smoke-tested once manually on `example.com` (title/final URL); Playwright and live JS-player/media capture were not exercised here (unit tests mock both adapters). Obscura's eval mode has DOM + resource-timing URLs only, without response Content-Type/size.
- Rendering is bounded (~25 s) and loads one public page; players that need clicks, load late, use DRM/EME, or block automation still fail. No login, cookies, storage state, stealth/anti-detection, CAPTCHA solving, proxy rotation or geo-block circumvention. `blob:`/MSE remaining after render stops with an explicit no-DRM-bypass message.
- Static ranking heuristics (trailer detection, priority tiers) can still mis-order unusual pages; `--limit` and candidate inspection help.

**Mitigation.** Try `yt-dlp` (auto mode) on known hosts, inspect static candidates, look for direct press-kit URLs, or install a non-stealth optional backend and use `--render` expressly. Details: [optional-browser.md](../skills/source-anything/references/optional-browser.md).

## 5. Licence signals are structured evidence, not clearance

**What it records.** Entries include `license`, `license_url`, `license_spdx`, `license_label`, `license_display`, `license_scope`, `license_confidence`, `license_source`, `license_reason`, `license_rights_basis` and `license_signals`. Creative Commons/CC0/PDM strings are normalized when unambiguous (versionless as e.g. `CC-BY`); other terms stay raw with `spdx: null`. Scope separates media-level, page-level, platform-metadata and unknown; an external embedded player's page-level licence link never replaces the player's own signal. Source-page rights evidence is parsed separately from player/platform metadata: Wikimedia Commons licence/PD template markup and page-rights text, Library of Congress rights statements, generic page rights statements and explicit uploader-description statements record `rights_basis` (`uploader-platform`, `underlying-work`, `page` or `unknown`) and stay secondary. `inspect` surfaces the yt-dlp platform signal at top level when the page has none and merges secondary signals; legacy `license` strings include an `Also recorded (secondary)` summary and `CREDITS.md` marks underlying-work rights.

**Limits.**

- Normalization covers Creative Commons/CC0/PDM plus YouTube/NASA labels; stock, editorial, press-kit and custom licences remain raw text. Supported source-page patterns are heuristic (Wikimedia Commons templates/page rights, LoC statements, generic page statements, explicit yt-dlp description phrases); JS-rendered text, PDFs, images, video/audio speech and unlisted licence schemes are not analysed.
- Platform metadata (yt-dlp CC flags) is uploader/platform-declared and unverified; page-text fallback (visible CC URL without `rel="license"`) is low-confidence page-level evidence and can still pick up a footer link. NASA's signal is a general-policy link. Negative guards reduce public-domain false positives but cannot prove ownership, and a page-level work rights statement does not by itself cover an embedded third-party player asset.
- A detected licence link or public-domain statement does not prove the linked terms cover the specific clip or that the uploader owns it. Codes do not enforce NC/ND/SA or editorial-only conditions; they record them so the user can decide.

**Mitigation.** Read the evidence/scope/confidence, open the source page, and verify. See [rights.md](../skills/source-anything/references/rights.md) for the schema, mapping table and sport/editorial notes; never call an asset cleared without evidence.

## 6. YouTube, yt-dlp and platform dependence

**What it does.** yt-dlp flat search powers YouTube discovery; downloads and page fallbacks use yt-dlp. If missing, `sa.py` downloads the official release binary, verifies its SHA-256 against `SHA2-256SUMS`, and installs it to `~/.cache/source-anything/bin/` (disable with `--no-install` / `SOURCE_ANYTHING_NO_INSTALL=1`; `YT_DLP` strict override; `SOURCE_ANYTHING_CACHE` cache override).

**Limits.** YouTube changes break older yt-dlp builds; 403s, bot checks, geo-blocks and format changes happen. Search and some downloads can be slow (deep mode adds one metadata/subtitle call per finalist). Playlists are not expanded. `sa.py` does not use cookies, modified clients or proxies. Downloading does not grant a licence or override platform terms.

**Mitigation.** Keep yt-dlp current (`doctor`; `doctor --install`), retry later or fall through candidates, use `--no-install`/manual `YT_DLP` in locked-down networks, and verify platform terms yourself.

## 7. ffmpeg/ffprobe, codecs and download caveats

- **With ffmpeg** (`PATH`, never auto-installed): yt-dlp prefers H.264 (avc1) + AAC (m4a) in MP4 up to `--max-height`, with safe selector fallbacks; merged output is MP4. `ffprobe` records `duration`, `video_codec`, `audio_codec`, `container`, `editor_ready` and `codec_note`. **Without ffmpeg:** single-file format only, no H.264 preference/codec fields, no `--section`, no `--transcode`.
- **Trade-off:** H.264 is preferred over resolution; if a site offers only low-res H.264 while VP9/AV1 goes higher, the lower-res H.264 is chosen. `--transcode h264` (off by default, needs ffmpeg + ffprobe, lossy libx264 CRF 18/AAC 192k) can convert non-editor-ready files; failure keeps the original and records `transcode_failed`.
- **`--max-duration`:** `find` defaults to 1800 s (auto-download guardrail) and skips over-long candidates before download, reporting duration/limit reason and suggesting a higher cap or `--section`; `download` defaults to 0 (off) for explicit URLs and enforces it through yt-dlp metadata and post-download probing. Both accept `0` for unlimited. Direct-download duration limits and `--section` clip-length verification need ffprobe; without it they cannot be enforced. Chunked responses without length/range headers cannot reveal a silent early close.
- **`--max-mb`:** defaults to 0 (unlimited) on both commands; applies to direct and yt-dlp paths; direct downloads count resume offsets/totals and stream bytes; oversized files and partials are removed. Limit errors never fall back to another downloader and suggest raising the cap or using `--section`.
- **Resume/retries and rate limits:** direct downloads use deterministic names and HTTP Range resume of a valid `.part`, with retries on transient network/408/425/429/5xx errors; servers that ignore Range cause a clean restart; corrupted parts are discarded. Direct media uses a descriptive non-browser User-Agent (`SOURCE_ANYTHING_CONTACT`/`SOURCE_ANYTHING_WEB_UA` overrides); `Retry-After` is honoured with bounded waits (30s cap) and jitter, and longer rate-limit waits stop immediately with a clean rate-limited error instead of hammering. yt-dlp download failures get one bounded retry for transient 403/408/425/429/5xx/network errors; login/challenge/unsupported-URL errors are not retried.
- **`--section`** applies to the yt-dlp path, re-encodes with forced keyframes and needs ffmpeg. Direct media URLs reject HTML/text/JSON error bodies and never fetch HLS/DASH manifests directly.

**Mitigation.** Install ffmpeg/ffprobe and run `sa.py doctor`; use `--transcode h264` when an editor requires H.264/AAC; raise or drop caps for full-size files. Details: [download-reliability.md](../skills/source-anything/references/download-reliability.md).

## 8. Evals, CI and what is actually measured

- **Unit/integration tests:** offline suite (`python3 -m unittest discover -s tests`) covers CLI, research, verification, open search, embedded extraction, optional render adapters (mocked), downloads (local servers/fake yt-dlp), licence signals, manifests, evals and docs consistency. Local loopback fixtures only; no external network required.
- **Evals:** `evals/` contains 82 cases across sports, launches, archives, people, products, places, non-English queries, no-result queries, embedded pages, downloads and offline research-guard/licence-order/quality-filter/confidence-gate regressions. `scripts/run_evals.py` runs an offline fixture regression (hand-authored mock results — **not a live quality claim**) and an opt-in, metadata-only live baseline.
- **Live baseline is small and volatile.** The refreshed 10-case live sample (generated 2026-12-21 21:40 UTC at commit `bf0873b`; see `evals/live-report.md`) measured top-3 usable 100.0% (9/9), wrong-entity 10.0% (1/10), graceful no-result 0/1, behaviour pass 90.0% (9/10), mean latency ~14.4 s, with one Openverse 429. Earlier same-day runs varied widely (top-3 9/9, 9/9 and 8/9; wrong-entity 1/10–2/10; graceful no-result 0/1 or 1/1; source errors 1–5; mean latency 5.7–7.7 s pre-merge and 14.4–14.6 s on this build). Search ranking, upstream rate limits and network latency drive the differences. A fictional no-result query still returned a real ICC 2015 highlight and needs human/agent filtering.
- **Scorer limits:** keyword/alias/forbidden heuristic over title/snippet only; newer guard checks read fixture/candidate metadata (research entity/candidates, licence class, height/quality terms, confidence) rather than frames, and have no visual quality or duration judgement. Offline numbers must never be presented as live quality.
- **CI:** `.github/workflows/ci.yml` runs on GitHub-hosted Ubuntu 24.04, macOS and Windows with Python 3.9/3.12/3.14: unit tests, `py_compile` of all scripts, `check_docs.py`, offline evals with loopback fixture checks and thresholds. `live-evals.yml` is manual/weekly, no secrets. Windows skips 35 POSIX-only fake-tool unit tests and the fake-tool section fixture check; its offline eval still passes (78/81 behaviour evaluated, thresholds met). The workflow matrix has passed on GitHub-hosted runners and is re-run on every push; the scheduled/manual live workflow was not triggered.

**Mitigation.** Run `scripts/check_docs.py` and `scripts/run_evals.py --check-fixtures` before merging; add cases/recipes for failures you observe; treat all live metrics as dated snapshots.

## 9. Platform and testing status

| Area | Status in this build (2026-12-22, Linux environment) |
|---|---|
| Linux, Python 3.14.10 | 505 unit tests pass; docs checks 6/6; offline fixture checks pass and bounded live evals ran locally (reports in `evals/`); live smokes for research, verification, downloads and codec fields passed. GitHub-hosted Ubuntu 24.04 also passed Python 3.9, 3.12 and 3.14. |
| Python 3.9 / 3.12 | 505 unit tests pass under `uv run --no-project --python 3.9` and `--python 3.12` on Linux (2026-12-22); scripts target 3.9+ stdlib syntax. |
| `yt-dlp` | 2026.12.12 from `/tmp/yt-dlp` via `YT_DLP`; auto-install + SHA-256 verification was exercised live on Linux. |
| `ffmpeg` / `ffprobe` | 9.1 on `PATH`; H.264/AAC selection, codec fields, `--section`, `--max-duration` and `--transcode h264` verified live for supported paths. |
| Optional render backends | Neither backend is bundled; adapters/missing-backend errors are mocked in tests. Normal Obscura v0.2.9 Linux CLI was smoke-tested once manually on `example.com`; no Playwright or live JS-player/media capture test. |
| macOS / Windows | CI passed on GitHub-hosted macOS and Windows for Python 3.9, 3.12 and 3.14 (Windows skips 35 POSIX-only fake-tool tests and the section fixture; 78/81 behaviour evaluated). No local macOS/Windows execution in this build. |
| Live sources | YouTube, Wikimedia Commons, Openverse, Internet Archive, NASA, Wikipedia and Wikidata reachable but variable: Openverse 429, Wikimedia busy errors, YouTube 403s, Archive latency. |

**Mitigation.** Run `sa.py doctor` first; report platform bugs with command, Python version, OS and full error. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## 10. Scope notes

- **Sourcing, with optional single-file transcode.** Source Anything does not assemble edits, caption, storyboard or publish. `--transcode h264` converts an individual download when requested.
- **Manifest writes** happen after every successful download, are atomic (temp file + replace), and update an existing entry for the same file instead of duplicating it; non-conforming existing `sources.json` is backed up to `sources.json.bak`; custom top-level fields are preserved. `project` defaults to the subject/first item title (or `--project-name`) rather than the output folder basename. The output folder must be writable.
- **Error UX and filenames:** errors are concise one-line summaries by default (`SOURCE_ANYTHING_VERBOSE=1` adds raw stderr/tracebacks); login/sign-in/account/challenge URLs are skipped and reported, never followed; repeated research page errors are grouped. Generated filenames normalize fullwidth/awkward punctuation and add ` (2)` on collisions.
- **Timeouts/caps:** yt-dlp downloads time out after 900 s; research requests use ~10 s timeouts and byte caps (sitemaps 1 MB, feeds/XML 2 MB, HTML 2.5 MB); static HTML fetch caps at 5 MB; direct/API fetches use 20–30 s socket timeouts. Playlists are not expanded.
- **Language coverage:** docs and playbooks are English; open-search has multilingual stopwords and optional langlink expansion, but league/women's/non-English source coverage is uneven and grows through contributions.
- **Docs drift:** source directories were checked 2026-12-21; APIs and sites change. Update the reference and checked date when you find drift.

If a limit here blocks real work, open an issue with the command and what happened.

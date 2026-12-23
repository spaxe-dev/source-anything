# Open-web discovery (`sa.py discover`)

Source Anything's fixed source lanes (YouTube, Wikimedia Commons, Openverse, Internet Archive, NASA, optional stock) and official-site probing are strong for known subjects, but obscure media often lives on a personal archive, a museum page, an old blog, a niche forum or a regional site that no fixed API covers.

`sa.py discover` is the open-web lane. It combines **the host agent's own web search** (recommended, no keys) or an optional configured search provider with a bounded, robots-respecting crawler that extracts embedded/direct media (JSON-LD `VideoObject`, `<video>/<source>`, HLS/DASH, player configs, YouTube/Vimeo iframes, oEmbed, feed enclosures, video sitemaps and relevant image links), applies page/link/image topic gating and ranks video/player candidates above images.

It is discovery and evidence collection, not a licence or clearance. Pass ranked candidate URLs to `sa.py download`, `sa.py inspect` or `sa.py preview`, inspect contact sheets and source pages, and let the user decide rights.

## Two ways to search the open web

### 1. Host-agent search + `discover` (no API keys, recommended)

Most coding agents already have a web-search tool or browser. Use it as the wide-net search engine, then hand result URLs to `sa.py discover` to crawl/extract/rank them.

```text
Agent web-search queries (examples):
  "<exact obscure subject>" footage
  "<subject>" "archive" OR "newsreel" OR "restoration" OR "raw" OR "outtake"
  "<local-language name>" video archive
  site:archive.org "<subject>"
  site:vimeo.com "<subject>"
  site:dailymotion.com "<subject>"
  "<subject>" filetype:mp4 OR filetype:webm OR filetype:mov
  "<subject>" "press kit" OR "b-roll" OR "media" OR "download"
```

Save the result URLs (or paste the whole search answer into a text file — URLs, Markdown links and JSON search output are parsed) and run:

```bash
python3 skills/source-anything/scripts/sa.py discover "obscure subject 1920s archive" \
  --url-file search-results.txt --depth 1 --max-pages 15 --delay 0.25 --json
```

Or pass a few URLs directly:

```bash
python3 skills/source-anything/scripts/sa.py discover "obscure subject" \
  --url "https://example.org/collection/page" \
  --url "https://museum.example.net/restoration" \
  --render --max-pages 10
```

`sa.py discover` fetches those pages (and relevant one-hop links by default), extracts media candidates, and ranks them. `find` itself cannot call your host agent's search tool; the agent performs the search step and passes URLs with `--url` / `--url-file`.

### 2. Configured search provider (CLI can search by itself)

If you configure an optional search provider, `discover` expands a query into multiple search queries and collects results directly:

| Provider | Environment variables (or project `.env`) | Notes |
|---|---|---|
| SearXNG | `SOURCE_ANYTHING_SEARXNG_URL` (base URL with JSON API enabled) | Self-hosted or trusted instance; no hosted API key. |
| Brave Search | `SOURCE_ANYTHING_BRAVE_API_KEY` or `BRAVE_API_KEY` | Official API key. |
| Tavily | `SOURCE_ANYTHING_TAVILY_API_KEY` or `TAVILY_API_KEY` | Official API key. |
| Google Programmable Search | `SOURCE_ANYTHING_GOOGLE_CSE_KEY`/`GOOGLE_CSE_KEY` **and** `SOURCE_ANYTHING_GOOGLE_CSE_CX`/`GOOGLE_CSE_CX` | Custom Search JSON API key + search engine ID (cx). |
| Bing Web Search | `SOURCE_ANYTHING_BING_API_KEY` (or `BING_SEARCH_V7_SUBSCRIPTION_KEY`/`BING_API_KEY`; optional `SOURCE_ANYTHING_BING_URL`) | Official Azure Bing key. |
| Mojeek | `SOURCE_ANYTHING_MOJEEK_API_KEY` (or `MOJEEK_API_KEY`; optional `SOURCE_ANYTHING_MOJEEK_URL`) | Mojeek JSON API. |
| Marginalia | `SOURCE_ANYTHING_MARGINALIA_URL` (default public search URL) and/or `SOURCE_ANYTHING_MARGINALIA_API_KEY` | Independent small-web index API; configurable base URL. |
| Common Crawl index | `SOURCE_ANYTHING_COMMONCRAWL_INDEX` or `COMMONCRAWL_INDEX` | Index collection name (e.g. `CC-MAIN-2025-30`); queries the URL index with 200-status filter. |
| GDELT DOC 2.0 | `SOURCE_ANYTHING_GDELT=1` or explicit provider selection | Keyless news/article index (ArtList JSON). |
| Aggressive HTML fallback | `source --aggressive` CLI opt-in (optional `SOURCE_ANYTHING_AGGRESSIVE_SEARCH_URL`, default public HTML endpoint) | **Never auto-selected.** Best-effort public search-result HTML fallback when no provider is configured; search-engine terms/risk are the user's; no challenge/login bypass. |
| Selection | `SOURCE_ANYTHING_SEARCH_PROVIDER=auto` (default), `searxng`, `brave`, `tavily`, `google_cse`, `bing`, `mojeek`, `marginalia`, `commoncrawl`, `gdelt`, `aggressive` or `none` | Default auto picks the first configured in SearXNG → Brave → Tavily → Google CSE → Bing → Mojeek → Marginalia → Common Crawl → GDELT order. |

`discover` reads these variables from the environment and, when unset, from a project `.env` in the current directory (existing environment values win; only these known search-provider names are loaded; values are never printed or echoed in errors; `.env` is in `.gitignore`). `sa.py doctor --check-search` (with `--json`) lists every provider, whether it is configured, the exact env-var names and the active selection without printing secret values. The no-provider `discover` error likewise prints the exact env-var names and `doctor --check-search` hint. GDELT is keyless but opt-in (`SOURCE_ANYTHING_GDELT=1` or explicit provider selection); the aggressive HTML fallback is never auto-enabled.

```bash
export SOURCE_ANYTHING_SEARXNG_URL="https://searx.example.org"
python3 skills/source-anything/scripts/sa.py discover "rare 1906 earthquake film" --queries 3 --limit 15 --json
```

When a query is present, `discover` expands it into up to `--queries` variants (the raw query plus video/media-biased variants) and calls the provider. Provider results are deduplicated, keep provider/query/rank/engine attribution, and become seed pages/direct media candidates. **Query recipes** append standard operators: `--site DOMAIN` (`site:`, rotated when repeatable), `--filetype EXT` (`filetype:mp4 OR filetype:webm`, repeatable/comma-separated), `--after DATE`/`--before DATE` (`after:`/`before:`) and `--lang CODE` (`lang:`); operator support varies by provider. No search-engine HTML is scraped by default: you supply a provider or use the host agent's search tool. `--aggressive` is an explicit opt-in best-effort HTML fallback when no provider is configured (the user accepts search-engine terms risk; challenges/logins are never bypassed; an anti-bot/202/empty page is reported as an error, not bypassed). Without a provider, supplied URLs or `--aggressive`, `discover` exits with guidance listing exact env vars instead of pretending to search the web.

## What `discover` crawls and extracts

For each seed (provider hit, `--url`, or `--url-file` entry):

- **Direct media / stream URLs** (`.mp4`, `.webm`, `.mov`, `.mkv`, `.avi`, `.m3u8`, `.mpd`, audio, images, …) become candidates, are **validated** with a bounded HEAD request then a tiny `Range: bytes=0-0` GET fallback (timeout capped, at most 30 direct/stream candidates per run), and are listed, not downloaded. A 2xx/206 with a matching media `Content-Type` (or stream extension with a plausible stream/plain type, or generic octet-stream with a media extension) stays; HTTP errors, HTML/text pages and kind mismatches move to `skipped` with `source: "validation"` and the probe evidence in `validation`. Validation marks are attached as each candidate's `validation` object.
- **Iframe / embed / player candidates** get a bounded GET availability probe (up to 20 per run, small HTML body cap). The result is stored as `availability` plus `validation` (`status`: `available`, `blocked`, `login_gated`, `not_found`, `error` or `not_checked`; with HTTP status/content-type/final URL/reason and `challenge` flag). HTTP 401/login redirects become `login_gated`; 403/407/429/451, HTTP 202 or Cloudflare/bot-challenge HTML become `blocked`; blocked/login-gated/not-found players stay in the candidate list as leads with `downloadable: false` and a note (never moved to `skipped` as if they did not exist, never bypassed). A reachable self-hosted `/embed/` HTML page is inspected once for nested media (`discovered_via: "embed_page"`, `resolved_from_embed_page`), which joins the normal direct/stream validation pass. Within the video/player group, validated direct/stream candidates rank first, then reachable players, then unvalidated/blocked players (`_video_validation_tier`).
- **Player links** (YouTube/Vimeo/Dailymotion/Twitch/etc. single videos, social reels/posts) become `embed` candidates. Channel/profile pages are not treated as media. Archive.org `/details/<identifier>` pages are crawled as HTML so their embedded/download media is extracted; `/details/<identifier>/<file>.mp4` is never promoted to a direct file, and `/embed/<identifier>[/<file>]` becomes an `iframe` lead. Archive `/download/<identifier>/<file>` variants of the same base file (e.g. `_512kb`, `.ogv`/`.mp4` derivatives) are merged into one candidate with `variants`, `archive_identifier` and `archive_file`. During validation, if the primary Archive file is dead, a live variant is promoted and the dead URL is recorded in `skipped`.
- **HTML pages** are fetched with a descriptive User-Agent and parsed with `embed.extract_embedded()` (Open Graph/Twitter video meta, JSON-LD `VideoObject` `contentUrl`/`embedUrl`, `<video>/<video-js>/<source>`, HLS `.m3u8`/DASH `.mpd` streams, JWPlayer/video.js/Brightcove configs, nested JSON configs, inline scripts, iframes, blob/MSE detection), `research.parse_html()` (links/feeds/sitemaps), a meta extractor (title/description/og:site_name/og:image) and oEmbed discovery (`<link rel="alternate" type="application/json+oembed">`; one bounded oEmbed fetch per page turns its `html`/`url` fields into candidates). **Page-level topic gating** compares title, meta description and visible body text against the query's primary subject terms (generic media words like film/footage/video ignored): pages matching fewer than 60% (at least 1 for ≤2 terms) are recorded with `topic_relevant: false`, added to `skipped` with `source: "relevance"` and not crawled further. This rejects off-topic posts, site homepages and featured-image galleries before their media gets ranked.
- **Images:** non-icon `<img>` tags (including `srcset`/lazy `data-src`) with image extensions are collected only when the image's own URL/alt text matches a primary query subject term (and the page is topic-relevant; homepages are skipped for images); UI images, icons, badges, `/images/cc/` and licence badge paths, thumbnails, sprites and trackers are filtered. Videos, streams and player iframes always rank above images (`_media_group_rank`), and `--kind`/`--media` filters candidates to `video`, `image`, `audio` or `all`.
- **Relevant links** are followed up to `--depth` hops (default 1) with subject-term relevance scoring, dedupe and page budget. A link is queued only when its own anchor text/URL contains enough primary subject terms (60%, at least 1 for ≤2 terms) and passes the score gate; site homepages/roots, taxonomy/list pages (`/category/`, `/tag/`, `/author/`, `/events/`, pagination), share/nav links, feed endpoints and WordPress boilerplate (`hello-world`, `lorem-ipsum`/lorem placeholder posts, sample/test posts) are skipped. By default strongly relevant cross-site links may also be fetched; `--same-site` restricts following to the seed's site. Feed/sitemap child pages are queued with their own `kind`, and queued links are prioritised by anchor/URL query relevance. Explicit feed/sitemap links declared by a fetched page are queued even at `--depth 0`; they do not consume HTML page slots and are bounded by their separate endpoint budgets.
- **RSS/Atom feeds** linked from pages (except comments feeds, independent of `--depth`) or supplied as seeds are fetched with a separate **feed endpoint budget** (up to 8 per run); they do not consume `--max-pages` HTML page slots. Feed enclosures become media candidates, boilerplate/irrelevant item pages are filtered, and relevant item pages are prioritised by relevance.
- **XML sitemaps** (`<link rel="sitemap">`, independent of `--depth`, or seed sitemap URLs, including sitemap indexes) use a separate **sitemap endpoint budget** (up to 5 per run, child indexes included); they do not consume `--max-pages` HTML slots. Direct media URLs, standard video sitemap entries (`<video:video>` `title`/`content_loc`/`player_loc`/`description`) and relevant matching page URLs become candidates (`discovered_via: "sitemap_video"` for video entries).
- **Optional `--render`:** JS-only/MSE pages (or pages with no static candidates) can be rendered with an optional user-installed Playwright or Obscura backend (`--render-backend auto|playwright|obscura`). Renderers are never auto-installed; no stealth, logins, cookies or challenge bypass is used. Rendering errors are recorded and the crawl continues.

Each page/feed/sitemap fetch is preceded by a cached `robots.txt` check (disallowed paths are skipped; origins with missing/blocked robots rules are skipped conservatively), a per-host delay (`--delay`, default 0.25 s), bounded response sizes, and challenge/login detection. HTTP 401/403/407/429/451 responses are reported as blocked and never bypassed; redirects to logins are skipped. Plain `http://`/`https://` only — legacy `ftp://` links are not fetched.

## Flags

| Flag | Default | What it does |
|---|---|---|
| `sa.py discover QUERY ...` | — | Subject/query used to expand provider searches and rank/filter pages, links and candidates. Optional when `--url`/`--url-file` seeds are supplied. |
| `--url URL` | — | Seed page or media URL from your own web search; repeatable. Invalid/non-http(s) URLs are reported. |
| `--url-file PATH` | — | File (repeatable) containing one URL per line, pasted text/search results with URLs, Markdown links, or JSON results. `-` reads stdin. Relative paths inside a file are resolved safely. |
| `--limit N` | `15` | Max web-search results to collect (`1-50`), spread across expanded queries. Also caps provider results. |
| `--queries N` | `3` | Number of provider query expansions (`1-4`): raw query, quoted + media terms, mp4/archive terms, raw/b-roll terms. |
| `--kind KIND` / `--media KIND` | `all` | Only return `all`, `video` (direct video, HLS/DASH streams, iframes/players), `image` or `audio` candidates. |
| `--site DOMAIN` | — | Query recipe: append `site:DOMAIN` (repeatable; rotated across query variants). |
| `--filetype EXT` | — | Query recipe: append `filetype:EXT` OR list (repeatable/comma-separated). |
| `--after DATE` / `--before DATE` | — | Query recipes: append `after:` / `before:` date operators (provider-dependent). |
| `--lang CODE` | — | Query recipe: append `lang:CODE` (provider-dependent). |
| `--aggressive` | off | Explicit opt-in HTML search fallback when no provider is configured (best-effort public search-result HTML; terms risk is the user's; no challenge/login bypass; anti-bot/empty responses are reported). |
| `--preview N` | `0` | One-command handoff: after discovery, run real-frame preview/contact-sheet extraction for the top N eligible validated video/stream candidates (`0-10`). Results are under `handoff.previews`; previews are written to `<out>/previews`. |
| `--download N` | `0` | One-command handoff: download the top N eligible validated video/stream candidates (`0-10`) via `download_any` into `<out>/downloads`; records `handoff.downloads`, writes `sources.json`/`CREDITS.md`, and attaches visual evidence when ffmpeg/ffprobe are available. |
| `--out DIR` | `discover-out` when handing off | Output root for `--preview`/`--download` (`<DIR>/previews`, `<DIR>/downloads`); ignored for discovery-only runs. |
| `--max-pages N` | `15` | Max HTML pages to fetch (`1-40`). Direct media seeds don't consume HTML fetches; feeds and sitemaps have separate endpoint budgets (8 feeds, 5 sitemaps), and up to 30 direct/stream candidates plus 20 iframe/player candidates are validated. Remaining queued URLs are reported under `skipped`. |
| `--depth N` | `1` | Follow relevant links from seeds up to N hops (`0-2`). Explicit feed/sitemap links declared by fetched pages are queued regardless of depth and fetched within their separate endpoint budgets. |
| `--same-site` | off | Follow only links within the same registrable site as the referring page. By default strongly relevant cross-site pages are also eligible. |
| `--render` | off | Render JS-only pages with an optional browser backend (Playwright or Obscura; user-installed, never auto-installed). |
| `--render-backend NAME` | `auto` | Optional render backend: `auto`, `playwright` or `obscura`. |
| `--no-provider` | off | Skip the configured search provider; crawl only `--url`/`--url-file` seeds. |
| `--timeout SECONDS` | `15` | Per-request timeout. |
| `--delay SECONDS` | `0.25` | Minimum delay between requests to the same host; `0` disables (not recommended outside tests). |
| `--json` | off | Emit machine-readable JSON instead of Markdown. |

## JSON output

```json
{
  "query": "rare film",
  "provider": {"name": "searxng", "configured": true, "enabled": true, "queries": [...], "results_count": 12, "errors": [], "note": null},
  "seeds": [{"url": "...", "title": "...", "snippet": "...", "source": "provider|url|url_file", "provider": "...", "provider_queries": [...]}],
  "pages": [{
    "url": "...", "final_url": "...", "status": 200, "content_type": "text/html", "depth": 0,
    "kind": "page|feed|sitemap|media", "title": "...", "description": "...", "site_name": "...",
    "rendered": false, "needs_render": false, "embedded_candidates": 2, "links_found": 30,
    "links_queued": 4, "candidate_urls": ["..."], "provider": {"query": "...", "rank": 1, "engine": "..."},
    "topic_relevant": true, "topic_hits": ["..."], "topic_required": 2, "oembed_urls": ["..."]
  }],
  "candidates": [{
    "rank": 1, "url": "https://cdn.example.org/clip.mp4", "kind": "direct|stream|iframe|embed|player_page",
    "media_kind": "video|audio|image|document", "extension": ".mp4", "downloadable": true,
    "title": "...", "confidence": 0.71, "score": 5.8,
    "discovered_via": "embedded|link|img|feed_media|sitemap_media|sitemap_video|oembed|embed_page|provider_result|seed",
    "evidence": "embedded: og:video", "reason": "embedded: og:video; matched query terms: ...",
    "page_url": "https://example.org/page", "page_title": "...", "page_origin": "https://example.org",
    "matched_terms": ["..."], "media_terms": ["..."], "provider_query": "...", "provider_rank": 1,
    "provider_engine": "...", "note": null,
    "availability": "available|blocked|login_gated|not_found|error|unvalidated",
    "validation": {"status": "valid|invalid|not_checked|available|blocked|login_gated|not_found|error", "ok": true, "method": "HEAD|GET range|GET",
                   "http_status": 200, "content_type": "video/mp4", "final_url": "...", "reason": "...", "challenge": false},
    "also_found_on": ["..."], "also_found_via": ["..."],
    "variants": [{"url": "https://archive.org/download/id/file.ogv", "extension": ".ogv", "media_kind": "video", "discovered_via": "link"}],
    "archive_identifier": "id", "archive_file": "file"
  }],
  "errors": [{"source": "fetch|provider|render|parse|robot", "url": "...", "message": "..."}],
  "skipped": [{"url": "...", "source": "seed|link|robots|content_type|budget|validation|relevance|oembed", "reason": "...", "validation": {"...": "..."}}],
  "stats": {"provider_results": 12, "seed_urls": 12, "pages_fetched": 7, "html_pages_fetched": 4,
            "feed_endpoints_fetched": 1, "sitemap_endpoints_fetched": 1, "pages_queued_left": 3,
            "validated_direct_candidates": 3, "validation_invalid": 1, "validation_not_checked": 0,
            "validated_player_candidates": 2, "player_validation_blocked": 1, "player_validation_not_checked": 0,
            "embed_pages_inspected": 1, "embed_page_candidates": 2,
            "pages_irrelevant": 1, "filtered_by_kind": 0, "oembed_endpoints_fetched": 1,
            "media_candidates": 8},
  "limits": {"search_limit": 15, "queries": 3, "max_pages": 15, "depth": 1, "same_site_only": false, "timeout": 15, "delay": 0.25, "render": false, "kind": "all", "sites": [], "filetypes": [], "after": null, "before": null, "lang": null, "aggressive": false, "truncated_candidates": 0},
  "handoff": {"out_dir": "/abs/discover-out", "selected": [{"url": "...", "kind": "stream", "media_kind": "video", "validation": {"...": "..."}}], "preview_dir": "/abs/discover-out/previews", "previews": [{"target": "...", "error": null, "contact_sheet": "...", "visual": {"...": "..."}}], "download_dir": "/abs/discover-out/downloads", "downloads": [{"url": "...", "path": "...", "entry": {"...": "..."}}], "errors": [], "manifest": "...", "credits": "..."},
  "note": "Open-web discovery lists candidates only; ..."
}
```

Candidates are ranked first by media group (video/player/streams → audio → images → other, so videos/iframes outrank images), then validation tier inside the video group (validated direct/stream → reachable iframes/players → unvalidated iframes → blocked/login-gated players), then heuristic score (media kind/base evidence + media terms + query-token matches), and assigned `confidence` (`0.22 + 0.085 × score`, bounded 0.10–0.96). Duplicates (same normalized URL) are merged with `also_found_on`/`also_found_via`; Archive derivative URLs are merged via `variants`/`archive_identifier`/`archive_file`. Direct/stream candidates carry `validation` from bounded HEAD/GET-range probes; iframe/player candidates carry `availability` + `validation` from bounded GET probes and blocked/login-gated ones remain downloadable-false leads. `pages[].candidate_urls` lists media candidates found on each page (embedded/linked), and `pages[].embedded_candidates` counts embedded/media-tag candidates before link dedupe.

**Schema note:** `discover` candidates are discovery-stage records (`kind`, `media_kind`, `extension`, `discovered_via`, `evidence`, `validation`, …). They are intentionally **not** the same schema as `find` candidates (which add `id`, `channel`, `quality`, `confidence` from verification scoring, `auto_download`, etc.); pass discovered URLs to `preview`/`inspect`/`download` rather than treating discovery confidence as verification confidence.

## Workflow after discovery

1. Read the ranked candidates; inspect `found on`/`page_url`, `evidence`, `reason` and provider snippet.
2. Re-run `discover` with more focused query terms, `--depth 2`, `--max-pages`, `--render`, or additional URLs from another agent web-search query if the tail is still uncovered.
3. For promising candidates, run `sa.py download URL --out footage/<name>` (or `inspect`/`--render` for JS players), then `sa.py preview`/review the real-frame contact sheet and record a visual verdict with `sa.py review`. Or add `--preview N --download N --out DIR` to `discover` for a one-command handoff of the top eligible validated candidates (HLS/DASH streams included; full preview/download of streams needs ffmpeg/yt-dlp, while direct MP4 handoff works without them).
4. Verify licence/rights evidence on the page (the page is still the source of truth; see [rights.md](rights.md)) and keep provenance in `sources.json`/`CREDITS.md`.

## Limits (read this)

- **Not a complete web index.** Coverage is whatever your host agent's search/provider returns plus bounded pages you feed it. Source Anything does not scrape Google/Bing/DuckDuckGo by default and does not have a bundled web index. `--aggressive` is an explicit opt-in HTML search fallback when no provider is configured; it is best-effort, subject to provider page markup/terms, and never bypasses challenges or logins.
- **Bounded crawl, not a site mirror.** Defaults allow 15 HTML page fetches and 1 hop, plus separate small capacities for feeds (8) and sitemaps (5), up to 30 bounded direct/stream validations and 20 player validations; use `--max-pages 40 --depth 2` for harder hunts, but crawls remain finite. Pages/levels outside the budget are listed in `skipped`. Boilerplate/UI filtering and relevance scoring are heuristic and can miss a relevant page or drop a low-information path.
- **Search provider optional.** Without a configured provider, supplied URLs or `--aggressive`, there is no search. `--url-file -` accepts host-agent search output (plain text, Markdown, or JSON). `--help`, the no-provider error and `sa.py doctor --check-search` list exact env-var names and configured/unconfigured status without printing secrets; GDELT is keyless but opt-in. Extended provider configs/keys (Google CSE, Bing, Mojeek, Marginalia, Common Crawl, GDELT) are parsed/tested with mocked HTTP here; live keys were not available in this environment. `--preview`/`--download` handoff for HLS/DASH streams requires ffmpeg/yt-dlp (direct MP4 downloads work without them); `--aggressive` can hit anti-bot/202 pages, which are reported as errors and not bypassed.
- **Public pages only, robots/challenge aware.** No login, paywall, cookies, stealth, CAPTCHA or DRM bypass; robots-disallowed paths and blocked origins are skipped and reported. HTTP 403/401/407/429/451 stop that request.
- **Static extraction plus optional render.** JS-only/encrypted MSE/DRM players may need `--render` (user-installed Playwright/Obscura) or fail; `--render` is not always available.
- **Social platforms are not crawled.** Direct single post/reel/video URLs from your search are mapped as candidates; profile/channel pages are not followed.
- **Search-provider API limits and terms apply.** Keys, quotas or instance policies of SearXNG/Brave/Tavily/Google CSE/Bing/Mojeek/Marginalia/Common Crawl/GDELT still govern requests; provider failures are surfaced per query and never sink the crawl.
- **Relevance gating, scoring and validation are heuristic.** Page topic gating requires title/description/body subject coverage (60%, min 1); link following requires subject terms in anchor/URL; images need their own URL/alt subject hit. This rejects most nav/homepage/featured noise but can drop an unusual valid page or miss a synonym/non-English term. A server can omit or mislabel Content-Type. Direct/stream validation checks content type/availability; player validation checks only HTTP reachability/login/challenge markers and optionally one level of static embedded media on self-hosted `/embed/` pages — it cannot prove an iframe will play (JS/MSE/geo/DRM may still block it), nor identity, frame content or licence. Blocked/login-gated players stay listed as leads and are never bypassed. Use more queries and URLs rather than trusting rank alone; visual/identity verification is still separate (`preview`/`review`).
- **No licence clearance.** Discovery only lists URLs/pages. Rights evidence must still be checked at the source and the user makes the licensing call.

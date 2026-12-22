# Open-web discovery (`sa.py discover`)

Source Anything's fixed source lanes (YouTube, Wikimedia Commons, Openverse, Internet Archive, NASA, optional stock) and official-site probing are strong for known subjects, but obscure media often lives on a personal archive, a museum page, an old blog, a niche forum or a regional site that no fixed API covers.

`sa.py discover` is the open-web lane. It combines **the host agent's own web search** (recommended, no keys) or an optional configured search provider with a bounded, robots-respecting crawler that extracts embedded/direct media, player iframes, feed enclosures and in-page image links.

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
| Selection | `SOURCE_ANYTHING_SEARCH_PROVIDER=auto` (default), `searxng`, `brave`, `tavily` or `none` | Default auto picks the first configured in SearXNG → Brave → Tavily order. |

`discover` reads these variables from the environment and, when unset, from a project `.env` in the current directory (existing environment values win; only these known search-provider names are loaded; values are never printed; `.env` is in `.gitignore`).

```bash
export SOURCE_ANYTHING_SEARXNG_URL="https://searx.example.org"
python3 skills/source-anything/scripts/sa.py discover "rare 1906 earthquake film" --queries 3 --limit 15 --json
```

When a query is present, `discover` expands it into up to `--queries` variants (the raw query plus video/media-biased variants) and calls the provider. Provider results are deduplicated and become seed pages/direct media candidates. No search-engine HTML is scraped by Source Anything: you supply a provider or use the host agent's search tool. Without either, `discover` exits with guidance instead of pretending to search the web.

## What `discover` crawls and extracts

For each seed (provider hit, `--url`, or `--url-file` entry):

- **Direct media / stream URLs** (`.mp4`, `.webm`, `.mov`, `.mkv`, `.avi`, `.m3u8`, `.mpd`, audio, images, …) become candidates immediately; they are listed, not downloaded.
- **Player links** (YouTube/Vimeo/Dailymotion/Twitch/etc. single videos, social reels/posts) become `embed` candidates. Channel/profile pages are not treated as media. Archive.org item pages are fetched as HTML so their embedded/download media is extracted.
- **HTML pages** are fetched with a descriptive User-Agent and parsed with `embed.extract_embedded()` (Open Graph/Twitter, JSON-LD `VideoObject`, `<video>/<source>`, JWPlayer/video.js/Brightcove configs, inline scripts, iframes, blob/MSE detection), `research.parse_html()` (links/feeds/sitemaps) and a meta extractor (title/description/og:site_name/og:image).
- **Images:** non-icon `<img>` tags (including `srcset`/lazy `data-src`) with image extensions are collected as low-priority `direct`/`image` candidates when relevant to the query or clearly media-related; UI images, icons, badges, thumbnails, sprites and trackers are filtered.
- **Relevant links** are followed up to `--depth` hops (default 1) with a query/media-term relevance score, dedupe and page budget. By default strongly relevant cross-site links may also be fetched; `--same-site` restricts following to the seed's site. A link to another page is followed only when it passes the score gate; noise/navigation/share links are skipped.
- **RSS/Atom feeds** linked from pages (except comments feeds) are fetched at the same hop depth; feed enclosures become media candidates and relevant item pages can be followed.
- **XML sitemaps** (`<link rel="sitemap">` or seed sitemap URLs, including sitemap indexes) are parsed when a page exposes no embedded media; direct media URLs and relevant matching page URLs are queued within the page budget.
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
| `--max-pages N` | `15` | Max HTML/feed/sitemap URLs to fetch (`1-40`); direct media seeds don't consume fetches. Remaining queued URLs are reported under `skipped`. |
| `--depth N` | `1` | Follow relevant links from seeds up to N hops (`0-2`). Feeds/sitemaps are traversed at the same hop depth as the page that referenced them. |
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
    "links_queued": 4, "candidate_urls": ["..."], "provider": {"query": "...", "rank": 1, "engine": "..."}
  }],
  "candidates": [{
    "rank": 1, "url": "https://cdn.example.org/clip.mp4", "kind": "direct|stream|iframe|embed|player_page",
    "media_kind": "video|audio|image|document", "extension": ".mp4", "downloadable": true,
    "title": "...", "confidence": 0.71, "score": 5.8,
    "discovered_via": "embedded|link|img|feed_media|sitemap_media|provider_result|seed",
    "evidence": "embedded: og:video", "reason": "embedded: og:video; matched query terms: ...",
    "page_url": "https://example.org/page", "page_title": "...", "page_origin": "https://example.org",
    "matched_terms": ["..."], "media_terms": ["..."], "provider_query": "...", "provider_rank": 1,
    "provider_engine": "...", "note": null
  }],
  "errors": [{"source": "fetch|provider|render|parse|robot", "url": "...", "message": "..."}],
  "skipped": [{"url": "...", "source": "seed|link|robots|content_type|budget", "reason": "..."}],
  "stats": {"provider_results": 12, "seed_urls": 12, "pages_fetched": 7, "pages_queued_left": 3, "media_candidates": 8},
  "limits": {"search_limit": 15, "queries": 3, "max_pages": 15, "depth": 1, "same_site_only": false, "timeout": 15, "delay": 0.25, "render": false, "truncated_candidates": 0},
  "note": "Open-web discovery lists candidates only; ..."
}
```

Candidates are ranked by heuristic score (media kind/base evidence + media terms + query-token matches) and assigned `confidence` (`0.22 + 0.085 × score`, bounded 0.10–0.96). Duplicates (same normalized URL) are merged with `also_found_on`/`also_found_via`. These are discovery-confidence heuristics, not authenticity or quality proof. `pages[].candidate_urls` lists media candidates found on each page (embedded/linked), and `pages[].embedded_candidates` counts embedded/media-tag candidates before link dedupe.

## Workflow after discovery

1. Read the ranked candidates; inspect `found on`/`page_url`, `evidence`, `reason` and provider snippet.
2. Re-run `discover` with more focused query terms, `--depth 2`, `--max-pages`, `--render`, or additional URLs from another agent web-search query if the tail is still uncovered.
3. For promising candidates, run `sa.py download URL --out footage/<name>` (or `inspect`/`--render` for JS players), then `sa.py preview`/review the real-frame contact sheet and record a visual verdict with `sa.py review`.
4. Verify licence/rights evidence on the page (the page is still the source of truth; see [rights.md](rights.md)) and keep provenance in `sources.json`/`CREDITS.md`.

## Limits (read this)

- **Not a complete web index.** Coverage is whatever your host agent's search/provider returns plus bounded pages you feed it. Source Anything does not scrape Google/Bing/DuckDuckGo and does not have a bundled web index.
- **Bounded crawl, not a site mirror.** Defaults allow 15 page fetches and 1 hop; use `--max-pages 40 --depth 2` for harder hunts, but crawls remain finite. Pages/levels outside the budget are listed in `skipped`.
- **Search provider optional.** Without a configured provider or supplied URLs, there is no search. `--url-file -` accepts host-agent search output (plain text, Markdown, or JSON).
- **Public pages only, robots/challenge aware.** No login, paywall, cookies, stealth, CAPTCHA or DRM bypass; robots-disallowed paths and blocked origins are skipped and reported. HTTP 403/401/407/429/451 stop that request.
- **Static extraction plus optional render.** JS-only/encrypted MSE/DRM players may need `--render` (user-installed Playwright/Obscura) or fail; `--render` is not always available.
- **Social platforms are not crawled.** Direct single post/reel/video URLs from your search are mapped as candidates; profile/channel pages are not followed.
- **Search-provider API limits and terms apply.** SearXNG/Brave/Tavily keys or instance policies still govern requests; provider failures are surfaced per query and never sink the crawl.
- **Relevance scoring is heuristic.** A weird page can score high on media terms, an image can look like content, or a valuable page can be missed if link text/URL lacks query/media keywords. Use more queries and URLs rather than trusting rank alone. Visual/identity verification is still separate (`preview`/`review`).
- **No licence clearance.** Discovery only lists URLs/pages. Rights evidence must still be checked at the source and the user makes the licensing call.

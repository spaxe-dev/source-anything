# Research playbook: find the sources you did not know existed

Checked 2026-12-22. `sa.py research` and `sa.py find --research` exist for the case where the hard part is not downloading a clip but working out **where the subject's own sources live**. Give `research` a subject; it resolves the entity through keyless Wikipedia and Wikidata APIs, finds the official website, then probes that site for press rooms, newsrooms, media pages, sitemaps, RSS/Atom feeds, embedded media and official social/video profiles.

**Responsibility:** Source Anything is only a sourcing tool. It records licence signals and ownership leads; it grants no licence and does not decide permissions. The user is responsible for clearance and compliance. See [DISCLAIMER.md](../DISCLAIMER.md). Nothing here bypasses DRM, paywalls, logins, robots rules or bot challenges — blocked resources are reported and skipped.

Everything works with **zero API keys** and the Python 3.9+ standard library. An optional, environment-configured web search provider (SearXNG, Brave or Tavily) can add leads; it is skipped cleanly when not configured.

## 1. Commands and flags

```bash
# Resolve an entity and list official sources + page/media candidates
python3 skills/source-anything/scripts/sa.py research "Lewis Hamilton"
python3 skills/source-anything/scripts/sa.py research "Apollo 11" --limit 20 --json

# Run research in parallel with the normal find (YouTube + open sources)
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research

# ...and download up to N discovered research candidates, with provenance
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --download 2 --out footage/apollo11
```

| Command | Flag | Default | What it does |
|---|---|---|---|
| `research SUBJECT...` | `--limit N` | `12` | Maximum page/media candidates returned, clamped to 1–50. Sources and sites are not cut by this limit. |
| `research` | `--json` | off | Machine-readable payload on stdout. |
| `find SUBJECT...` | `--research` | off | Runs `research()` in parallel with YouTube and open-source search and adds a `research` section to JSON and Markdown. Without this flag `find` behaves exactly as before. |
| `find --research` | `--research-limit N` | `12` | Maximum research candidates (1–50) in the merged payload. |
| `find --research` | `--download N` | off | Existing flag: still downloads up to N YouTube candidates per angle, and now also downloads up to N **downloadable research candidates** through `download_any` (embedded extraction for pages, auto for direct media/embeds/streams). |
| `find --research` | `--out DIR` | `footage/<subject-slug>` | Output folder for downloads, manifest and credits. |

`research` never raises for network or API failures: every failure is recorded in `errors` and the remaining stages continue. `sa.py research` exits `1` when there are errors and nothing was found (for example no Wikipedia match, no provider, no sites), `2` for invalid input, `0` otherwise. In `find --research`, research errors are copied to the top-level `errors` list prefixed `research:<stage>` and rendered under "Notes and errors"; they are not duplicated inside the research section.

`research.py` can also be run standalone: `python3 skills/source-anything/scripts/research.py "Lewis Hamilton" --json`.

## 2. The research loop

1. **Resolve the entity.** Look up the exact subject as a Wikipedia title first (one API call for common subjects); if that page is missing or a disambiguation page, run Wikipedia search, score results by title match and subject-token coverage, skip disambiguation pages and load the best article. From the article's `pageprops`: `wikibase_item` (Q-id), `wikibase-shortdesc`, intro extract, canonical URL and external links (`extlinks`). If a subject is already a URL, skip Wikipedia and probe it directly.
2. **Pull structured facts from Wikidata.** One `wbgetentities` call for the Q-id: English/`mul` label, description, aliases, and claims:
   - `P856` official website (preferred rank first, up to 3 URLs) → official domains.
   - `P2397` YouTube channel ID → `youtube.com/channel/<id>`.
   - `P2002` X/Twitter, `P2003` Instagram, `P2013` Facebook, `P7085` TikTok handles.
3. **Decide which sites to probe.** Official websites from `P856` are probed with `official: true`. If there is no `P856`, the most-linked credible domain from the Wikipedia article's external links is probed instead (government/education domains and subject-token domain matches are preferred; archives, news sites, social platforms, DOI/JSTOR/WorldCat and similar aggregators are ignored). That fallback site is labelled `source: "wikipedia_external_links"` and its sources/candidates carry `official: false` and lower confidence.
4. **Probe each site, politely and within budget.**
   - Fetch `/robots.txt` first: use its `Sitemap:` lines and enforce its user-agent rules for HTML, sitemap and feed fetches.
   - Fetch the homepage; extract title, links (with anchor text, `title` and image `alt`), `<link rel="alternate" type="application/rss+xml|atom+xml">` feeds, `<link rel="sitemap">` and `<base href>`.
   - Score same-site links with the press/media/video keyword table (section 4) and collect the strong ones as page/media candidates.
   - Parse sitemaps: robots-declared or page-declared sitemaps, otherwise probe `/sitemap.xml`, `/sitemap_index.xml`, `/wp-sitemap.xml` and stop at the first success. Follow up to 3 child sitemaps from a sitemap index (news/press/media/video/post/page children first). Read `<loc>`, `<lastmod>` and `<news:title>`/`<video:title>`/`<image:title>`.
   - Parse feeds found on the homepage, or probe `/feed`, `/feed/`, `/rss.xml` and stop at the first valid feed. Collect page items, enclosures (`enclosure`, `media:content`, Atom `rel="enclosure"`) and media URLs inside item content.
   - One-hop inspect the best page candidates (3 pages in total across sites): fetch the HTML, run `embed.extract_embedded()` for direct media, streams and player iframes, detect CC/licence links, and score the links on that page for deeper pages (press-kit ZIPs, PDFs, b-roll files, galleries).
   - Record official social/video profiles linked from the probed site as sources, and keep video-platform links as `embed` candidates.
5. **Rank, merge and limit.** Canonicalise URLs (drop fragments, tracking parameters and default ports), deduplicate across all discovery paths, keep the strongest record, add other discovery reasons to `also_found_via`, cap document candidates, sort by confidence then score then kind (`media`, `stream`, `embed`, `page`, `document`) and cut to `--limit`.
6. **Act on the result.** `research` only discovers. Use `sa.py inspect URL`, `sa.py download URL --embedded --angle research --shot "01"`, or `sa.py find SUBJECT --research --download N` to fetch candidates. Every download writes `sources.json` and `CREDITS.md` immediately (atomic, one entry per file); research downloads add `angle: "research"`, `origin_page` / `page_title` where the origin page is known, a human-readable title and origin-site publisher (not just a CDN host or filename), and a `research` object with the subject, entity name, candidate kind/category, confidence, discovery reason, `found_on` page and `official` flag. `CREDITS.md` surfaces `found_on` as "Found on page" and the research context under "Research provenance". Repeated research page errors with the same detail are grouped in `find` output; `SOURCE_ANYTHING_VERBOSE=1` shows raw diagnostics.

## 3. Sources of evidence

| Evidence | API / mechanism | Used for | Key needed |
|---|---|---|---|
| Wikipedia | `en.wikipedia.org/w/api.php`: `titles` lookup + `list=search` fallback; `prop=pageprops\|info\|extracts\|pageimages\|extlinks` | Entity resolution, description, intro, Q-id, external links fallback | No |
| Wikidata | `www.wikidata.org/w/api.php`: `wbgetentities` (`labels\|descriptions\|aliases\|claims`, `languages=en\|mul`) | Official website, YouTube channel, social handles, aliases, description | No |
| `robots.txt` | `https://<site>/robots.txt` | Sitemap discovery and polite crawling rules | No |
| Official homepage | HTML fetch + link parser | Navigation, press/media links, feeds, sitemaps, embedded media, profiles | No |
| Sitemaps | `<urlset>`, `<sitemapindex>`, plain-text URL lists | Deeper press/news/video/gallery pages with titles | No |
| RSS / Atom | RSS 2.0/1.0 (`<item>`) and Atom (`<entry>`) | News/press items, enclosures, inline media URLs | No |
| One-hop pages | HTML fetch + `embed.extract_embedded` | Embedded players, direct media, licence links, deeper press assets | No |
| Search provider (optional) | SearXNG JSON API, Brave Search API, Tavily API | Extra web leads; official-domain matches are boosted | Optional env key |

**Wikipedia lookup details.** The exact-title lookup uses `redirects=1`; a missing page or a page with the `disambiguation` pageprop triggers search. Search results are scored on normalised title equality, prefix/substring match, subject-token coverage and position, with a large penalty for "(disambiguation)" titles. Up to three other search results are listed under `entity.alternatives`.

**Wikidata property map.**

| Property | Meaning | Built URL / use |
|---|---|---|
| `P856` | Official website | Probed site(s), `official_domains` |
| `P2397` | YouTube channel ID | `https://www.youtube.com/channel/<id>` |
| `P2002` | X/Twitter username | `https://x.com/<handle>` |
| `P2003` | Instagram username | `https://www.instagram.com/<handle>/` |
| `P2013` | Facebook username | `https://www.facebook.com/<handle>/` |
| `P7085` | TikTok username | `https://www.tiktok.com/@<handle>` |

`mul` labels are checked alongside `en` because Wikidata increasingly stores the main label as a language-neutral `mul` value. Aliases containing a comma (library sort forms such as "Hamilton, Lewis, Sir") are dropped from `entity.aliases`.

## 4. Link scoring: what counts as useful

Same-site links are scored by phrases in the URL path and the anchor text (or `<title>` / `news:title` / image `alt`). A phrase scores its weight, plus `0.3` if it appears in both URL and text; noise phrases subtract; score is capped at `7.0`. The minimum to keep a link is `2.0`.

| Category | Words that score | Weight |
|---|---|---|
| `press_kit` | `press kit`, `press room`, `press office`, `media kit`, `media center`, `media library`, `image library`, `newsroom`, `brand kit`, `brand assets`, `brand guidelines`, `for journalists` | 5.0 |
| `press` | `press`, `media`, `journalist(s)`, `communications`, `prensa`, `presse`, `noticias` | 3.2 (3.0 or 2.4 for some) |
| `video` / `gallery` | `video(s)`, `b roll`, `multimedia`, `showreel`, `keynote(s)`, `films`, `watch`, `reel`, `highlights`, `clips`, `youtube`, `vimeo`; `gallery`, `galleries`, `photos`, `imagery`, `images` | 3.0 / 2.6–2.8 |
| `assets` | `downloads`, `download`, `assets`, `logos`, `brand`, `resources`, `toolkit` | 2.4–2.6 |
| `news` | `news`, `blog`, `announcements`, `updates`, `stories`, `insights`, `latest`, `magazine` | 2.4 down to 1.2 |
| `about` | `investors`, `company`, `events`, `about` | 0.8–1.0 (below threshold alone) |
| Noise (negative) | `cart`, `checkout`, `login`, `sign in`, `account`, `privacy policy`, `terms`, `cookies`, `legal`, `imprint`, `newsletter`, `subscribe`, `search`, `contact`, `admin` | −1.8 to −6.0 |

Examples: `/press-kit` "Press Kit" → `7.0`; `/news/` "News" → `2.7`; `/press-contact` "Press contact" → below threshold; `/privacypolicy` and `/cart` → rejected; `/media/logo.png` and `photo-300x200.jpg` → rejected as icon/resized thumbnails.

**Non-page link kinds.**

| Link type | `kind` | `downloadable` | `download_mode` |
|---|---|---|---|
| Video/audio/stream file (`.mp4`, `.webm`, `.mov`, `.m3u8`, `.mp3`, ...) or usable image | `media` / `stream` | Yes | `auto` |
| PDF, ZIP, DOC(X), PPT(X), XLS(X), KEY, RAR with at least one useful keyword | `document` | No (listed for manual use) | `null` |
| YouTube / Vimeo / Dailymotion / Twitch single video, or `<iframe>`/`embed` from a page | `embed` | Yes | `auto` |
| Channel/profile/playlist link | `embed` | No (`note` explains) | `null` |
| Press / news / media / gallery / video page | `page` | Yes | `embedded` |

External non-video links are not candidates; recognised social/video profiles become `sources`. `youtube.com/embed/...` is treated as a playable embed; `/watch?v=`, `/shorts/`, `youtu.be/` are single videos; `/@handle`, `/channel/`, `/user/`, `/playlist` are not auto-downloaded.

## 5. Reading the payload

Top-level JSON from `research` (and `payload["research"]` inside `find --research`):

| Field | Contents |
|---|---|
| `subject`, `generated_at` | Input subject and UTC timestamp. |
| `entity` | `name`, `description`, `summary`, `aliases`, `resolved`, `official_website`, `official_domains`, `candidate_domains`, `wikipedia`, `wikidata`, `youtube`, `social`, `alternatives`, `sources` (which resolvers contributed). |
| `sources` | Official/reference links with `type`, `url`, `title`, `confidence`, `reason`, `official`. Types: `official_website`, `probable_official_website`, `wikipedia`, `wikidata`, `youtube`, `x`, `instagram`, `facebook`, `tiktok`, `linkedin`, `threads`, `web_result`. |
| `sites` | One record per probed site: `url`, `final_url`, `domain`, `title`, `source` (`wikidata_p856`, `wikipedia_external_links`, `subject_url`), `sitemaps`, `feeds`, `pages_inspected` (with `embedded_found`, `license_url`, `error`), `profiles`, `skipped` (robots-disallowed URLs), `error`, `elapsed_ms`. |
| `candidates` | Ranked page/media candidates (section 5.1). |
| `provider` | `name`, `enabled`, `query`, `results_count`, `error`, `note`. `enabled: false` with a note means keyless mode. |
| `errors` | Every failure, as `{"source", "message"}`. `source` is `wikipedia`, `wikidata`, `provider:<name>`, or `research:<stage>:<domain>` with stage `robots`, `site`, `sitemap`, `feed`, `inspect`. |
| `limits` | Effective limit, timeout, inspect budget and byte caps. |
| `stats` | `http_requests`, `bytes_read`, `pages_inspected`, `sitemaps_parsed`, `feeds_parsed`, `elapsed_ms`. |

### 5.1 Candidate fields

| Field | Meaning |
|---|---|
| `kind` | `page`, `media`, `stream`, `embed` or `document`. |
| `category` | Best keyword category (`press_kit`, `press`, `video`, `gallery`, `assets`, `news`, `image`, `audio`, `document`, `embed`, `web`). |
| `title` | Anchor text, news/sitemap title, feed item title, or a generated fallback ("YouTube channel (@handle)", filename stem, host). |
| `url` | Canonical absolute URL (tracking parameters and fragments removed). |
| `confidence` | 0.05–0.95 discovery quality score; **not** a licence, truth or quality rating. |
| `score` | Underlying link keyword score (0–7) before confidence mapping. |
| `reason` | Human-readable discovery reason, e.g. `homepage link: matched press kit, press`, `sitemap <url>: matched news`, `feed enclosure in <url> (video/mp4)`, `embedded on inspected page <url> (<source>)`, `searxng search result #1 · official domain match: matched press kit`. |
| `found_on` | Page, sitemap, feed or provider where the candidate was discovered. |
| `source_type` | `official_site` (homepage link), `homepage_embed`, `sitemap`, `feed`, `inspect` (one-hop page/link/embedded), `search`. |
| `official` | True only for findings on a Wikidata `P856` site or an official-domain provider match. False for Wikipedia-extlink fallback sites and third-party leads. |
| `downloadable`, `download_mode` | Whether `find --download` will try it and how (`embedded` page extraction vs `auto` direct/yt-dlp). |
| `media_kind`, `note`, `license_url` | `video`/`image`/`audio`/`document`; caveats (channel, playlist, document not auto-fetched); licence link detected on the inspected page. |
| `also_found_via`, `keywords`, `snippet` | Optional: other discovery reasons after dedupe, matched keywords, provider snippet. |

Typical confidences (base + `0.06 × min(score, 5)`, capped at 0.95):

| Finding | Confidence |
|---|---|
| Wikidata `P856` official website | 0.97 |
| Wikipedia article / Wikidata item | 0.92 |
| Wikidata YouTube channel / social handles | 0.88 / 0.85 |
| Social/video profile linked from the probed site | 0.84 |
| Probable official website from Wikipedia external links | 0.60 |
| Homepage link: press kit / press / news | 0.90 / 0.79 / 0.76 |
| Homepage embedded video / direct b-roll link | 0.90 |
| Sitemap page: press kit / news item | 0.80 / 0.64–0.74 |
| Feed page / feed enclosure / media in feed content | 0.53–0.73 / up to 0.88 / up to 0.85 |
| Embedded media on an inspected page | parent confidence +0.05 (direct), 0 (stream), −0.05 (iframe) |
| One-hop link on an inspected page | base 0.56, never more than the parent −0.03 |
| Provider result on an official domain / other site | 0.72–0.92 / 0.30–0.70 |

## 6. Limits, budgets and access rules

| Limit | Value |
|---|---|
| Per-request timeout | 10 s (`timeout` argument; clamped 1–60 s) |
| HTML page cap / robots cap | 2,500,000 bytes (homepage and inspected pages truncated) / 262,144 bytes |
| Sitemap, feed and XML cap | 2,000,000 bytes (gzip responses are decompressed with a size cap; larger responses are errors for XML) |
| Wikipedia/Wikidata JSON cap / provider cap | 4,000,000 / 1,500,000 bytes |
| Official sites probed | up to 3 (`P856` URLs; 1 fallback domain) |
| One-hop pages inspected | 3 in total across sites (split 2+1 or 1+1+1 when several sites are probed; pass `inspect_pages=0` for none) |
| Sitemap documents per site | 4 (index + up to 3 children) |
| Sitemap entries parsed / index entries | 5,000 per document / 1,000 per index; top 10 candidate rows kept per document |
| Feeds per site / items per feed | 3 / 40; top 8 page items kept per feed |
| Links parsed per page / candidates added from an inspected page | 600 / 15 (+ up to 10 embedded) |
| Embedded candidates from the homepage | up to 8 |
| Raw candidates per site | 60 (strongest kept before global merge) |
| Provider results | up to 5 |
| Concurrency | entity + provider in 2 threads; up to 4 site probes in parallel; work inside one site is sequential |

**Access rules.** A descriptive User-Agent is sent on every request (`SOURCE_ANYTHING_UA` overrides it; the default identifies `source-anything/<version>` and the project URL). `robots.txt` rules are evaluated with longest-match-wins; robots-disallowed links are not fetched or listed as candidates (they appear in `sites[].skipped` when discovered). HTTP 401/403/407/429/451 are reported as errors ("access blocked, rate-limited or behind a challenge; not bypassed") and are never retried with tricks. Bot-challenge pages ("Just a moment...", Cloudflare challenge markers, etc.) and redirects to login pages are detected, reported and skipped. There are no cookies, no spoofed clients and no headless browser. Wikipedia/Wikidata requests are one lookup and one entity call per subject; Wikimedia may return 429 if you run research rapidly — wait and retry later, the error is reported.

## 7. Optional search provider

Keyless operation is the default and the only requirement. To add web leads, set one of these:

| Provider | Required env var | Request |
|---|---|---|
| SearXNG | `SOURCE_ANYTHING_SEARXNG_URL=https://searx.example.org` | `GET <base>/search?q=<subject>&format=json` (instance must allow the JSON API) |
| Brave Search | `SOURCE_ANYTHING_BRAVE_API_KEY` (or `BRAVE_API_KEY`) | `GET https://api.search.brave.com/res/v1/web/search?q=<subject>&count=N` with `X-Subscription-Token` |
| Tavily | `SOURCE_ANYTHING_TAVILY_API_KEY` (or `TAVILY_API_KEY`) | `POST https://api.tavily.com/search` with the key in the body and `Authorization: Bearer` |

- Selection: `SOURCE_ANYTHING_SEARCH_PROVIDER` = `auto` (default: first configured in order SearXNG → Brave → Tavily), `searxng`, `brave`, `tavily`, or `none` to disable even when keys are present.
- Query is the subject itself; up to `min(limit, 5)` results are merged. Results on an official domain from `P856` are marked `official: true` and boosted (up to 0.92); other results are `official: false` leads (0.30–0.70). Each result appears in `sources` as `type: "web_result"` and in `candidates` with `source_type: "search"` and an optional `snippet`.
- Provider failures (HTTP errors, invalid JSON, missing key for an explicitly selected provider, unsupported provider name) never break research: they are recorded in `provider.error` and `errors` with source `provider:<name>`, and keyless results are still returned.

## 8. What research does not do

- It does not crawl whole sites or follow links beyond one hop from the homepage.
- It does not execute JavaScript; content that only exists after client-side rendering is invisible (the HTML still often carries Open Graph, JSON-LD or inline player URLs, which `embed.py` does read).
- It does not search social platforms, YouTube or archives — that is what `find`, `scout.py` and `yt-dlp` do. `find --research` combines them.
- It does not download anything by itself. `find --research --download N` downloads up to N candidates; documents, channels and playlists are skipped with an explanatory `note`.
- It does not verify that a site is the only official site, that a fallback domain is authoritative, or that a page still exists when a provider result is stale.
- It does not decide licences. A press kit is still the brand's copyright; "official" means high-quality and clearly owned, not free to reuse. Record the licence signal and let the user decide.

## 9. Worked examples

### 9.1 Person with an official `P856` and a sparse site: "Lewis Hamilton"

```bash
python3 skills/source-anything/scripts/sa.py research "Lewis Hamilton" --limit 10
```

What happens live (2026-12-22):

- Exact Wikipedia title `Lewis Hamilton` → Q9673, description "British racing driver (born 1985)", Wikipedia URL and summary; aliases include "Sir Lewis Hamilton".
- Wikidata `P856` → `https://www.lewishamilton.com/`; `P2397` → YouTube channel; `P2002`/`P2003`/`P2013` → X, Instagram, Facebook handles.
- `robots.txt` lists only `/sitemap.xml`; the sitemap has three URLs (`/home`, `/terms`, `/privacypolicy`) and no media keywords. The homepage is a landing page: its links are social profiles, and nothing on the site matches press/media/video. The probe reports 0 inspected pages and adds the homepage's profiles (YouTube `/user/lewishamilton`, TikTok, LinkedIn, Threads) as sources.
- Result: 11 sources (official site, Wikipedia, Wikidata, YouTube channel, 6 social profiles), 1 candidate — the YouTube channel as `embed` (not auto-downloaded) — 0 errors, 8 HTTP requests, ~12 s.
- That is the honest answer: the official site has no press room. Continue with `sa.py find "Lewis Hamilton" --pack motorsport --research --download 2` to merge YouTube and open-archive candidates.

### 9.2 Event without `P856`: "Apollo 11"

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --no-install
```

- Wikipedia `Apollo 11` → Q43653. Wikidata has no `P856`, so research counts domains in the article's external links (ignoring archive.org, worldcat, news sites and similar): `nasa.gov` dominates and `https://www.nasa.gov/` is probed as a **probable** official site (`official: false`, source `wikipedia_external_links`).
- NASA's robots.txt points to a sitemap index; child sitemaps (news) and `/feed/` are parsed; the best homepage links are inspected; NASA's YouTube/X/Instagram/Facebook profiles are added as sources.
- The research section lists NASA press/media/gallery candidates (e.g. `https://www.nasa.gov/news/media-contacts/`, gallery pages, an embedded homepage video) with confidence 0.82 and reasons such as `homepage link: matched media, news, resources`. The open-source side still returns Wikimedia/Internet Archive/NASA results; YouTube results appear when yt-dlp is available. Any failing source (for example Openverse HTTP 429) appears in `errors` — it is not hidden.

### 9.3 Downloading discovered research candidates

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --download 2 --max-mb 150 --out footage/apollo11
```

- Existing YouTube download behaviour is unchanged (`--download N` still means up to N per angle).
- After open-source downloads, research candidates are tried in ranked order: `page` candidates through `download_any(..., embedded=True)` (HTML embedded player extraction), `media`/`stream`/`embed` candidates through `download_any(..., embedded=False)` (direct fetch or yt-dlp).
- Failures are recorded in `download_errors` with `source: "research"` and the loop falls through to the next candidate until N research downloads succeed or candidates run out. `document` files and non-downloadable channel/playlist links are skipped.
- Every downloaded file lands in `sources.json` and `CREDITS.md` immediately after it completes; the manifest entry keeps `source_url`/`direct_url` from `download_any` plus `angle: "research"`, `origin_page` / `page_title` (from the candidate's `found_on` and the inspected/site page title) and `research: {subject, entity, kind, category, confidence, reason, found_on, origin_page, discovered_title, official}`. Direct/CDN candidates get the readable page or asset title and origin-site publisher (e.g. `dunemovie.net`, `nasa.gov`) rather than the media filename or CDN hostname.

### 9.4 Launch or product: press kits and keynotes

```bash
python3 skills/source-anything/scripts/sa.py research "Samsung Galaxy Unpacked" --limit 15
```

Product/event entities usually have a newsroom link in the top navigation (`/newsroom`, `/press`, `/media`) and a press-kit page behind it. The homepage link is collected first; the newsroom or press page is inspected in the one-hop stage, where `embed.extract_embedded` finds YouTube iframes, JSON-LD `contentUrl`s and direct `.mp4`s, and links to ZIP/PDF press kits are listed as `document` candidates. If the event page lacks a `P856`, the Wikipedia external-link fallback usually picks the manufacturer's newsroom or event domain.

### 9.5 Adding web leads with SearXNG

```bash
export SOURCE_ANYTHING_SEARXNG_URL="https://searx.example.org"
python3 skills/source-anything/scripts/sa.py research "Apollo 11" --json
```

Provider results are merged as lower-confidence `web_result` sources and `search` candidates; a result on an official `P856` domain is marked `official: true` and boosted. Unset the variable or set `SOURCE_ANYTHING_SEARCH_PROVIDER=none` to return to keyless mode; a provider error is reported in `provider.error` and `errors`.

## 10. Troubleshooting

| Symptom | Likely cause / what to do |
|---|---|
| `errors` has `wikipedia: no Wikipedia article matched ...` and `resolved: false` | Try a more specific name (person + role, product + model, "name (disambiguation)" excluded), or pass the official URL directly: `sa.py research https://example.com/`. |
| `wikipedia: HTTP 429 ...` or `wikidata: HTTP 429 ...` | Wikimedia rate limiting; wait and retry. Never hammer or spoof the User-Agent. |
| `research:site:<domain>: HTTP 403 ... not bypassed` or `bot challenge page` | The site is blocking automated clients or behind Cloudflare; research stops there and reports it. Open the page manually, or use the optional search provider / `sa.py find` for other lanes. |
| `research:site:<domain>: homepage disallowed by robots.txt; skipped` | `robots.txt` disallows `/`; Source Anything does not fetch it. Use another official URL from `P856` if present. |
| `sites[].skipped` contains URLs; no error | Those URLs were found but disallowed by robots.txt; this is expected. |
| No `P856` and `candidate_domains` empty | The Wikipedia article had no clear external domain; use the optional search provider, or run `sa.py find` and `sa.py research` on the operator/organisation instead. |
| `provider: {enabled: false, error: null}` | No provider configured: keyless mode. Set one of the env vars in section 7 if you want web leads. |
| `download_errors` has `research: no research candidates to download` | `--limit` cut candidates to documents/channels, or research found nothing downloadable; raise `--research-limit` or use `sa.py inspect` / `sa.py download` by hand. |
| Live smoke tests | `python3 -m unittest discover -s tests` (offline); `SOURCE_ANYTHING_LIVE=1 python3 tests/live_smoke_research.py -v` (network). |

Next: [search-playbooks.md](search-playbooks.md) for the rest of the `sa.py` toolkit and query grammar; [sources.md](sources.md) for the static source directory; [rights.md](rights.md) for licence signals and the provenance schema.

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

# ...and explicitly download up to N automatic research candidates, with provenance
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --download-research 2 --out footage/apollo11
```

| Command | Flag | Default | What it does |
|---|---|---|---|
| `research SUBJECT...` | `--limit N` | `12` | Maximum page/media candidates returned, clamped to 1–50. Sources and sites are not cut by this limit. |
| `research` | `--json` | off | Machine-readable payload on stdout. |
| `find SUBJECT...` | `--research` | off | Runs `research()` in parallel with YouTube and open-source search and adds a `research` section to JSON and Markdown. Without this flag `find` behaves exactly as before. |
| `find --research` | `--research-limit N` | `12` | Maximum research candidates (1–50) in the merged payload. |
| `find --research` | `--download N` | off | Existing flag: downloads up to N YouTube candidates per angle only. It never triggers research downloads. |
| `find --research` | `--download-research N` | `0` | Downloads up to N **auto-download** research candidates (`auto_download: true`: confirmed official-site evidence plus subject/relevance match) through `download_any` (embedded extraction for pages, auto for direct media/embeds/streams). Requires `--research`; leads, documents and channels are skipped. Explicit `sa.py download URL` calls are unaffected. |
| `find --research` | `--out DIR` | `footage/<subject-slug>` | Output folder for downloads, manifest and credits. |

`find` reports the download split in Markdown (`Download split: YouTube … · open … · research …`) and JSON (`download_summary: {youtube, open, research, total, requested}`).

`research` never raises for network or API failures: every failure is recorded in `errors` and the remaining stages continue. `sa.py research` exits `1` when there are errors and nothing was found (for example no Wikipedia match, no provider, no sites), `2` for invalid input, `0` otherwise. In `find --research`, research errors are copied to the top-level `errors` list prefixed `research:<stage>` and rendered under "Notes and errors"; they are not duplicated inside the research section.

`research.py` can also be run standalone: `python3 skills/source-anything/scripts/research.py "Lewis Hamilton" --json`.

## 2. The research loop

1. **Classify and resolve the entity.** First classify the request as `entity`, `event/news`, `generic/b-roll` or a URL. Event/news cues (years, months, calendar dates, event words such as protests/election/attack/landing/final/news) and generic media cues (b-roll, footage, stock video, clip, scene descriptions such as "rainy city street at night") skip Wikipedia/Wikidata resolution entirely and return no `sites`; configured search-provider results remain `leads`. Named entities are looked up as an exact Wikipedia title first (one API call for common subjects); if that page is missing or a disambiguation page, run Wikipedia search and load candidate pages. A search match is accepted only when title-token coverage is at least 75% (fuzzy-tolerant for typos), the article is not a `List of …` page, any explicit type qualifier (film, club, city, robot, …) is corroborated by the page description/extract, and no second plausible candidate scores within 0.8. Otherwise the resolution is flagged `unresolved` or `ambiguous`, no Wikidata/site probing runs, and search hits are shown as possible matches (not accepted) plus any provider leads. From an accepted article's `pageprops`: `wikibase_item` (Q-id), `wikibase-shortdesc`, intro extract, canonical URL and external links (`extlinks`). If a subject is already a URL, skip Wikipedia and probe it directly.
2. **Pull structured facts from Wikidata.** One `wbgetentities` call for the Q-id: English/`mul` label, description, aliases, and claims:
   - `P856` official website (preferred rank first, up to 3 URLs) → official domains.
   - `P2397` YouTube channel ID → `youtube.com/channel/<id>`.
   - `P2002` X/Twitter, `P2003` Instagram, `P2013` Facebook, `P7085` TikTok handles.
3. **Decide which sites to probe.** Official websites from `P856` are probed with `official: true`. If there is no `P856`, a fallback domain from the Wikipedia article's external links is probed only when the article provides a clear entity-site link: an entity-name token in the domain itself (for example `dunemovie.net` for Dune) or in repeated linked URL paths (for example `/apollo` pages on `nasa.gov` for Apollo 11). Archives, caches, news/social/video/stock aggregators, scholarly repositories, government labs/health institutes and unrelated institutions (`megalodon.jp`, `web.archive.org`, `nih.gov`/`nlm`/`ncbi`/`niehs`, `media.mit.edu`, …) are blocklisted; a merely "most linked" domain is never promoted. That fallback site is labelled `source: "wikipedia_external_links"`, its sources/candidates carry `official: false`, and it is short-circuited without further crawling if its homepage title/URL is not subject-relevant.
4. **Probe each site, politely and within budget.**
   - Fetch `/robots.txt` first: use its `Sitemap:` lines and enforce its user-agent rules for HTML, sitemap and feed fetches. A 401/403/429/451 or bot-challenge/expired-TLS failure short-circuits the whole site with one clean error (`not bypassed`); nothing is retried with tricks.
   - Fetch the homepage; extract title, links (with anchor text, `title` and image `alt`), `<link rel="alternate" type="application/rss+xml|atom+xml">` feeds, `<link rel="sitemap">` and `<base href>`.
   - Score same-site links with the press/media/video keyword table (section 4) and collect the strong ones as page/media candidates.
   - Parse sitemaps: robots-declared or page-declared sitemaps, otherwise probe `/sitemap.xml`, `/sitemap_index.xml`, `/wp-sitemap.xml` and stop at the first success. Sitemaps are capped at 1,000,000 bytes; an oversized or blocked/expired-TLS sitemap stops further sitemap probing for that site with one error, empty sitemap documents are treated as empty sets without noise, and at most two unexpected standard-path probe failures are tried. Follow up to 3 child sitemaps from a sitemap index (news/press/media/video/post/page children first). Read `<loc>`, `<lastmod>` and `<news:title>`/`<video:title>`/`<image:title>`.
   - Parse feeds found on the homepage, or probe `/feed`, `/feed/`, `/rss.xml` and stop at the first valid feed. Collect page items, enclosures (`enclosure`, `media:content`, Atom `rel="enclosure"`) and media URLs inside item content. Feed probes short-circuit after access-block/TLS/oversize errors.
   - One-hop inspect the best page candidates (3 pages in total across sites), only from subject-relevant pages on fallback sites: fetch the HTML, run `embed.extract_embedded()` for direct media, streams and player iframes, detect CC/licence links, and score the links on that page for deeper pages (press-kit ZIPs, PDFs, b-roll files, galleries). Homepage embedded media (including `og:video`) is harvested only when the homepage is subject-relevant; unrelated root/homepage embeds are skipped and counted in `sites[].skipped_embedded`.
   - Record official social/video profiles linked from the probed site as sources, and keep video-platform links as `embed` candidates. Keep `entity.youtube` / `entity.social` in sync with all resolved sources (Wikidata handles plus profiles discovered on probed sites/providers).
5. **Rank, merge, separate leads and limit.** Canonicalise URLs (drop fragments, tracking parameters and default ports), deduplicate across all discovery paths, keep the strongest record, add other discovery reasons to `also_found_via`, cap document candidates, sort by confidence then score then kind (`media`, `stream`, `embed`, `page`, `document`) and cut to `--limit`. Every candidate keeps `page_title` / `page_origin` evidence and is annotated with `relevance` and `auto_download`; `role` is `download_candidate` only when the entity is resolved, the candidate has confirmed `official: true` evidence (not a Wikipedia-extlink fallback) and its title/page title/URL/origin matches a meaningful subject token. Everything else is a `lead` with `auto_download_reason`. The payload lists `download_candidates` and `leads` separately by URL.
6. **Act on the result.** `research` only discovers. Use `sa.py inspect URL`, `sa.py download URL [--embedded]` for any specific lead, or `sa.py find SUBJECT --research --download-research N` to fetch up to N `auto_download` candidates. `--download N` alone only affects YouTube per-angle downloads. Every successful download is merged atomically into `sources.json` and `CREDITS.md` immediately; direct/CDN research media gets a readable page/asset title and origin-site publisher (not the CDN host or filename), plus `origin_page` / `page_title` where known. Research downloads add `angle: "research"` and a `research` object with the subject, entity name, candidate kind/category, confidence, discovery reason, `found_on`, `origin_page`, `discovered_title`, `page_title` and `official` flag. `CREDITS.md` surfaces `found_on` as "Found on page" and the research context under "Research provenance"; repeated research page errors with the same detail are grouped in `find` output (`SOURCE_ANYTHING_VERBOSE=1` shows raw diagnostics).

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

**Wikipedia lookup details.** Requests are first classified (`entity`, `event`, `generic`, `url`). Event/news and generic requests never call Wikipedia/Wikidata. For entity requests, the exact-title lookup uses `redirects=1`; a missing page or a page with the `disambiguation` pageprop triggers search. Search results are scored on normalised title equality, prefix/substring match, fuzzy-tolerant subject-token coverage, extra-token penalty, title similarity and position, with a large penalty for "(disambiguation)" titles. A candidate is accepted only with ≥75% subject-token coverage, no `List of …` mismatch, type-qualifier corroboration from the page description/extract, and a score margin of at least 0.8 over the next plausible candidate; otherwise the result is flagged `unresolved` or `ambiguous` with the rejected search hits listed under `entity.alternatives` ("possible match, not accepted") and no Wikidata/site probing. Non-`P856` fallback domains require an entity-name token in the domain or repeated linked URL paths; archive/news aggregators, government labs and unrelated institutions are blocklisted.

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
| `entity` | `name`, `description`, `summary`, `aliases`, `resolved`, `query_type` (`entity`/`event`/`generic`/`url`), `query_type_reasons`, `resolution` (`status` `resolved`/`unresolved`/`ambiguous`/`skipped`/`url`, `method`, `confidence`, `reason`, `checks`, `accepted_title`), `official_website`, `official_domains`, `candidate_domains`, `wikipedia`, `wikidata`, `youtube`, `social`, `alternatives`, `sources` (which resolvers contributed). `youtube` and `social` are synced with profiles found on probed sites/providers as well as Wikidata. |
| `sources` | Official/reference links with `type`, `url`, `title`, `confidence`, `reason`, `official`. Types: `official_website`, `probable_official_website`, `wikipedia`, `wikidata`, `youtube`, `x`, `instagram`, `facebook`, `tiktok`, `linkedin`, `threads`, `web_result`. |
| `sites` | One record per probed site: `url`, `final_url`, `domain`, `title`, `source` (`wikidata_p856`, `wikipedia_external_links`, `subject_url`), `sitemaps`, `feeds`, `pages_inspected` (with `embedded_found`, `license_url`, `error`), `profiles`, `skipped` (robots-disallowed URLs), `error`, `short_circuit` (why a fallback site was not crawled further), `skipped_embedded` (homepage/page embeds skipped as not subject-relevant), `elapsed_ms`. |
| `candidates` | Ranked page/media candidates (section 5.1), annotated with `auto_download`, `role` and `relevance`. |
| `download_candidates` / `leads` | URL lists splitting candidates that may be auto-downloaded (`auto_download: true`) from leads that are listed for manual `inspect`/`download` only. |
| `provider` | `name`, `enabled`, `query`, `results_count`, `error`, `note`. `enabled: false` with a note means keyless mode. |
| `errors` | Every failure, as `{"source", "message"}` (grouped probe errors may add `count`). `source` is `wikipedia`, `wikidata`, `entity` (classification / rejected weak or ambiguous resolution), `provider:<name>`, or `research:<stage>:<domain>` with stage `robots`, `site`, `sitemap`, `feed`, `inspect`. |
| `limits` | Effective limit, timeout, inspect budget and byte caps (including `max_sitemap_bytes`). |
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
| `official` | True only for findings on a Wikidata `P856` site, an explicit URL subject site, or an official-domain provider match. False for Wikipedia-extlink fallback sites and third-party leads. |
| `site_source` | Evidence behind `official`: `wikidata_p856`, `subject_url`, `official_domain`, `search`, or `wikipedia_external_links`. |
| `page_title`, `page_origin` | Preserved title and scheme://host of the page that carried the candidate (homepage, inspected page, sitemap/feed origin), used for relevance judgement and receipts. |
| `relevance` | `{relevant, matched_tokens, basis}` from matching subject/entity tokens against the candidate title, page title, URL and origin. |
| `auto_download`, `role`, `auto_download_reason` | Whether `find --download-research` may fetch this candidate; `role` is `download_candidate` or `lead`; reason explains why a lead is not auto-downloadable. Requires a resolved entity, confirmed official evidence and a relevance match. |
| `downloadable`, `download_mode` | Whether a candidate can be fetched (`embedded` page extraction vs `auto` direct/yt-dlp); `auto_download` is the stricter research auto-selection flag. `sa.py download URL` can still fetch any explicitly requested URL. |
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
| Sitemap cap | 1,000,000 bytes (`SITEMAP_MAX_BYTES`); oversize sitemaps are skipped cleanly and stop further sitemap probes |
| Feed / XML cap | 2,000,000 bytes (gzip responses are decompressed with a size cap; larger responses are errors for XML) |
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

**Access rules.** A descriptive User-Agent is sent on every request (`SOURCE_ANYTHING_UA` overrides it; the default identifies `source-anything/<version>` and the project URL). `robots.txt` rules are evaluated with longest-match-wins; robots-disallowed links are not fetched or listed as candidates (they appear in `sites[].skipped` when discovered). HTTP 401/403/407/429/451 are reported as errors ("access blocked, rate-limited or behind a challenge; not bypassed") and are never retried with tricks. A blocked or expired/invalid-TLS `robots.txt` response short-circuits the whole site with one error; sitemap and feed stages short-circuit after access-block/TLS/oversize failures, and repeated same-source/same-category probe errors are grouped with a `count` and "+N more similar probe error(s)". Bot-challenge pages ("Just a moment...", Cloudflare challenge markers, etc.), expired TLS certificates and redirects to login pages are detected, reported and skipped without any bypass attempt. There are no cookies, no spoofed clients and no headless browser. Wikipedia/Wikidata requests are one lookup and one entity call per subject; Wikimedia may return 429 if you run research rapidly — wait and retry later, the error is reported.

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
- It does not resolve event/news or generic/b-roll requests to a Wikipedia entity and does not probe official sites for them; without a configured search provider they return no candidates. Weak or ambiguous search matches are rejected/flagged rather than forced.
- It does not download anything by itself. Automatic research downloads are explicit: `find --research --download-research N` downloads up to N `auto_download` candidates (confirmed official evidence plus subject/relevance match); `--download N` affects only YouTube per-angle downloads. Documents, channels, playlists and leads are skipped with an explanatory `note`; an explicit `sa.py download URL` can still fetch any requested URL.
- It does not auto-download root/homepage `og:video` or other embedded media without subject-relevance verification, and it does not harvest media from subject-irrelevant pages.
- It does not verify that a site is the only official site, that a fallback domain is authoritative, or that a page still exists when a provider result is stale; fallback probing is limited to clear entity-name links and short-circuits non-relevant homepages.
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
- That is the honest answer: the official site has no press room. Continue with `sa.py find "Lewis Hamilton" --pack motorsport --research --download 2` to merge YouTube and open-archive candidates (add `--download-research N` only if you also want auto-download research candidates).

### 9.2 Event without `P856`: "Apollo 11"

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --no-install
```

- Wikipedia `Apollo 11` → Q43653. Wikidata has no `P856`, so research looks at domains in the article's external links: `nasa.gov` is linked under `/mission_pages/apollo/…` and qualifies as a clear entity-site fallback (`https://www.nasa.gov/` probed with `official: false`, source `wikipedia_external_links`). A domain that does not contain or link the entity name — or an archive/news aggregator, government lab or unrelated institution — is never promoted to probable official.
- If the fallback homepage itself is not subject-relevant (for example `nasa.gov` titled "NASA" with no Apollo token), the probe short-circuits with `short_circuit` set and does not crawl NASA's sitemaps/feeds, does not add unrelated homepage `og:video` media, and does not fetch root/homepage embeds. If it is relevant, sitemaps/feeds and subject-relevant pages are probed and its profiles are added as sources.
- The open-source side still returns Wikimedia/Internet Archive/NASA results; YouTube results appear when yt-dlp is available. Any failing source (for example Openverse HTTP 429) appears in `errors` — it is not hidden.

### 9.3 Downloading discovered research candidates

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --download-research 2 --max-mb 150 --out footage/apollo11
```

- `--download N` means up to N YouTube candidates per angle and never triggers research media; research downloads require the explicit `--download-research N` flag (default 0).
- Only candidates with `auto_download: true` are tried in ranked order: `page` candidates through `download_any(..., embedded=True)` (HTML embedded player extraction), `media`/`stream`/`embed` candidates through `download_any(..., embedded=False)` (direct fetch or yt-dlp). Leads (`role: "lead"`) are listed with an `auto_download_reason` and fetched only when you run `sa.py download URL` explicitly.
- Failures are recorded in `download_errors` with `source: "research"` and the loop falls through to the next candidate until N research downloads succeed or candidates run out. `document` files, non-downloadable channel/playlist links and leads are skipped.
- Markdown and JSON report the split (`download_summary: {youtube, open, research, total, requested}`). Every downloaded file lands in `sources.json` and `CREDITS.md` immediately (atomic, one entry per file; readable title and origin-site publisher rather than a CDN host/filename where the page provides it). The manifest entry keeps `source_url`/`direct_url` from `download_any`, `origin_page` / `page_title` where known, plus `angle: "research"` and `research: {subject, entity, kind, category, confidence, reason, found_on, origin_page, discovered_title, page_title, official}`. `CREDITS.md` shows "Found on page" and "Research provenance"; repeated research page errors with the same detail are grouped in `find` output (`SOURCE_ANYTHING_VERBOSE=1` for raw diagnostics).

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
| `errors` has `entity: event request detected ...` or `generic request detected ...` and `resolved: false` | The query is a news/event or generic b-roll request, so Wikipedia entity resolution and official-site probing were skipped intentionally (leads only). Name the specific entity if you want entity research, or use `sa.py find` for event/b-roll searches. |
| `entity.resolution.status` is `unresolved` or `ambiguous` | The Wikipedia search match was weak, ambiguous or failed type/context corroboration and was not forced; check `entity.alternatives` for possible matches and pass the exact article/URL or a more specific name. |
| `errors` has `wikipedia: no Wikipedia article matched ...` and `resolved: false` | Try a more specific name (person + role, product + model, "name (disambiguation)" excluded), or pass the official URL directly: `sa.py research https://example.com/`. |
| `wikipedia: HTTP 429 ...` or `wikidata: HTTP 429 ...` | Wikimedia rate limiting; wait and retry. Never hammer or spoof the User-Agent. |
| `research:site:<domain>: HTTP 403 ... not bypassed` or `bot challenge page` | The site is blocking automated clients or behind Cloudflare; research stops there and reports it. Open the page manually, or use the optional search provider / `sa.py find` for other lanes. |
| `research:robots:<domain>: TLS certificate verification failed ... not bypassed` | The site's certificate is expired or invalid; Source Anything does not bypass TLS verification and short-circuits the site. Use another official URL or a browser manually. |
| `research:sitemap:<domain>: response is larger than 1000000 bytes` | The sitemap exceeds the 1 MB cap; it is skipped and further sitemap probing for that site stops. |
| `research:site:<domain>: homepage disallowed by robots.txt; skipped` | `robots.txt` disallows `/`; Source Anything does not fetch it. Use another official URL from `P856` if present. |
| `sites[].skipped` contains URLs; no error | Those URLs were found but disallowed by robots.txt; this is expected. |
| `sites[].short_circuit` is set | A fallback Wikipedia-external-link homepage was not subject-relevant, so it was not crawled further (prevents unrelated homepage `og:video`/news noise). |
| No `P856` and `candidate_domains` empty | The Wikipedia article had no clear entity-linked external domain (or only blocklisted aggregators/labs); use the optional search provider, or run `sa.py find` and `sa.py research` on the operator/organisation instead. |
| `provider: {enabled: false, error: null}` | No provider configured: keyless mode. Set one of the env vars in section 7 if you want web leads. |
| `download_errors` has `research: no auto-download research candidates ...` or a candidate is `role: lead` | Candidates lacked confirmed official evidence or a subject/relevance match, or only documents/channels remained. Inspect candidates, raise `--research-limit`, or use `sa.py inspect` / `sa.py download URL` for a specific lead. |
| `download_errors` has `research: download skipped: --download-research requires --research` | Add `--research` when using `--download-research N`. `--download N` never downloads research media. |
| Live smoke tests | `python3 -m unittest discover -s tests` (offline); `SOURCE_ANYTHING_LIVE=1 python3 tests/live_smoke_research.py -v` (network). |

Next: [search-playbooks.md](search-playbooks.md) for the rest of the `sa.py` toolkit and query grammar; [sources.md](sources.md) for the static source directory; [rights.md](rights.md) for licence signals and the provenance schema.

# Search playbooks

How to find, inspect and download the exact asset without wasting tokens, time or disk. Examples run from the repository root (`python3 skills/source-anything/scripts/...`); if your working directory is the skill folder, drop the `skills/source-anything/` prefix. `sa.py` and `scout.py` need only Python 3.9+ and the standard library; `curl`, `yt-dlp` and `ffmpeg` are optional extras for hand-run recipes, yt-dlp sites and clipping.

**Responsibility:** Source Anything records licence signals and provenance; it grants no licence and does not decide permissions. The user is responsible for clearance and compliance (see [DISCLAIMER.md](../DISCLAIMER.md)). Do not use these commands to bypass DRM, paywalls, logins or bot challenges.

## 1. The `sa.py` toolkit

`sa.py` is the bundled stdlib CLI. It works out of the box: if `yt-dlp` is not on `PATH`, it downloads the official release binary from the [yt-dlp GitHub releases](https://github.com/yt-dlp/yt-dlp/releases/latest), verifies its SHA-256 against the release's `SHA2-256SUMS`, and installs it into `~/.cache/source-anything/bin/` (disable with `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1`). `ffmpeg`/`ffprobe` are optional and never auto-installed; they enable merged 1080p downloads and `--section` clipping. Without `ffmpeg`, yt-dlp falls back to the best single-file format up to `--max-height`. Logs go to stderr so `--json` output stays clean.

| Setting | Effect |
|---|---|
| `SOURCE_ANYTHING_CACHE` | Override the cache directory (default `~/.cache/source-anything`). |
| `YT_DLP=/path/to/yt-dlp` | Use a specific yt-dlp binary. |
| `SOURCE_ANYTHING_NO_INSTALL=1` or `--no-install` | Disable yt-dlp auto-install. |
| `SOURCE_ANYTHING_UA` | Override the descriptive User-Agent for API/page requests. |
| `SOURCE_ANYTHING_WEB_UA` | Override the User-Agent for direct media downloads (no browser spoofing by default). |
| `SOURCE_ANYTHING_CONTACT` | Contact (email/URL) appended to the default User-Agent; recommended for Wikimedia/heavy API use. |
| `PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY` / `UNSPLASH_API_KEY` | Optional stock-lane keys, read from the environment or a project `.env` in the current directory (existing environment values win; only these stock key names are loaded; values are never printed; `.env` is git-ignored). Keyless mode works without them; check status with `sa.py doctor --check-stock`. |

### `sa.py find SUBJECT`

Proactive shot finder. Runs YouTube search (yt-dlp flat search, no API key) and the keyless open sources (Wikimedia Commons, Openverse, Internet Archive, NASA via `scout.py`) at the same time, adds configured optional stock providers, then groups candidates by shot angle. Open results are enriched with licence tier, resolution/duration/size evidence and a `rank_reason`; `--download-open` prefers known open licences and better quality, skips candidates with no usable media, and records a `pick_reason`.

```bash
# Plain subject search: top results
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton"

# Motorsport pack: group by angle and download the top 2 YouTube candidates per angle
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton" --pack motorsport --download 2

# Custom angles override the pack; also pull top open-source results
python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" \
  --angles "wicket,celebration,crowd" --download 2 --download-open 2 --out footage/ind-aus-2023

# Generic shot angles, NASA and Internet Archive only, machine-readable
python3 skills/source-anything/scripts/sa.py find "Artemis" --shots --sources nasa,archive --kind all --json

# Generic b-roll pack: city street, rain, neon, night, crowd, hands, aerial, traffic, slow motion, coffee
python3 skills/source-anything/scripts/sa.py find "rainy city street at night b-roll" --pack broll --angles "rain,neon" --deep --download 1

# Optional stock lane (official APIs; keyless runs still print a ready stock-search prompt)
PEXELS_API_KEY=... python3 skills/source-anything/scripts/sa.py find "rainy city street" --sources stock --kind video
# ...or put PEXELS_API_KEY / PIXABAY_API_KEY / UNSPLASH_ACCESS_KEY in a project .env, then check status:
python3 skills/source-anything/scripts/sa.py doctor --check-stock
```

| Flag | Default | Notes |
|---|---|---|
| `--pack NAME` | — | Built-in pack: `generic`, `broll`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`. `broll` is the generic B-roll pack (soft angle hints, shots duration target, generic `0.42` auto-download floor). |
| `--angles "a,b,c"` | — | Custom shot angles/types, overriding the pack, e.g. `"onboard,overtakes,podium,helmet,interview"`. |
| `--shots` | — | Use the `generic` pack when neither `--pack` nor `--angles` is given. Without any of the three, `find` does a plain subject search — except that a subject ending in `best`/`top` + `shots`/`moments`/`clips`/`highlights` is trimmed and treated as the chosen pack (or `--shots`). |
| `--kind video\|image\|all` | `all` | Media kind for open sources. |
| `--sources LIST` | `all` keyless | Comma list from `youtube,wikimedia,openverse,archive,nasa`, optional `stock`/`pexels`/`pixabay`/`unsplash`, or `all`. Default `all` automatically adds stock providers whose env keys are set; unconfigured requested stock is reported at top level with the needed env var. |
| `--per-angle N` | `3` | YouTube candidates returned per shot angle. |
| `--open-limit N` | `5` | Candidates per open source. |
| `--download N` | off | Download up to the top N YouTube candidates per angle, skipping candidates below the auto-download gates and falling through to the next eligible candidate if one fails. |
| `--download-open N` | off | Download up to the top N open-source results with usable media (direct Wikimedia/Openverse/stock media, NASA asset manifests, archived video with a resolved derivative), preferring Public Domain/CC0 then CC-BY/BY-SA, original archival sources and higher-resolution originals over SD reuploads; known heights below the resolved `--min-height` are skipped and recorded in `download_skips`, unknown dimensions pass with a note. The pick reason appears in Markdown/JSON and `sources.json`. Explicit downloads remain allowed for any licence signal. |
| `--max-duration SECONDS` | `1800` | When downloading, skip YouTube candidates longer than this and move to the next candidate; `0` disables the limit. |
| `--out DIR` | `footage/<subject-slug>` when downloading | Output folder. |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB for downloads, direct and yt-dlp; `0` is unlimited. |
| `--min-confidence X` | `auto` (`0.60` entity/news/sport, `0.42` generic/b-roll) | Auto-download confidence floor (0–1): lower-confidence finalists stay listed with skip reasons but are not auto-fetched. When omitted, generic/b-roll requests use `0.42` and entity/news/sport requests use `0.60`; an explicit value overrides, `0` disables. Low-value flags (blurred/static/end-card/commentary/explainer/etc.) and misleading resolution claims still block auto-download. |
| `--min-height P\|auto` | `auto` | Source-height gate for `--download` and `--download-open`: known heights below the floor stay listed but are skipped with a remedy hint; unknown height passes with a note. `auto` resolves to 1080px for modern requests and 480px for historical/archive queries (years <= 1995, archive terms, archive institutions, `--archive`) or archive-source candidates; explicit `P` overrides, `0` disables. |
| `--archive` | off | Treat the request as archive/historical footage for auto defaults and open original-source preference. |
| `--total-mb N` | `500` | Total projected/actual size budget across `find` auto-downloads; over-budget candidates are skipped with `projected_bytes`; `0` = unlimited. Explicit `download` stays unlimited. |
| `--dry-run` | off | Plan `find` auto-downloads with projected sizes and skip reasons without fetching media or writing files; JSON adds `plan`/`projected_total_bytes`/`budget`. |
| `--no-install` | off | Do not auto-install yt-dlp. |
| `--json` | off | Machine-readable output. |

Packs and their shot angles:

| Pack | Angles |
|---|---|
| `generic` | highlights, best moments, skills, celebration, interview, behind the scenes, slow motion, iconic moments |
| `broll` | city street, rain, neon, night, crowd, hands, aerial, traffic, slow motion, coffee |
| `motorsport` | onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win |
| `cricket` | batting, bowling, wicket, six, century celebration, crowd, interview, training |
| `football` | goals, skills, celebration, crowd, interview, training, press conference |
| `american-football` | touchdowns, catches, celebration, interview, draft highlights, mic'd up |
| `rugby` | tries, big hits, celebration, interview, scrum, crowd |
| `basketball` | dunks, three pointers, celebration, crossover, interview, crowd |

`find` writes `sources.json` and `CREDITS.md` in the output folder whenever it downloads.

### `sa.py download URL [URL ...]`

Downloads media from direct URLs, yt-dlp-supported sites (YouTube, Vimeo, Dailymotion, etc.) and pages with embedded players. Auto behaviour for a page URL: direct media URLs are fetched in pure Python; otherwise `yt-dlp` is tried first, then the embedded extractor.

```bash
python3 skills/source-anything/scripts/sa.py download "URL" --out downloads
python3 skills/source-anything/scripts/sa.py download "URL" --out footage/race --section 00:04:25-00:04:43
python3 skills/source-anything/scripts/sa.py download "https://example.com/launch" --embedded --limit 3 --out footage/launch
```

| Flag | Default | Notes |
|---|---|---|
| `--out DIR` | `downloads` | Output folder. |
| `--embedded` | off | Skip page-level yt-dlp; parse the page HTML for embedded media. |
| `--section START-END` | — | e.g. `00:04:25-00:04:43`; timestamp or seconds; requires ffmpeg (yt-dlp download path). |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB for any downloaded file (direct or yt-dlp); `0` is unlimited. |
| `--limit N` | `1` | How many embedded candidates to pull when using `--embedded`. |
| `--no-install` | off | Do not auto-install yt-dlp. |
| `--json` | off | Machine-readable output. |

**Embedded extractor.** Parses `<video>`/`<source>` tags, Open Graph and Twitter video meta, JSON-LD `VideoObject` `contentUrl`/`embedUrl`, inline player config URLs (`.mp4`, `.webm`, `.mov`, `.m4v`, `.m3u8`, `.mpd`) and player `<iframe>`s. Stream and iframe candidates are delegated to `yt-dlp`; plain direct-media candidates are fetched with Python `urllib` using the page as `Referer`. No browser automation. The extractor also detects CC/licence links on the page when present.

Each successful download appends an entry to `<out>/sources.json` and regenerates `<out>/CREDITS.md` (`license`, `license_url`, `rights_note`, `method`, `section` and file facts). The schema is in [rights.md](rights.md).

### `sa.py inspect URL [URL ...]` and `sa.py doctor`

```bash
# List embedded/direct media candidates without downloading: kind, source, URL, licence link, page title
python3 skills/source-anything/scripts/sa.py inspect "https://example.com/press-kit" --json

# Show Python version, yt-dlp path/version, ffmpeg/ffprobe availability, cache dir
python3 skills/source-anything/scripts/sa.py doctor
python3 skills/source-anything/scripts/sa.py doctor --install --json   # install yt-dlp into the cache if missing
python3 skills/source-anything/scripts/sa.py doctor --check-stock     # configured/missing stock keys (env or project .env) + keyless prompt
```

## 2. Query grammar

Build every query from four slots:

```text
[exact entity] + [context: event / season / venue / date] + [asset type] + [format or angle]
```

Examples:

- `"Abu Dhabi Grand Prix" 2021 final lap onboard` → entity + event + moment + angle
- `"India vs Australia" 2023 World Cup final highlights` → teams + event + asset type
- `"Pixel 10" press kit official renders` → product + asset type + format
- `"1966 World Cup final" archive film` → event + era + asset type
- `"Arcane" scene pack Jinx powder workshop` → title + asset type + scene detail

**Asset types to try:** `press kit`, `press assets`, `media kit`, `brand assets`, `b-roll`, `product film`, `launch film`, `official trailer`, `keynote`, `highlights`, `extended highlights`, `full replay`, `press conference`, `interview`, `behind the scenes`, `training`, `mic'd up`, `archive`, `restored 4K`, `documentary`, `featurette`, `scene pack`, `clip pack`, `green screen`.

Vary one slot at a time. If the official name fails, try the nickname, sponsor name, local-language name and abbreviation:

- Leagues and events: `F1` / `Formula 1` / `Formula One`; `UCL` / `Champions League`; `IPL` / `Indian Premier League`; `PKL` / `Pro Kabaddi League`.
- People and places: diacritics, transliterations, former names, rebrands (`Hotstar` → `JioHotstar`, `Europa League` → `UEFA Europa League`).
- Products: codename, model number, regional name.

## 3. Web search operators

Search engines differ slightly; these work in most and in agent web-search tools:

| Pattern | Use |
|---|---|
| `site:youtube.com "<entity>" highlights` | Official or fan clips on YouTube |
| `site:vimeo.com "<entity>"` | Brand films, animation, CC uploads |
| `site:archive.org "<entity>"` | Archive.org items indexed by search engines |
| `site:commons.wikimedia.org "<entity>"` | Commons file pages |
| `site:<official-domain> (press OR media OR newsroom OR brand)` | First-party kits |
| `"<product>" "press kit" filetype:pdf` | Press kits often ship as PDFs or zips |
| `"<event>" "<year>" keynote full` | Full event replays |
| `after:2024-01-01 before:2024-12-31 "<entity>"` | Date-bounded results (support varies by engine) |
| `"<title>" "scene pack" -shorts` | Fan clip packs, excluding Shorts |
| `"<entity>" b-roll 4K` | Stock or official B-roll |

Search operators are hints, not guarantees. If a site's search engine ignores a filter, switch to its own API or search page.

## 4. YouTube: discovery, inspection, clipping

YouTube is where most real-world footage surfaces first, especially sport, launches, interviews and scene packs. Use it for discovery and download through `sa.py` or `yt-dlp`, record the licence signal, and let the user decide on use.

If `yt-dlp` is not on `PATH`, run `python3 skills/source-anything/scripts/sa.py doctor --install`; the binary lands in `~/.cache/source-anything/bin/` (the file name varies by platform, e.g. `yt-dlp_macos` on macOS, `yt-dlp.exe` on Windows).

### Search filters

YouTube's filter panel changed in January 2026: **Sort by** became **Prioritize** (Relevance / Popularity), the newest-first sort and "Last hour" were removed, and **Shorts** became its own Type. The late-2026 groups are:

- **Type:** Videos, Shorts, Channels, Playlists, Movies
- **Duration:** Under 3 minutes, 3–20 minutes, Over 20 minutes
- **Upload date:** Today, This week, This month, This year
- **Features:** Live, 4K, HD, Subtitles/CC, Creative Commons, 360°, VR180, 3D, HDR, Location, Purchased
- **Prioritize:** Relevance, Popularity

Use **Features → Creative Commons** when you need reusable footage, **Type → Videos** to escape Shorts, and **Upload date** for recency. The Creative Commons filter currently resolves to `sp=EgIwAQ%253D%253D`:

```text
https://www.youtube.com/results?search_query=<url-encoded-query>&sp=EgIwAQ%253D%253D
```

YouTube changes filter codes without notice; if a URL parameter stops working, use the UI or the [YouTube Data API](https://developers.google.com/youtube/v3) with your own key. The CC filter only finds uploads whose creator marked them CC BY — it does not catch reuploaded copyrighted material.

Quotes favour exact phrases and a leading minus removes a word in YouTube search, but neither is documented or strict. Use multiple short queries instead of one long one.

### Metadata-only discovery with `yt-dlp`

No download, no API key. `sa.py find` already runs flat YouTube searches per angle; for hand-tuned queries start with a small batch and widen only if needed:

```bash
yt-dlp "ytsearch12:India vs Australia 2023 World Cup final highlights" \
  --flat-playlist --print "%(title)s | %(channel)s | %(duration_string)s | %(view_count)s | %(webpage_url)s"
```

Scan a channel's recent uploads:

```bash
yt-dlp --flat-playlist --playlist-end 30 "https://www.youtube.com/@Formula1/videos" \
  --print "%(title)s | %(duration_string)s | %(webpage_url)s"
```

Swap `/videos` for `/shorts`, `/streams` or `/playlists`. Playlists often group exactly what an edit needs (e.g. "Race Highlights", "Keynotes", "Press Conferences").

Inspect one video without downloading it (chapters are gold for finding a moment):

```bash
yt-dlp --skip-download \
  --print "%(title)s | %(uploader)s | %(upload_date)s | %(duration_string)s" \
  --print "%(chapters)j" \
  --print "%(thumbnail)s" \
  "https://www.youtube.com/watch?v=VIDEO_ID"
```

Check available subtitles, then fetch captions for quote/scene search:

```bash
yt-dlp --list-subs "URL"
yt-dlp --skip-download --write-subs --write-auto-subs \
  --sub-langs "en.*,hi.*,es.*,fr.*" --sub-format vtt \
  -o "work/%(id)s.%(ext)s" "URL"
```

### Downloading selected moments

Try a section download first. With `sa.py` (requires `ffmpeg` on the yt-dlp path):

```bash
python3 skills/source-anything/scripts/sa.py download "URL" \
  --section 00:04:25-00:04:43 --max-height 1080 --out assets
```

Or with `yt-dlp` directly:

```bash
yt-dlp -f "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/b" \
  --download-sections "*00:04:25-00:04:43" --force-keyframes-at-cuts \
  --merge-output-format mp4 -o "assets/%(id)s [%(section_start)s-%(section_end)s].%(ext)s" "URL"
```

If a section download fails (some live, premiere or DRM-protected videos), do not try to bypass the protection. Fall back to the full file when it downloads normally, then trim locally:

```bash
# Fast, keyframe-aligned copy
ffmpeg -ss 00:04:25 -i full.mp4 -t 18 -c copy clip.mp4

# Frame-accurate re-encode (slower)
ffmpeg -i full.mp4 -ss 00:04:25 -t 18 -c:v libx264 -preset fast -crf 18 -c:a aac -b:a 192k clip.mp4
```

For multiple moments, run `--download-sections` once per range or cut each from the full file. Record source URL, exact timecodes and the licence signal in `sources.json`; `sa.py` does this automatically for downloads it makes.

### `yt-dlp` etiquette

- Use metadata-only calls first; a handful of `ytsearch` calls is usually enough.
- Some channels or networks trigger "confirm you are not a bot". Wait and retry later, use a browser where a human could pass the check, or move to another source. Never use browser cookies or spoofed clients to get around a block.
- Heavy listing can trigger rate limits that last hours. Prefer channel pages and playlists over dozens of searches.
- Keep `yt-dlp` current; YouTube changes break old versions.
- Downloading a video does not change its licence. A Creative Commons mark or explicit permission is a positive licence signal; otherwise record it as flagged (tier C). `sa.py` stores the signal in `sources.json`; the user decides on clearance.

## 5. Scene packs and clip compilations

A "scene pack" is a compilation of short clips from a film, series, anime, game, stream or event, usually re-uploaded by a fan for edits. The uploader almost never owns the underlying footage, so a title like "no copyright" or "free to use" is a claim, not a licence.

**Use scene packs to find shots, and record where each one comes from:**

1. Search for `"<title>" scene pack`, `"<title>" clip pack`, `"<franchise>" green screen pack`, `"<title>" no copyright clips`, `"<topic>" b-roll pack`.
2. Use `sa.py find "<title> scene pack" --download 2`, `sa.py inspect` or `yt-dlp` metadata-only discovery to scan titles, descriptions and chapters. Check the channel's About/description for an actual licence statement, permission or original-creator status.
3. Trace each useful shot to its original source: the studio/publisher trailer, the official press kit, the game publisher's asset page, the league or team channel, or a stock/CC library.
4. Record both signals in `sources.json` (the fan upload and the original rights holder) and tell the user. If they need a cleaner licence position, point to the alternatives below.

**Cleaner routes when a fan pack's licence signal is not enough**

- Publisher/studio press portals and official trailers; game press kits from the publisher's newsroom.
- Pexels, Pixabay, Mixkit and Coverr for generic B-roll and green-screen elements.
- Wikimedia Commons and Internet Archive for open/archival material.
- NASA, ESA and museum open access for science and space.
- The user's own capture from a game or software they are licensed to capture, labelled if from a pre-release.

If the user needs a cleared copy of a specific copyrighted scene, that is a clearance conversation with the rights holder; name the route for them.

## 6. Open archive recipes

### `scout.py` and `sa.py find` (no keys)

```bash
# One-pass finder: YouTube + all open sources, grouped by angle, with downloads
python3 skills/source-anything/scripts/sa.py find "cricket century" --angles "batting,celebration,crowd" --download-open 2

# Standalone scout: video candidates from open sources (Openverse is images-only, so it is skipped)
python3 skills/source-anything/scripts/scout.py "cricket highlights" --kind video --limit 5

# Restrict sources and get JSON for downstream filtering
python3 skills/source-anything/scripts/scout.py "Apollo 11" --kind all --source wikimedia,archive,nasa --limit 8 --json

# Use a source-specific Lucene query with Internet Archive
python3 skills/source-anything/scripts/scout.py "collection:(prelinger) AND title:(factory)" --source archive --kind video --json
```

What each source covers:

| Source | Kinds | How the query is used | Key fields returned |
|---|---|---|---|
| Wikimedia Commons | image, video | Appends `filetype:video` or `filetype:bitmap` to CirrusSearch | `page_url`, direct `media_url`, licence, author, `width`/`height`/`duration`/`size_bytes`, `license_tier` |
| Openverse | image | Plain keywords; anonymous API | `page_url` (original), direct `media_url`, CC licence code/tier, dimensions |
| Internet Archive | image, video | Plain text requires all significant words (stopwords and `vs` dropped, up to 10) in the **title**; Lucene syntax (`title:`, `subject:`, `description:`, `collection:`, `AND`, `OR`) passes through; `mediatype` is added automatically | `page_url`, thumbnail, `license_url`, author, identifier, resolved video `media_url`/dimensions when available |
| NASA | image, video | Keyword search on the NASA Image and Video Library | `page_url`, thumbnail, `assets_url` for renditions |
| Pexels / Pixabay (optional keys) | video, image | Official APIs; queries in visual terms | `page_url`, direct `media_url`, author, dimensions/duration, license/tier |
| Unsplash (optional key) | image | Official photo API | `page_url`, direct `media_url`, author, dimensions, license/tier |

Notes:

- Results are **candidates**. `scout.py` and `sa.py` surface licence metadata and a `license_tier` but cannot verify it; open the page.
- `sa.py find` filters open-source hits to titles that mention most of the subject (60% coverage, 0.5 proximity for full-coverage titles), ranks known open licences and better resolution/duration first, and attaches `rank_reason`; standalone `scout.py` returns ranked API results. `find` downloads the top usable open result first when `--download-open` is used and prints why it was picked, so subject names matter: use `"Apollo 11"`, not `"moon stuff"`.
- Open-source failures are reported, not hidden: `sa.py find` copies `scout` errors into its top-level `errors` (prefixed `open:<source>/<kind>`) and shows them in Markdown under "Notes and errors". One media kind can fail while the other still returns results. Requested stock keys that are missing appear as top-level `stock` errors with an actionable prompt.
- Wikimedia search occasionally returns `cirrussearch-too-busy-error`; the script retries up to five attempts (Retry-After-aware 2s/4s/8s/16s backoff with jitter, cap 30s), then tries bounded MediaSearch REST + File-title lookup / category-members / Wikipedia-Wikidata fallbacks and reports fallback use or the combined failure under `errors`. Recent identical successful queries are cached in-process for 300s. Retry later or use explicit `File:` titles/category queries if a lane is still busy.
- Internet Archive plain queries target the title only, because its full-text and subject indexes are much noisier. If an item looks right but is missing, pass explicit Lucene syntax such as `title:(...)` or `description:(...)`. Video hits are enriched with a derivative URL and dimensions; items with no video derivative are not auto-downloaded.
- NASA's search result does not include the final file. `sa.py find --download-open` resolves the asset manifest for you; by hand, fetch `curl -sS "https://images-api.nasa.gov/asset/<nasa_id>"` and pick the `~orig` / `~large` rendition.
- Stock lane: Pexels/Pixabay/Unsplash official APIs run only when their optional keys are set in the environment or a project `.env` (environment values win; only known stock key names are loaded; key values are never printed); `sa.py doctor --check-stock` reports configured/missing providers and prints the keyless prompt. Mixkit and Coverr have no public search API and rely on the printed lane-3 prompt/site search; no keyless stock API is invented. Never bypass auth, keys or rate limits. Each stock clip still needs its item-page URL, creator, licence name/URL and restrictions verified and recorded.
- Set a contactable User-Agent if you call these APIs heavily: `export SOURCE_ANYTHING_CONTACT="you@example.com"` (or override with `SOURCE_ANYTHING_UA="your-project/1.0 (you@example.com)"`). Direct media downloads use a descriptive non-browser User-Agent and honour bounded `Retry-After` waits; see [download-reliability.md](download-reliability.md).

### Wikimedia Commons by hand

```bash
curl -sS -A "source-anything/0.3 (media research; you@example.com)" \
  "https://commons.wikimedia.org/w/api.php?action=query&format=json&formatversion=2&generator=search&gsrsearch=cricket%20filetype:video&gsrnamespace=6&gsrlimit=5&prop=imageinfo&iiprop=url%7Cmime%7Csize%7Cextmetadata&iiurlwidth=640"
```

- `gsrnamespace=6` is the File namespace. `iiprop=extmetadata` supplies licence, author and date; `size` supplies width, height, size and (when available) duration.
- Browse categories with the Commons search box: `incategory:"Videos of cricket"` or start at `Category:Videos of sports`.
- Direct video URLs are frequently `.webm` or `.ogv`. Convert with `ffmpeg -i input.webm -c:v libx264 -crf 18 -c:a aac output.mp4` if the editor needs H.264.
- Pace anonymous requests and use a descriptive User-Agent with contact; Commons throttles generic agents and spoofed browser strings. On HTTP 429 honour `Retry-After` and wait; `sa.py` caps retries and stops cleanly on long waits.

### Internet Archive by hand

```bash
# Search
curl -sS "https://archive.org/advancedsearch.php?q=title%3A%28cricket%29%20AND%20mediatype%3A%28movies%29&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=licenseurl&fl%5B%5D=rights&rows=10&output=json"

# List video files inside a chosen item
curl -sS "https://archive.org/metadata/<identifier>" | python3 -c \
  'import json,sys; d=json.load(sys.stdin); [print(f["name"], f.get("format","")) for f in d.get("files", []) if f["name"].lower().endswith((".mp4",".webm",".mov",".ogv"))]'
```

- Direct file URL shape: `https://archive.org/download/<identifier>/<file name>` (URL-encode spaces).
- `licenseurl` is absent on many items. An item can be public domain, infringing, or orphaned; the item description and collection notes are your evidence. If rights are unclear, record it as flagged tier C and tell the user.
- Prefer MP4/M4V derivatives when present; OGV/MPEG-2 originals may be huge.

### Openverse by hand

```bash
curl -sS -A "source-anything/0.2 (media research)" \
  "https://api.openverse.org/v1/images/?q=cricket&page_size=5"
```

The API also has `/v1/audio/` (CC music and SFX), but no video endpoint. Anonymous requests are rate-limited; heavy use needs a free token. Licences are per result and include NC/ND/SA variants.

### Other API starting points

- **NASA:** `https://images-api.nasa.gov/search?q=<query>&media_type=video|image&page_size=10`
- **The Met:** `https://collectionapi.metmuseum.org/public/collection/v1.1/search?q=<query>&hasImages=true&limit=10` — the old `/v1/search` was retired on 2026-10-01. Only objects flagged public domain are open access.
- **Flickr:** public feeds (`flickr.com/services/feeds/photos_public.gne?tags=<tag>&format=json&nojsoncallback=1`) need no key but are tag-limited. Full search and Commons filtering need a free API key.

## 7. Reddit and community leads

- `site:reddit.com/r/<subreddit> "<entity>" highlights` often surfaces clips faster than YouTube search.
- Reddit search supports qualifiers such as `title:` (and `flair:` on many subreddits); sort by Top → All time for the canonical moment.
- Streamable, X, TikTok and streamable mirrors disappear and are watermarked. Use them to identify the exact date, minute and rights holder, then find the official version.
- Subreddit names change and some are restricted. If one returns nothing, search Reddit globally for the entity name.

## 8. Verify before you deliver

Run this checklist on every finalist:

1. **Entity check** — exact team/player, event + season + date, product model, venue. Read the description, not just the title.
2. **Frame check** — open the real-frame contact sheet (auto-generated after download under `<out>/previews/<slug>-<hash>/contact-sheet.jpg`, or create one with `sa.py preview URL --out previews`). Look at identity, kit/sponsor/year, stray caption, watermark, crop/bars and odd frames; an uploader thumbnail (`thumbnail_only`) is not a frame check. Record your verdict with `sa.py review <out-or-file> --verdict pass|reject|uncertain --matches "what you saw" --issues "problems"`.
3. **File check** — `ffprobe` for codec, resolution, frame rate and duration; decode check with `ffmpeg -v error -i file -f null -`.
4. **Licence signal check** — licence line on the source page, author/credit, restrictions (editorial, NC, ND, SA, no AI, platform-only). Screenshot or quote the evidence if the page is likely to change.
5. **Provenance check** — page URL, direct file URL, download date, timecode, credit line. `sa.py` writes these on download; add `shot`, `beat`, `changes` and any clip timecode by hand.

If candidate footage shows two teams in generic kits with no scoreboard, no readable signage and a vague description, assume it is the wrong match until proven otherwise.

## 9. Stop rules and fallbacks

Stop searching a source after two failed queries or two blocked attempts. Never work around DRM, paywalls, logins or bot challenges; move on instead. Then:

1. Switch source (official → archive → stock → platform).
2. Reword one slot: use a different name, date-range, language or asset type.
3. Offer a concrete fallback: a still image with motion, a map/data graphic, a licensed route with the rights holder named, or a labelled generation.
4. Tell the user which beat is unfilled and why. An honest gap is cheaper than a wrong clip.

# Search playbooks

How to find the exact asset without wasting tokens, downloads or time. Commands assume `curl`, `yt-dlp` and `ffmpeg` are on `PATH`; `scout.py` needs only Python 3.9+.

## 1. Query grammar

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

## 2. Web search operators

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

## 3. YouTube: discovery, inspection, clipping

YouTube is where most real-world footage surfaces first, especially sport, launches, interviews and scene packs. Use it for discovery by default; download only what you are entitled to download and use.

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

No download, no API key. Start with a small batch and widen only if needed:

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

### Clipping only the seconds you need

When you are authorised to download, try a section download first:

```bash
yt-dlp -f "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]" \
  --download-sections "*00:04:25-00:04:43" --force-keyframes-at-cuts \
  --merge-output-format mp4 -o "assets/%(id)s.%(ext)s" "URL"
```

If section downloads fail (some live, premiere or DRM-protected videos), do not bypass the protection. Download the full file only if you are allowed to, then trim locally:

```bash
# Fast, keyframe-aligned copy
ffmpeg -ss 00:04:25 -i full.mp4 -t 18 -c copy clip.mp4

# Frame-accurate re-encode (slower)
ffmpeg -i full.mp4 -ss 00:04:25 -t 18 -c:v libx264 -preset fast -crf 18 -c:a aac -b:a 192k clip.mp4
```

For multiple moments, run `--download-sections` once per range or cut each from the full file. Record source URL and exact timecodes in `sources.json`.

### `yt-dlp` etiquette

- Use metadata-only calls first; a handful of `ytsearch` calls is usually enough.
- Some channels or networks trigger "confirm you are not a bot". Wait and retry later, use a browser where a human could pass the check, or move to another source. Never use browser cookies or spoofed clients to get around a block.
- Heavy listing can trigger rate limits that last hours. Prefer channel pages and playlists over dozens of searches.
- Keep `yt-dlp` current; YouTube changes break old versions.
- Downloading a video does not change its licence. A Creative Commons mark, explicit permission or your own footage is what makes reuse lawful; otherwise treat it as tier C.

## 4. Scene packs and clip compilations

A "scene pack" is a compilation of short clips from a film, series, anime, game, stream or event, usually re-uploaded by a fan for edits. The uploader almost never owns the underlying footage, so a title like "no copyright" or "free to use" is a claim, not a licence.

**Use scene packs to discover, not to clear:**

1. Search for `"<title>" scene pack`, `"<title>" clip pack`, `"<franchise>" green screen pack`, `"<title>" no copyright clips`, `"<topic>" b-roll pack`.
2. Use `yt-dlp` metadata-only discovery to scan titles, descriptions and chapters. Check the channel's About/description for an actual licence statement, permission or original-creator status.
3. Trace each useful shot to its original source: the studio/publisher trailer, the official press kit, the game publisher's asset page, the league or team channel, or a stock/CC library.
4. Use only shots whose original source is open/cleared, or whose reuse is permitted for your specific output. If neither is true, keep the pack as a reference for a shot list or recreate the look with cleared footage.

**Cleaner alternatives to fan packs**

- Publisher/studio press portals and official trailers; game press kits from the publisher's newsroom.
- Pexels, Pixabay, Mixkit and Coverr for generic B-roll and green-screen elements.
- Wikimedia Commons and Internet Archive for open/archival material.
- NASA, ESA and museum open access for science and space.
- Your own capture from a game or software you are licensed to capture, labelled if from a pre-release.

If a client insists on a specific copyrighted scene, that is a clearance conversation, not a search problem.

## 5. Open archive recipes

### `scout.py` (no keys)

```bash
# Video candidates from all four sources (Openverse is images-only, so it is skipped)
python3 scripts/scout.py "cricket highlights" --kind video --limit 5

# Restrict sources and get JSON for downstream filtering
python3 scripts/scout.py "Apollo 11" --kind all --source wikimedia,archive,nasa --limit 8 --json

# Use a source-specific Lucene query with Internet Archive
python3 scripts/scout.py "collection:(prelinger) AND title:(factory)" --source archive --kind video --json
```

What each source covers:

| Source | Kinds | How the query is used | Key fields returned |
|---|---|---|---|
| Wikimedia Commons | image, video | Appends `filetype:video` or `filetype:bitmap` to CirrusSearch | `page_url`, direct `media_url`, licence, author |
| Openverse | image | Plain keywords; anonymous API | `page_url` (original), direct `media_url`, CC licence code |
| Internet Archive | image, video | Plain text searches `title` + `subject`; Lucene syntax (`title:`, `collection:`, `AND`, `OR`) passes through; `mediatype` is added automatically | `page_url`, thumbnail, `license_url`, author |
| NASA | image, video | Keyword search on the NASA Image and Video Library | `page_url`, thumbnail, `assets_url` for renditions |

Notes:

- Results are **candidates**. `scout.py` surfaces licences but cannot verify them; open the page.
- Wikimedia search occasionally returns `cirrussearch-too-busy-error`; the script retries, then reports it under `errors`. Retry later or use category pages.
- Internet Archive plain queries look in title and subject to cut noise; full-text search is much broader and much messier. If an item looks right but is missing, try explicit `description:(...)`.
- NASA's search result does not include the final file. Fetch the asset manifest:
  `curl -sS "https://images-api.nasa.gov/asset/<nasa_id>"` and pick the `~orig` / `~large` rendition.
- Set a contactable User-Agent if you call these APIs heavily: `export SOURCE_ANYTHING_UA="your-project/1.0 (you@example.com)"`.

### Wikimedia Commons by hand

```bash
curl -sS -A "source-anything/0.1 (media research)" \
  "https://commons.wikimedia.org/w/api.php?action=query&format=json&formatversion=2&generator=search&gsrsearch=cricket%20filetype:video&gsrnamespace=6&gsrlimit=5&prop=imageinfo&iiprop=url%7Cmime%7Cextmetadata&iiurlwidth=640"
```

- `gsrnamespace=6` is the File namespace. `iiprop=extmetadata` supplies licence, author and date.
- Browse categories with the Commons search box: `incategory:"Videos of cricket"` or start at `Category:Videos of sports`.
- Direct video URLs are frequently `.webm` or `.ogv`. Convert with `ffmpeg -i input.webm -c:v libx264 -crf 18 -c:a aac output.mp4` if the editor needs H.264.
- Pace anonymous requests and use a descriptive User-Agent; Commons throttles generic agents.

### Internet Archive by hand

```bash
# Search
curl -sS "https://archive.org/advancedsearch.php?q=title%3A%28cricket%29%20AND%20mediatype%3A%28movies%29&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=licenseurl&fl%5B%5D=rights&rows=10&output=json"

# List video files inside a chosen item
curl -sS "https://archive.org/metadata/<identifier>" | python3 -c \
  'import json,sys; d=json.load(sys.stdin); [print(f["name"], f.get("format","")) for f in d.get("files", []) if f["name"].lower().endswith((".mp4",".webm",".mov",".ogv"))]'
```

- Direct file URL shape: `https://archive.org/download/<identifier>/<file name>` (URL-encode spaces).
- `licenseurl` is absent on many items. An item can be public domain, infringing, or orphaned; the item description and collection notes are your evidence. If rights are unclear, treat it as tier C and find another source.
- Prefer MP4/M4V derivatives when present; OGV/MPEG-2 originals may be huge.

### Openverse by hand

```bash
curl -sS -A "source-anything/0.1 (media research)" \
  "https://api.openverse.org/v1/images/?q=cricket&page_size=5"
```

The API also has `/v1/audio/` (CC music and SFX), but no video endpoint. Anonymous requests are rate-limited; heavy use needs a free token. Licences are per result and include NC/ND/SA variants.

### Other API starting points

- **NASA:** `https://images-api.nasa.gov/search?q=<query>&media_type=video|image&page_size=10`
- **The Met:** `https://collectionapi.metmuseum.org/public/collection/v1.1/search?q=<query>&hasImages=true&limit=10` — the old `/v1/search` was retired on 2026-10-01. Only objects flagged public domain are open access.
- **Flickr:** public feeds (`flickr.com/services/feeds/photos_public.gne?tags=<tag>&format=json&nojsoncallback=1`) need no key but are tag-limited. Full search and Commons filtering need a free API key.

## 6. Reddit and community leads

- `site:reddit.com/r/<subreddit> "<entity>" highlights` often surfaces clips faster than YouTube search.
- Reddit search supports qualifiers such as `title:` (and `flair:` on many subreddits); sort by Top → All time for the canonical moment.
- Streamable, X, TikTok and streamable mirrors disappear and are watermarked. Use them to identify the exact date, minute and rights holder, then find the official version.
- Subreddit names change and some are restricted. If one returns nothing, search Reddit globally for the entity name.

## 7. Verify before you commit

Run this checklist on every finalist:

1. **Entity check** — exact team/player, event + season + date, product model, venue. Read the description, not just the title.
2. **Frame check** — thumbnail or contact sheet at the actual crop; no watermark, wrong kit, wrong sponsor, wrong year, stray caption or letterbox.
3. **File check** — `ffprobe` for codec, resolution, frame rate and duration; decode check with `ffmpeg -v error -i file -f null -`.
4. **Rights check** — licence line on the source page, author/credit, restrictions (editorial, NC, ND, SA, no AI, platform-only). Screenshot or quote the evidence if the page is likely to change.
5. **Provenance check** — page URL, direct file URL, download date, timecode, credit line. Do it now; it is much harder after the edit is rendered.

If candidate footage shows two teams in generic kits with no scoreboard, no readable signage and a vague description, assume it is the wrong match until proven otherwise.

## 8. Stop rules and fallbacks

Stop searching a source after two failed queries or two blocked attempts. Then:

1. Switch source (official → archive → stock → platform).
2. Reword one slot: use a different name, date-range, language or asset type.
3. Offer a concrete fallback: a still image with motion, a map/data graphic, a licensed route with the rights holder named, or a labelled generation.
4. Tell the user which beat is unfilled and why. An honest gap is cheaper than a wrong clip.

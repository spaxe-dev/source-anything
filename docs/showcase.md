# Showcase: worked examples

> **Snapshot note.** Section 0 shows trimmed outputs from the merged **v0.3.0** build (2026-12-22, research + verification + hardened downloads/licence signals). Sections 1–3 are deeper transcripts captured on the v0.2.1 build (`5d20f93`, 2026-12-21); they remain accurate as historical examples of media acquisition and failure modes, but candidate ordering and fields have since improved (confidence/signals, structured licence fields, codec fields, research section).

Read these as representative transcripts, not a fixed dataset. Search results, candidate order, available formats, file sizes and upstream errors (403s, 429s, timeouts) vary by day, region and load; an earlier run the same evening produced different winners and errors, noted where relevant. Lines marked `...` are trimmed; everything else is copied from the terminal.

> **Licence signals are recorded, not clearance.** Every file below was fetched by the tool at the operator's request, and the tool grants no licence to any of it. See [DISCLAIMER.md](../DISCLAIMER.md) and [limitations.md](limitations.md).

## 0. Merged v0.3.0 build — current behavior (2026-12-22)

Captured on Linux/Python 3.14.10 with `/tmp/yt-dlp` 2026.12.12 and ffmpeg/ffprobe 9.1. These are trimmed real outputs from the merged flaw-fix build.

**Research-first discovery (keyless).**

```bash
python3 skills/source-anything/scripts/sa.py research "Lewis Hamilton" --limit 6
```

```text
## Research — Lewis Hamilton
**Entity:** Lewis Hamilton — British racing driver (born 1985)
- Official website: https://www.lewishamilton.com/
- YouTube: https://www.youtube.com/channel/UCHl4MB8UalGLUydbWdBzG1Q
### Official sources (11)
- **official_website** · confidence 0.97 — Wikidata P856 (official website)
  https://www.lewishamilton.com/
...
### Page & media candidates (1)
1. **YouTube channel (lewishamilton)** — embed · video · confidence 0.78 · official site
   https://www.youtube.com/user/lewishamilton
```

Live note: `lewishamilton.com` is a sparse Squarespace landing page with no press/media page, so research returns 11 official/reference sources and one video-platform candidate. That is the honest result, not a promise of press assets on every official site.

**Open-web discovery for obscure media.** With no search-provider key configured, the host agent used its own web search for `rare 1906 San Francisco earthquake film archive footage watch` and saved four result URLs (a museum page, a restoration non-profit, an article and an Internet Archive item) to a text file, then ran:

```bash
python3 skills/source-anything/scripts/sa.py discover "1906 San Francisco earthquake footage" \
  --url-file /tmp/discover-demo-urls.txt --no-provider --depth 1 --max-pages 8 --json
```

```text
pages fetched: 8 (sfmuseum.org/loc/movie.html, filmpreserve.org/restoration/..., archive.org/details/chi_000029,
                filmpreserve.org/feed/, archive.org/search.php?..., sfmuseum movie0/movie2/movie3 pages)
1-5 direct/video  archive.org chi_000029 media (access .mp4/.ogv/.HD.mp4 + embed variant, embedded, score 6.8)
6   iframe/video  https://player.vimeo.com/video/1076737285?...                         (embedded on filmpreserve.org)
7-10 direct/image lcweb2.loc.gov frames + filmpreserve poster                          (img links, score 3.7-3.8)
skipped: asmp.org returned HTTP 403 Forbidden: access blocked, rate-limited or behind a challenge; not bypassed
         35 lower-ranked links not fetched: page limit 8 reached
errors: 1 (the 403); stats.media_candidates=10 (after filtering tracker/UI images)
```

The Vimeo restoration embed and the Archive item's media were never in the fixed YouTube/Commons/Openverse/NASA APIs for that query; they came from crawling the host-search result pages and following relevant one-hop links. The same page-budget/robots checks skipped the blocked article rather than bypassing it.

**Verification + optional deep evidence.**

```bash
YT_DLP=/tmp/yt-dlp python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton" \
  --angles "onboard,helmet" --per-angle 1 --sources youtube --deep --json
```

```text
verification: engine=verify, deep=True, deep_checked=2
onboard | confidence 0.912 | TLonboard | "Lewis Hamilton onboard race start | 2025 Austrian GP"
  signals: subject_exact, angle_match, duration_fit, sport_match | deep status: no_data
helmet  | confidence 0.956 | Mercedes-AMG PETRONAS F1 Team | "Unboxing F1: Lewis Hamilton's new 2016 helmet"
  signals: subject_exact, angle_match, verified_channel, duration_fit | deep status: ok, 2 matched moments
```

Deep status `no_data` simply means no chapters/English captions were found; confidence is unchanged rather than penalized.

**Visual verification — real sampled frames + contact sheet + recorded review.**

`sa.py download` (and `find --download`) automatically extracts six sampled frames into a contact sheet when ffmpeg/ffprobe are on `PATH`; `sa.py preview URL` does the same before download by sampling short low-res preview segments. The JPEG was opened and inspected by the agent; `review` stored the verdict and contact-sheet SHA-256:

```bash
python3 skills/source-anything/scripts/sa.py download "https://www.youtube.com/watch?v=hzApsIPHRwo" \
  --out /tmp/sa-visual-demo --max-height 360 --max-duration 120
```

```text
[saved] 2,873,948 bytes -> previews/watch-footage-from-the-1969-apollo-11-mo-21dd68/contact-sheet.jpg
visual: evidence_type=video_frames, frame_count=6, decoded 640x360 h264/aac
mechanical: brightness 62.73, detail 7.39, motion 36.53, pillarbox 22.9%,
            warning "pillarbox bars detected (~23% of frame width)"
```

What the six frames actually showed: 1969 Apollo 11 archive footage — crew in suits, spacecraft/launch hardware, and an astronaut on the lunar surface with a flag. Also visible: an AP Archive watermark (top-left), a "CAPE CANAVERAL, FLORIDA / JULY 16TH 1969" caption, and ~23% pillarbox bars. The metadata/quota alone would not have revealed the watermark or bars.

```bash
python3 skills/source-anything/scripts/sa.py review /tmp/sa-visual-demo \
  --verdict pass --reviewer parent-agent \
  --matches "1969 Apollo 11 archive footage: crew in suits, spacecraft/launch hardware, astronaut on lunar surface with flag" \
  --notes "Frames match the subject; visible AP Archive watermark, July 16 1969 caption, and ~23% pillarbox bars — crop/credit before use."
```

```text
Recorded visual review ...: pass (6 frame(s), sheet sha256 02e5d44bad7e…).
CREDITS.md:
- **Contact sheet:** `previews/watch-footage-from-the-1969-apollo-11-mo-21dd68/contact-sheet.jpg` (...)
- **Visual review:** pass (...) — matches: ... — notes: ...
- **Visual warnings:** pillarbox bars detected (~23% of frame width)
```

`sa.py preview URL` also works before downloading: it sampled real frames from three short low-resolution preview segments of the same video and mechanically flagged the same pillarbox bars. A `thumbnail_only` fallback is labelled as uploader artwork, not frame evidence, and cannot receive a `pass` verdict.

**Editor-ready download + structured licence signal.**

```bash
YT_DLP=/tmp/yt-dlp python3 skills/source-anything/scripts/sa.py download \
  "https://www.youtube.com/watch?v=YulAIPiwaVA" --max-height 360 --max-duration 60 --out /tmp/sa-merged-smoke
```

Manifest excerpt from the real `sources.json`:

```text
file=…[YulAIPiwaVA].mp4  method=yt-dlp  duration=17.694  bytes=500865
video_codec=h264  audio_codec=aac  container=mp4  editor_ready=true
license_spdx=CC-BY  license_display="CC-BY (version unspecified)"
license_scope=platform-metadata  license_confidence=medium  license_source=yt-dlp
license="Creative Commons Attribution license (reuse allowed) → CC-BY (version unspecified) (yt-dlp metadata; verify on source page)"
```

**Open-source search after hardening.**

```bash
python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" \
  --sources wikimedia,openverse,archive,nasa --kind all --open-limit 3 --no-install --json
```

Returned the exact Archive highlight (`Cricket World Cup 2023 Final Australia V India Match Highlights (720p)`) and surfaced the Openverse limit as a top-level error:

```text
errors: [('open:openverse/image', 'HTTP 429 from api.openverse.org: Request was throttled…')]
archive | video | Cricket World Cup 2023 Final Australia V India Match Highlights ( 720p) | unknown — check the item page
```

**Optional render without a backend.** `sa.py inspect "https://example.com/page" --render --json` exits 1 with a clear message naming the Playwright install command and the non-stealth Obscura download; nothing is auto-installed. See [optional-browser.md](../skills/source-anything/references/optional-browser.md).

The three sections below are the earlier v0.2.1 transcripts (deep dives, including failures and cap/403 behavior).

## 1. "Lewis Hamilton's best shots" — motorsport pack

### 1.1 Candidate pass (no downloads)

```bash
export YT_DLP=/tmp/yt-dlp   # this machine keeps yt-dlp in /tmp; otherwise sa.py finds or installs it
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" \
  --pack motorsport --per-angle 2 --open-limit 3 --out /tmp/sa-showcase/hamilton
```

The subject "Lewis Hamilton's best shots" is auto-trimmed to "Lewis Hamilton" and searched once per angle in the `motorsport` pack (onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win). Output trimmed to the first and last angles:

```text
## Source Anything — Lewis Hamilton · pack: motorsport

Found **16** YouTube candidates and **5** open-source candidates.

### Shot type: onboard (2)

1. 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap — FORMULA 1 · 2:01 · 700.7K views
   https://www.youtube.com/watch?v=PK1_Y9JU1Ow
2. The Fastest Lap In F1 History - Lewis Hamilton's Pole Lap | 2020 Italian Grand Prix | Pirelli — FORMULA 1 · 1:44 · 8.9M views
   https://www.youtube.com/watch?v=2f1PtJV0vIs

...

### Shot type: title win (2)

1. Lewis Hamilton Wins First World Title | 2008 Brazilian Grand Prix | Race Highlights — FORMULA 1 · 8:50 · 3.9M views
   https://www.youtube.com/watch?v=3pKsxtzfVbQ
2. Lewis Hamilton Celebrates Winning His SEVENTH World Title | 2020 Turkish Grand Prix — FORMULA 1 · 2:05 · 1.7M views
   https://www.youtube.com/watch?v=tKb5-5yWeCA

### Open sources

**Wikimedia Commons** (2)
1. Wikipedia speedrunning from Lewis Hamilton to Kamala Harris.webm — video · CC BY 3.0 · Asylumer!
   https://commons.wikimedia.org/wiki/File:Wikipedia_speedrunning_from_Lewis_Hamilton_to_Kamala_Harris.webm
2. Lewis Hamilton Mercedes W08(Ank Kumar, Infosys Limited) 03.jpg — image · CC BY-SA 4.0 · Ank kumar
   https://commons.wikimedia.org/wiki/File:Lewis_Hamilton_Mercedes_W08(Ank_Kumar,_Infosys_Limited)_03.jpg

**Internet Archive** (3)
1. Lewis Hamilton Mercedes W 11 ( 5) — image · unknown — check the item page · Nascar 1995
   https://archive.org/details/lewis-hamilton-mercedes-w-11-5_202504
2. Lewis Hamilton GOES WOKE... — video · unknown — check the item page · Clown World YT
   https://archive.org/details/youtube-FNrOkWm-sHk
3. Ist Pedda schneller als Lewis Hamilton? | !events — video · unknown — check the item page · PietSmiet
   https://archive.org/details/twitch-vod-v1940879103

### Notes and errors
- open:openverse/image: HTTP 429 from api.openverse.org

Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.
```

What to notice in the candidate list:

- **YouTube ranking is lexical, with popularity and channel bonuses.** Official Formula 1 and Mercedes-AMG channels rank well, but so do a Sky Sports F1 clip, a small channel ("Matti kake · 6:44 · 149.0K views" under overtakes) and "that one lewis hamilton interview everyone thirsts over" under interview. Rank is not an editorial judgement; check the frames.
- **Open-source hits are noisy.** The top Wikimedia result is a Wikipedia-speedrunning video that merely mentions Hamilton (CC BY 3.0). Internet Archive returned reuploads with `unknown — check the item page`, and Openverse failed with HTTP 429 inside the same run. The error is shown rather than swallowed. An earlier run the same evening got `URLError: <urlopen error [Errno 32] Broken pipe>` from Openverse, and the download run below got eight open-source candidates because Openverse answered.
- **Two candidates per angle are shown here**; the full run prints every angle in the pack.

### 1.2 Download subset (bounded to keep the demo small)

```bash
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" \
  --pack motorsport --per-angle 2 --open-limit 3 --download 1 \
  --max-height 360 --max-mb 8 --out /tmp/sa-showcase/hamilton
```

`--download 1` asks for the top YouTube candidate per angle, falling through to the next candidate on failure; `--max-height 360 --max-mb 8` keep the files small. The run took about 75 seconds and exited 0. Candidate listing omitted; download section and errors verbatim:

```text
### Downloaded (5) → /tmp/sa-showcase/hamilton

- `/tmp/sa-showcase/hamilton/2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4` — [onboard] 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap
- `/tmp/sa-showcase/hamilton/Lewis Hamilton's Stunning Pole Lap ｜ 2018 Singapore Grand Prix [AI3JzYCL3K0].mp4` — [pole lap] Lewis Hamilton's Stunning Pole Lap | 2018 Singapore Grand Prix
- `/tmp/sa-showcase/hamilton/Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg].mp4` — [podium celebration] Lewis Hamilton Best F1 Celebrations
- `/tmp/sa-showcase/hamilton/Unboxing F1： Lewis Hamilton's new 2016 helmet [9odyY29IkKU].mp4` — [helmet] Unboxing F1: Lewis Hamilton's new 2016 helmet
- `/tmp/sa-showcase/hamilton/F1 2007 rewatch #1 - Lewis Hamilton first race start [Ej9SZYDqDhk].mp4` — [race start] F1 2007 rewatch #1 - Lewis Hamilton first race start

Provenance: `/tmp/sa-showcase/hamilton/sources.json` · Credits: `/tmp/sa-showcase/hamilton/CREDITS.md`

### Notes and errors
- youtube/overtakes: download did not complete within --max-mb 8; removed partial files
- youtube/overtakes: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden
- youtube/interview: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden
- youtube/interview: download did not complete within --max-mb 8; removed partial files
- youtube/title win: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden
- youtube/title win: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden

Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.
```

What landed in `/tmp/sa-showcase/hamilton/` (5 of 8 angles):

| Angle | File | Publisher | Bytes | Duration | Licence signal |
|---|---|---|---|---|---|
| onboard | `2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4` | FORMULA 1 | 8,159,006 | 120.163 s | Not detected — verify on source page; user responsible for clearance |
| pole lap | `Lewis Hamilton's Stunning Pole Lap ｜ 2018 Singapore Grand Prix [AI3JzYCL3K0].mp4` | FORMULA 1 | 6,199,595 | 119.049 s | Not detected — verify on source page; user responsible for clearance |
| podium celebration | `Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg].mp4` | Mercedes-AMG PETRONAS F1 Team | 3,351,615 | 52.059 s | Not detected — verify on source page; user responsible for clearance |
| helmet | `Unboxing F1： Lewis Hamilton's new 2016 helmet [9odyY29IkKU].mp4` | Mercedes-AMG PETRONAS F1 Team | 4,595,167 | 110.248 s | Not detected — verify on source page; user responsible for clearance |
| race start | `F1 2007 rewatch #1 - Lewis Hamilton first race start [Ej9SZYDqDhk].mp4` | MotorShort | 3,658,239 | 57.887 s | Not detected — verify on source page; user responsible for clearance |

Honest notes on the failures and limits of this run:

- **overtakes, interview and title win produced nothing.** Both candidates for each of those angles failed — with `HTTP Error 403: Forbidden` from YouTube or by exceeding the 8 MB cap; `sa.py` removed partial files, recorded each error and moved on. The onboard file is 8,159,006 bytes, just under the 8,388,608-byte cap.
- **A second run is not identical.** An earlier run the same evening (same flags, different output path) landed **7 of 8** angles: the winning candidates for onboard, pole lap and interview differed, and title win landed from the same candidate that failed here; only overtakes failed in both runs. YouTube search ordering and per-video 403s are not stable; the 403s are not a bug in the receipt logic.
- **The filenames are yt-dlp's.** Fullwidth `｜` and `：` appear because yt-dlp sanitises `|` and `:` in output filenames; the manifest's `title` field has the original punctuation.
- **All five signals are "Not detected".** These are official team/F1 uploads and a fan reupload; the tool records that no licence was found and leaves the decision to you. It does not claim they are free to reuse.

`ls /tmp/sa-showcase/hamilton`:

```text
2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4
CREDITS.md
F1 2007 rewatch #1 - Lewis Hamilton first race start [Ej9SZYDqDhk].mp4
Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg].mp4
Lewis Hamilton's Stunning Pole Lap ｜ 2018 Singapore Grand Prix [AI3JzYCL3K0].mp4
Unboxing F1： Lewis Hamilton's new 2016 helmet [9odyY29IkKU].mp4
sources.json
```

`sources.json` (top-level fields and the first asset, value-for-value):

```json
{
  "project": "hamilton",
  "updated": "2026-12-21T18:28:48Z",
  "disclaimer": "Licence fields record signals found by Source Anything at download time; they are not legal clearance. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
  "assets": [
    {
      "file": "2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4",
      "source_url": "https://www.youtube.com/watch?v=PK1_Y9JU1Ow",
      "direct_url": null,
      "title": "2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap",
      "publisher": "FORMULA 1",
      "creator": "FORMULA 1",
      "license": "Not detected — verify on source page; user responsible for clearance",
      "license_url": null,
      "rights_note": "Licence signal recorded only; Source Anything grants no licence. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
      "section": null,
      "method": "yt-dlp",
      "downloaded_at": "2026-12-21T18:27:45Z",
      "bytes": 8159006,
      "duration": 120.163,
      "source_duration": 120,
      "id": "PK1_Y9JU1Ow",
      "extractor": "Youtube",
      "webpage_url": "https://www.youtube.com/watch?v=PK1_Y9JU1Ow",
      "angle": "onboard"
    }
  ]
}
```

(Trimmed after the first of five assets; the other four have the same shape with their own `angle`, `publisher`, `bytes` and `duration`.)

`CREDITS.md` opens with the generated header and repeats the warning; first entry:

```markdown
# Credits and rights

_Generated by Source Anything from `sources.json`. Licence fields record signals found at download time, not legal clearance. Verify each asset and obtain any needed permissions before publishing; the user is responsible for how the footage is used._

## 1. `2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4`

- **Title:** 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap
- **Publisher / creator:** FORMULA 1
- **Licence signal:** Not detected — verify on source page; user responsible for clearance
- **Source:** https://www.youtube.com/watch?v=PK1_Y9JU1Ow
- **Shot type:** onboard
- **Downloaded:** 2026-12-21T18:27:45Z via yt-dlp (8159006 bytes)
```

## 2. Open archives: "Apollo 11" on NASA and Internet Archive

### 2.1 Raw source search with `scout.py`

```bash
python3 skills/source-anything/scripts/scout.py "Apollo 11" --kind video --source nasa,archive --limit 4
```

Trimmed to two results per source (the full output has four each):

```text
## Source Anything scout — "Apollo 11" (video)

### Internet Archive (4)
1. **Nixon White House Apollo 11 Eyewitnesses : CSPAN3 : August 23, 2019 3:07am-4:40am EDT** — video · unknown — check the item page
   - Page: https://archive.org/details/CSPAN3_20190823_070700_Nixon_White_House_Apollo_11_Eyewitnesses
2. **Finding And Digitizing The Apollo 11 Moon Landing On NBC ( July 20, 1969 Partial Broadcast, B W)** — video · unknown — check the item page
   - Page: https://archive.org/details/finding-and-digitizing-the-apollo-11-moon-landing-on-nbc-july-20-1969-partial-broadcast-b-w
...
### NASA Image and Video Library (4)
1. **Apollo 11 Productions** — video · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · NASA
   - Page: https://images.nasa.gov/details/KSC-19850101-MH-NAS01-0001-Apollo_11_Buzz_Aldrin_Experts-B_2141
   - Asset manifest: https://images-api.nasa.gov/asset/KSC-19850101-MH-NAS01-0001-Apollo_11_Buzz_Aldrin_Experts-B_2141
   - License: https://www.nasa.gov/nasa-brand-center/images-and-media/
2. **Apollo 11 Activities** — video · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · NASA
   - Page: https://images.nasa.gov/details/KSC-19690716-MH-NAS01-0001-Apollo_11_Breakfast_C7Exit_Convoy_WhiteRmHatchClosing_Launch-HM_0083
   - Asset manifest: https://images-api.nasa.gov/asset/KSC-19690716-MH-NAS01-0001-Apollo_11_Breakfast_C7Exit_Convoy_WhiteRmHatchClosing_Launch-HM_0083
   - License: https://www.nasa.gov/nasa-brand-center/images-and-media/

Open each candidate page and confirm the licence before use. Results are candidates, not clearances.
```

Reading the licence signals:

- **Internet Archive** returned `unknown — check the item page` for every hit: no `rights` or `licenseurl` in the search response. "Nixon White House Apollo 11 Eyewitnesses" is C-SPAN3 footage and the NBC item is a 1969 network broadcast; neither is NASA public-domain material just because it is on archive.org. Open the item and check its collection and rights notes.
- **NASA** returns the same usage-guidelines signal and URL for every result: usually not copyrighted, but check the item for third-party material, logos and people. Each NASA hit also carries an `assets_url`; `sa.py find --download-open` uses it to pick a rendition.
- `scout.py` returns raw per-source results; it does no subject filtering beyond the query itself.

### 2.2 Filtered and ranked open-only `find`

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --sources nasa,archive --kind video --open-limit 4
```

Output (NASA list trimmed after the first result; took about 2 seconds):

```text
## Source Anything — Apollo 11

Found **8** open-source candidates.

### Open sources

**Internet Archive** (4)
1. Artemis 1 Apollo 11 Donald Trump Jfk Lincoln Julius Caesar assassination parallels — video · unknown — check the item page
   https://archive.org/details/end2_20221213
2. Finding And Digitizing The Apollo 11 Moon Landing On NBC ( July 20, 1969 Partial Broadcast, B W) — video · unknown — check the item page
   https://archive.org/details/finding-and-digitizing-the-apollo-11-moon-landing-on-nbc-july-20-1969-partial-broadcast-b-w
3. Nixon White House Apollo 11 Eyewitnesses : CSPAN3 : August 23, 2019 3:07am-4:40am EDT — video · unknown — check the item page
   https://archive.org/details/CSPAN3_20190823_070700_Nixon_White_House_Apollo_11_Eyewitnesses
4. VF_NASA_JSC_Employees_Apollo_Veterans_Celebrate_50th_Anniversary_Of_Apollo_11_ — video · unknown — check the item page
   https://archive.org/details/VF_NASA_JSC_Employees_Apollo_Veterans_Celebrate_50th_Anniversary_Of_Apollo_11_

**NASA Image and Video Library** (4)
1. Apollo 11 Productions — video · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · NASA
   https://images.nasa.gov/details/KSC-19850101-MH-NAS01-0001-Apollo_11_Buzz_Aldrin_Experts-B_2141
...

Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.
```

`find` re-ranks the open hits by title relevance, which lifts the noisy "Artemis 1 Apollo 11 …" item to the top of the Archive group (title precision favours short titles). Read titles before downloading; do not trust rank alone.

### 2.3 Downloading open results: image succeeds, video hits the size cap

**Image (works).**

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --sources nasa --kind image \
  --open-limit 3 --download-open 1 --max-mb 10 --out /tmp/sa-showcase/apollo
```

```text
## Source Anything — Apollo 11

Found **3** open-source candidates.

### Open sources

**NASA Image and Video Library** (3)
1. Apollo 11 spacecraft pre-launch — image · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · JSC
   https://images.nasa.gov/details/jsc2007e034221
2. Apollo 11 50th Anniversary Celebration — image · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · NASA/Aubrey Gemignani
   https://images.nasa.gov/details/NHQ201907190152
3. Apollo 11 50th Anniversary Celebration — image · NASA media usage guidelines (usually not copyrighted; check item for third-party material) · NASA/Connie Moore
   https://images.nasa.gov/details/NHQ201907180127

### Downloaded (1) → /tmp/sa-showcase/apollo

- `/tmp/sa-showcase/apollo/apollo-11-spacecraft-pre-launch-74f1cae02d.jpg` — [open:nasa] Apollo 11 spacecraft pre-launch

Provenance: `/tmp/sa-showcase/apollo/sources.json` · Credits: `/tmp/sa-showcase/apollo/CREDITS.md`

Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.
```

The asset entry from that `sources.json` (unedited; top-level `project`, `updated`, `disclaimer` and `assets` wrapper omitted here and shown in section 1):

```json
{
  "file": "apollo-11-spacecraft-pre-launch-74f1cae02d.jpg",
  "source_url": "https://images.nasa.gov/details/jsc2007e034221",
  "direct_url": "https://images-assets.nasa.gov/image/jsc2007e034221/jsc2007e034221~large.jpg",
  "title": "Apollo 11 spacecraft pre-launch",
  "publisher": "NASA",
  "creator": "JSC",
  "license": "NASA media usage guidelines (usually not copyrighted; check item for third-party material)",
  "license_url": "https://www.nasa.gov/nasa-brand-center/images-and-media/",
  "rights_note": "Licence signal recorded only; Source Anything grants no licence. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
  "section": null,
  "method": "open-direct",
  "downloaded_at": "2026-12-21T18:29:00Z",
  "bytes": 331554,
  "duration": 0.04,
  "open_source": "nasa",
  "open_kind": "image",
  "angle": "open:nasa"
}
```

`CREDITS.md` entry:

```markdown
## 1. `apollo-11-spacecraft-pre-launch-74f1cae02d.jpg`

- **Title:** Apollo 11 spacecraft pre-launch
- **Publisher / creator:** NASA / JSC
- **Licence signal:** NASA media usage guidelines (usually not copyrighted; check item for third-party material) — https://www.nasa.gov/nasa-brand-center/images-and-media/
- **Source:** https://images.nasa.gov/details/jsc2007e034221
- **File URL:** https://images-assets.nasa.gov/image/jsc2007e034221/jsc2007e034221~large.jpg
- **Shot type:** open:nasa
- **Downloaded:** 2026-12-21T18:29:00Z via open-direct (331554 bytes)
```

Two minor artefacts worth knowing: `duration: 0.04` is `ffprobe` reading a still image as a 0.04-second stream (harmless for an image), and the licence is the NASA usage-guidelines URL, not a verified clearance — NASA's rules still exclude logos, third-party material and implied endorsement.

**Video (fails honestly at the cap).**

```bash
python3 skills/source-anything/scripts/sa.py find "Apollo 11" --sources nasa --kind video \
  --open-limit 4 --download-open 1 --max-mb 10 --out /tmp/sa-showcase/apollo-video
```

Candidate list omitted; the closing section verbatim:

```text
### Notes and errors
- nasa: file is larger than --max-mb 10
- nasa: file is larger than --max-mb 10
- nasa: file is larger than --max-mb 10
- nasa: file is larger than --max-mb 10

Source Anything records licence signals only; it grants no licence. Verify rights and terms before publishing — you are responsible for how the footage is used.
```

All four NASA video renditions were larger than 10 MB, so `--download-open 1` rejected them by `Content-Length` before writing anything (`/tmp/sa-showcase/apollo-video/` stayed empty) and still exited 0 with the candidate list. For real use, raise `--max-mb`, drop it, or open the item page and choose a smaller rendition by hand. We did not pull multi-hundred-megabyte archive films for this demo.

## 3. Pages and clips: an embedded press page and a YouTube `--section`

### 3.1 Embedded page (local and fully reproducible)

First build a tiny synthetic clip and a press-style page. Nothing here is third-party footage: the clip is an ffmpeg test pattern and tone.

```bash
mkdir -p /tmp/sa-showcase/press-site
ffmpeg -v error -y -f lavfi -i "testsrc=size=640x360:rate=25:duration=3" \
  -f lavfi -i "sine=frequency=440:duration=3" -c:v libx264 -pix_fmt yuv420p \
  -preset veryfast -crf 28 -c:a aac -b:a 64k -movflags +faststart \
  /tmp/sa-showcase/press-site/press-broll.mp4
```

`/tmp/sa-showcase/press-site/index.html`:

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Example Press Page — Launch B-roll</title>
  <meta property="og:title" content="Example Press Page — Launch B-roll">
  <link rel="license" href="https://creativecommons.org/licenses/by/4.0/">
</head>
<body>
  <h1>Example Press Page — Launch B-roll</h1>
  <p>Sample page for the embedded extractor demo. The clip is synthetic (ffmpeg test pattern).</p>
  <video controls width="640">
    <source src="press-broll.mp4" type="video/mp4">
  </video>
  <p><a href="https://creativecommons.org/licenses/by/4.0/">Licence: CC BY 4.0</a></p>
</body>
</html>
```

Serve it on any free local port (8899 was free at capture time) and inspect before downloading:

```bash
python3 -m http.server 8899 --bind 127.0.0.1 --directory /tmp/sa-showcase/press-site &
python3 skills/source-anything/scripts/sa.py inspect "http://127.0.0.1:8899/index.html"
```

```text
## Example Press Page — Launch B-roll

- URL: http://127.0.0.1:8899/index.html
- Licence link detected: https://creativecommons.org/licenses/by/4.0/
- Media candidates (1):
  1. [direct] http://127.0.0.1:8899/press-broll.mp4 (source: <source>, priority: 31)

Source Anything records licence signals only; the user is responsible for verifying rights and complying with applicable terms and law.
```

`<source>` is the extractor's label for the HTML tag it came from. `inspect --json` gives the same data as `{"pages": [...]}` with `kind`, `source`, `priority` and `extension` per candidate. Now download it:

```bash
python3 skills/source-anything/scripts/sa.py download "http://127.0.0.1:8899/index.html" \
  --embedded --out /tmp/sa-showcase/embed
```

stdout:

```text
Downloaded **1** file(s) to `/tmp/sa-showcase/embed`.

- `/tmp/sa-showcase/embed/example-press-page-launch-b-roll-48ba5232cf.mp4` — Example Press Page — Launch B-roll — licence signal: Licence link detected on page — verify and follow its terms

Provenance: `/tmp/sa-showcase/embed/sources.json` · Credits: `/tmp/sa-showcase/embed/CREDITS.md`

Source Anything records licence signals only; it grants no licence and is not legal advice. The user is responsible for how downloaded media is used.
```

stderr:

```text
[sa] downloading http://127.0.0.1:8899/index.html ...
[sa] saved /tmp/sa-showcase/embed/example-press-page-launch-b-roll-48ba5232cf.mp4
```

`sources.json` (unedited):

```json
{
  "project": "embed",
  "updated": "2026-12-21T18:29:14Z",
  "disclaimer": "Licence fields record signals found by Source Anything at download time; they are not legal clearance. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
  "assets": [
    {
      "file": "example-press-page-launch-b-roll-48ba5232cf.mp4",
      "source_url": "http://127.0.0.1:8899/index.html",
      "direct_url": "http://127.0.0.1:8899/press-broll.mp4",
      "title": "Example Press Page — Launch B-roll",
      "publisher": "127.0.0.1",
      "creator": "127.0.0.1",
      "license": "Licence link detected on page — verify and follow its terms",
      "license_url": "https://creativecommons.org/licenses/by/4.0/",
      "rights_note": "Licence signal recorded only; Source Anything grants no licence. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
      "section": null,
      "method": "embedded-direct",
      "downloaded_at": "2026-12-21T18:29:14Z",
      "bytes": 44523,
      "duration": 3.0,
      "embedded_source": "<source>",
      "embedded_on": "http://127.0.0.1:8899/index.html",
      "page_title": "Example Press Page — Launch B-roll"
    }
  ]
}
```

How to read the fields:

- `method: "embedded-direct"` — the direct `<source>` file was fetched with Python `urllib`, sending the page as `Referer`; `yt-dlp` was not needed even though `YT_DLP` was set.
- `license` is `"Licence link detected on page — verify and follow its terms"` and `license_url` is the page's CC BY 4.0 link, found via `<link rel="license">` (or an `<a rel="license">` or a CC URL in page text). It is a **page-level** signal: the tool did not verify that the clip is covered or that the page owner had the right to license it.
- `publisher` and `creator` fall back to the page's hostname because the page declared no author metadata.
- The filename is `<title-slug>-<first 10 hex of sha1(direct_url)>.mp4`, so re-downloading the same direct URL lands on the same name instead of creating duplicates.
- The generated `CREDITS.md` lists Title, Publisher/creator, Licence signal with `license_url`, Source, File URL and the download line, under the same "signals, not clearance" header.

### 3.2 A JavaScript-only page fails cleanly

A second page, `/tmp/sa-showcase/press-site/js-only.html`, builds its URL at runtime, so nothing usable is in the static HTML:

```html
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>JS-only player</title></head>
<body>
  <div id="player"></div>
  <script>
    // The player only builds its source at runtime; nothing is in the static HTML.
    var cfg = { stream: "https://cdn.example.invalid/" + "clip" + ".mp4" };
    document.getElementById("player").textContent = cfg.stream;
  </script>
</body>
</html>
```

`python3 skills/source-anything/scripts/sa.py inspect "http://127.0.0.1:8899/js-only.html"`:

```text
## JS-only player

- URL: http://127.0.0.1:8899/js-only.html
- Note: No media found in the page HTML (the player may be JavaScript-only); yt-dlp may still support this URL.

Source Anything records licence signals only; the user is responsible for verifying rights and complying with applicable terms and law.
```

`python3 skills/source-anything/scripts/sa.py download "http://127.0.0.1:8899/js-only.html" --embedded --out /tmp/sa-showcase/embed-js` exits **1**:

```text
### Errors
- http://127.0.0.1:8899/js-only.html — no direct media, stream or player iframe found in the page HTML (the player may need JavaScript; try a direct URL or another source)

Source Anything records licence signals only; it grants no licence and is not legal advice. The user is responsible for how downloaded media is used.
```

No browser is launched and no JavaScript is executed: `embed.py` parses HTML text only. In auto mode `sa.py` would try `yt-dlp` first, which may or may not support the host; for an unknown JS-only player the next step is a direct URL or another source, not a bypass.

### 3.3 YouTube section clip with `--section`

```bash
python3 skills/source-anything/scripts/sa.py download "https://www.youtube.com/watch?v=_1JcfJ21ebg" \
  --section 00:00:10-00:00:18 --max-height 360 --max-mb 6 --out /tmp/sa-showcase/section
```

The video ID came from the Hamilton candidate run above ("Lewis Hamilton Best F1 Celebrations", Mercedes-AMG PETRONAS F1 Team, 0:52). stdout:

```text
Downloaded **1** file(s) to `/tmp/sa-showcase/section`.

- `/tmp/sa-showcase/section/Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4` — Lewis Hamilton Best F1 Celebrations — licence signal: Not detected — verify on source page; user responsible for clearance

Provenance: `/tmp/sa-showcase/section/sources.json` · Credits: `/tmp/sa-showcase/section/CREDITS.md`

Source Anything records licence signals only; it grants no licence and is not legal advice. The user is responsible for how downloaded media is used.
```

stderr:

```text
[sa] downloading https://www.youtube.com/watch?v=_1JcfJ21ebg ...
[sa] saved /tmp/sa-showcase/section/Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4
```

`ffprobe` on the result:

```text
codec_name=h264
width=640
height=360
r_frame_rate=25/1
duration=8.000000
```

`sources.json` (unedited):

```json
{
  "project": "section",
  "updated": "2026-12-21T18:29:21Z",
  "disclaimer": "Licence fields record signals found by Source Anything at download time; they are not legal clearance. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
  "assets": [
    {
      "file": "Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4",
      "source_url": "https://www.youtube.com/watch?v=_1JcfJ21ebg",
      "direct_url": null,
      "title": "Lewis Hamilton Best F1 Celebrations",
      "publisher": "Mercedes-AMG PETRONAS F1 Team",
      "creator": "Mercedes-AMG PETRONAS F1 Team",
      "license": "Not detected — verify on source page; user responsible for clearance",
      "license_url": null,
      "rights_note": "Licence signal recorded only; Source Anything grants no licence. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
      "section": "00:00:10-00:00:18",
      "method": "yt-dlp",
      "downloaded_at": "2026-12-21T18:29:21Z",
      "bytes": 1550564,
      "duration": 8.0,
      "source_duration": 52,
      "id": "_1JcfJ21ebg",
      "extractor": "Youtube",
      "webpage_url": "https://www.youtube.com/watch?v=_1JcfJ21ebg"
    }
  ]
}
```

`CREDITS.md` entry:

```markdown
## 1. `Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4`

- **Title:** Lewis Hamilton Best F1 Celebrations
- **Publisher / creator:** Mercedes-AMG PETRONAS F1 Team
- **Licence signal:** Not detected — verify on source page; user responsible for clearance
- **Source:** https://www.youtube.com/watch?v=_1JcfJ21ebg
- **Section:** 00:00:10-00:00:18
- **Downloaded:** 2026-12-21T18:29:21Z via yt-dlp (1550564 bytes)
```

How to read the section fields:

- `section` is normalised to `00:00:10-00:00:18`; the filename carries `[00.00.10-00.00.18]` because dots survive on all platforms.
- `duration` is the real 8.0 s length probed from the file; `source_duration` preserves the 52 s length of the original upload.
- `--section` needs `ffmpeg` on `PATH` (yt-dlp's `--download-sections` and `--force-keyframes-at-cuts`). Without `ffmpeg`, `sa.py` stops with an error rather than silently fetching the full video. yt-dlp is asked to force keyframes at the cut points, so this re-encodes; exact frame boundaries can still vary slightly by source.
- The upload is from Mercedes-AMG PETRONAS F1 Team, yet the recorded signal is still "Not detected — verify on source page; user responsible for clearance". That is deliberate: the tool does not assume a licence, and it does not refuse the download. Clearance is your call.
- Section downloads can hit the same YouTube 403s as example 1. If one fails repeatedly, download the full file when it works and trim locally with `ffmpeg` (recipes in [search-playbooks.md](../skills/source-anything/references/search-playbooks.md)).

## Reproducing these captures

- Run everything from the repo root (`python3 skills/source-anything/scripts/sa.py ...`). Export `YT_DLP=/tmp/yt-dlp` if your yt-dlp is a standalone binary outside `PATH`; without it, `sa.py` uses `yt-dlp` on `PATH`, the cached binary under `~/.cache/source-anything/bin/`, or auto-installs the official release (SHA-256 verified) unless `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1` is set.
- Total downloaded across all three examples: five Hamilton clips (~26 MB), one NASA JPEG (331 KB), one 44.5 KB synthetic demo clip and one 8-second section clip (1.55 MB). The NASA video attempt wrote nothing. Keep caps like `--max-mb` on while experimenting.
- Everything here depends on live third-party services. On another day YouTube returns different candidates and different 403s, Openverse may return 429 or time out, Internet Archive licence fields may be missing, and NASA result order changes. The format of the outputs, the manifest fields and the "report, don't hide" error handling are what stay stable.
- Next reads: [README](../README.md) · [Limitations and workarounds](limitations.md) · [Rights and provenance schema](../skills/source-anything/references/rights.md) · [Search playbooks](../skills/source-anything/references/search-playbooks.md) · [DISCLAIMER.md](../DISCLAIMER.md).

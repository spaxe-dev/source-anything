---
name: source-anything
description: >-
  Proactively find and download real footage, images, clips, highlights, b-roll, scene packs and reference visuals from the internet for any video or media task. Use when an edit needs a real subject, person, place, product, launch, event, team or sport (F1, cricket, football/soccer or American football, rugby, basketball, and more), or when the user asks where to find or fetch footage, stock, archive material, press-kit assets, official highlights or YouTube clips. Routes through official, open, stock, platform and licensed sources, downloads selected moments, records licence signals and provenance. The user decides licensing.
license: Apache-2.0
compatibility: >-
  Works with any agent that reads SKILL.md. Bundled scripts need Python 3.9+, the standard library and network access. sa.py can auto-provision the official yt-dlp binary into a user cache; optional ffmpeg/ffprobe enable merged 1080p downloads and section clipping. No API keys, MCP or browser automation required.
metadata:
  version: "0.2.1"
  sources_checked: "2026-12-21"
---

# Source Anything

Find and fetch the right real footage for any beat, from any corner of the internet, and keep a receipt of what it is and where it came from. This is a proactive sourcing workflow: search, evaluate, download, record. No API keys, no hosted service, no browser automation.

**Source Anything is only a sourcing tool.** It grants no licence to any footage, image, audio, logo or trademark. The user is solely responsible for determining whether a licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity/privacy rules, platform terms of service and all applicable laws when using anything it finds. Not legal advice. It does not bypass DRM, paywalls or logins. Full statement: [DISCLAIMER.md](DISCLAIMER.md) (also at the repo root).

Resolve paths below relative to the folder containing this `SKILL.md`, so `scripts/sa.py` means `<skill folder>/scripts/sa.py`. From a repo root checkout, prefix it as `skills/source-anything/scripts/sa.py`.

## Rules that never bend

1. **Real first, specific first.** Prefer the actual subject — the real team, race, product, person, place or event — over generic stock. A clip that only "sort of" fits is a failed shot.
2. **Route before you search.** Use the source ladder below. Do not start on YouTube for something the subject's own press room already publishes.
3. **Licensing is the user's call.** Record licence signals and ownership facts; never present an asset as cleared, and never refuse or block a search or download because a licence signal is unclear. Tier C means flagged, not forbidden.
4. **Be proactive.** When the user asks for footage, fetch it: use `sa.py find ... --download N` or `sa.py download`. Do not stop at "here is a link, licensing is unclear" — get the candidates, record the signals and tell the user what they are.
5. **No bypassing access controls.** Stop at DRM, paywalls, logins, Cloudflare challenges and rate limits. Do not use cookie extraction, modified clients or bot-challenge workarounds. Use the next source.
6. **Two strikes per source, then move.** Two queries or two failed attempts with no fit means switch lane or source.
7. **Receipts or it didn't happen.** `sa.py` writes `sources.json` and regenerates `CREDITS.md` on every download. Keep them with the footage and fill in shot, beat and timecode details before hand-off.
8. **Fetch what the edit uses, preview freely.** Use `sa.py inspect`, metadata and thumbnails to choose; download selected moments, sections or top candidates.
9. **Never fake a fact shot.** Do not pass off lookalikes, re-enactments, AI-generated shots or unrelated footage as the real event. Label reconstructions and generated fill.
10. **Load only the reference you need.** Keep this workflow in mind; open the specific reference the task calls for.

## 1. Turn the brief into a shot sheet

From a script, brief or one-line idea, capture for each beat: subject/entity, what must be visible, era/date/venue, format (aspect ratio, duration, quality), intended use if the user stated one, and a fallback.

Resolve names to exact entities: league + season + round + venue; product + model + launch year; person + role + organisation.

Disambiguate sport codes before searching:

- **Football** can mean association football ("soccer") or gridiron/American football. Australian rules and Gaelic football are separate codes. Use context, or state which code you treat as primary and cover the other briefly. "Football, not soccer" means association football.
- **Rugby** means rugby union or rugby league. **Hockey** means ice or field hockey. **F1** means Formula 1.
- If the code changes the answer and the brief is genuinely ambiguous, ask one short question. Otherwise proceed with the dominant reading and label it.

If the intended use is unstated, do not interrogate the user: surface the strongest real footage, record licence signals, and note that clearance for commercial or broadcast use is their call. If the user names an intended use (editorial, commercial, personal), use it to order candidates and sharpen the signals you record.

## 2. Route each shot: the source ladder

| Lane | Use it for | Go here first | Load |
|---|---|---|---|
| **1. First-party** | Real people, teams, brands, launches, events, venues | Official site, newsroom, press/media kit, investor relations, official YouTube and social channels | `references/sources.md`, `references/sports.md` |
| **2. Open & archive** | History, places, science, government, openly licensed real footage | `sa.py find` and `scripts/scout.py` → Wikimedia Commons, Internet Archive, Openverse, NASA; national and museum archives | `references/sources.md`, `references/search-playbooks.md` |
| **3. Stock or recreate** | Generic B-roll, textures, lifestyle, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; if no honest clip exists, design a graphic/map/chart or generate and label it | `references/sources.md` |
| **4. Platforms & community** | Highlights, fan clips, scene packs, interviews, embedded players | YouTube, Vimeo, Dailymotion, Reddit, news channels, fan wikis | `references/search-playbooks.md` |
| **5. Licensed** | When the user needs a cleared copy for commercial or broadcast use | League, broadcaster or team press office; SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform | `references/sports.md`, `references/rights.md` |

Start at lane 1 for anything with an owner, and run lane 2 and lane 4 discovery in parallel for the same entity. Fall to lane 3 only for genuinely generic beats. Lane 5 is what to offer when the user wants certainty or a licence, not a reason to withhold lane 4 candidates.

For launches, lane 1 almost always wins: official keynotes and press assets exist for nearly every major product. For recent top-flight sport, official and open sources rarely carry reusable licences, but they still hold the clips: fetch candidates, record the signals, and name the licensed route if the user needs a cleared copy.

## 3. Search and fetch by lane

**One-pass finder (`sa.py find`).** Searches YouTube (yt-dlp flat search, no API key) and the keyless open sources in parallel, groups results by shot angle, and can download immediately:

```bash
python3 scripts/sa.py find "Lewis Hamilton" --pack motorsport --download 2
python3 scripts/sa.py find "India vs Australia 2023 World Cup final" --angles "wicket,celebration,crowd" --download 2
python3 scripts/sa.py find "Apollo 11" --sources nasa,archive --kind video --download-open 2
python3 scripts/sa.py doctor            # Python, yt-dlp, ffmpeg/ffprobe, cache dir
```

- `--pack NAME`: `generic`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`.
- `--angles "a,b,c"` overrides the pack. `--shots` uses `generic`. With none of the three, `find` runs a plain subject search.
- `--download N` pulls up to the top N YouTube candidates per angle, falling through on failure. `--download-open N` pulls the top N open-source results. `--out DIR` defaults to `footage/<subject-slug>` when downloading.
- Other flags: `--kind video|image|all` (default `all`), `--sources youtube,wikimedia,openverse,archive,nasa` or `all` (default `all`), `--per-angle N` (3), `--open-limit N` (5), `--max-duration SECONDS` (1800; skip longer YouTube candidates when downloading, 0 = no limit), `--max-height N` (1080), `--max-mb N` (0 = unlimited, enforced for direct and yt-dlp downloads), `--no-install`, `--json` (logs go to stderr). A subject ending in `best`/`top` + `shots`/`moments`/`clips`/`highlights` is trimmed and treated as a shot search automatically. Full tables: `references/search-playbooks.md`.

| Pack | Shot angles |
|---|---|
| `generic` | highlights, best moments, skills, celebration, interview, behind the scenes, slow motion, iconic moments |
| `motorsport` | onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win |
| `cricket` | batting, bowling, wicket, six, century celebration, crowd, interview, training |
| `football` | goals, skills, celebration, crowd, interview, training, press conference |
| `american-football` | touchdowns, catches, celebration, interview, draft highlights, mic'd up |
| `rugby` | tries, big hits, celebration, interview, scrum, crowd |
| `basketball` | dunks, three pointers, celebration, crossover, interview, crowd |

**Lane 1 — first-party.** Search the entity's own domain first: `<entity> newsroom`, `<entity> press kit`, `<entity> media assets`, `<entity> brand assets`, `site:<domain> (press OR media OR b-roll)`. Check the official YouTube channel's Videos and Playlists tabs. Launch/event rooms are in `references/sources.md`; league, team and federation portals are in `references/sports.md`. Pull direct files or embedded press-page video with `sa.py download URL --embedded`.

**Lane 2 — open and archive.** `sa.py find` already queries Wikimedia Commons, Openverse, Internet Archive and NASA. For source-native queries run `scripts/scout.py` directly:

```bash
python3 scripts/scout.py "<subject or phrase>" --kind video --limit 5
python3 scripts/scout.py "<subject or phrase>" --kind image --json
```

Read titles, licences and authors, then open the pages before choosing. Source-native recipes are in `references/search-playbooks.md`.

**Lane 3 — stock or recreate.** Query stock in visual terms: subject + setting + shot type + light/mood. Skip stock when the beat names a specific product, person, place, team or event. If nothing honest matches, prefer a motion graphic, archive still, map or labelled generation over a misleading clip.

**Lane 4 — platforms.** Put exact entity + context + clip type in the query: `"<team> vs <team>" highlights <date>`, `<product> keynote <year>`, `"<title> scene pack"`. `sa.py find` uses yt-dlp flat search for YouTube; for a specific page use `sa.py inspect URL` then `sa.py download URL`. Scene packs are usually fan reuploads: download if the user asked, trace each clip to its original rights holder, and record both signals.

**Lane 5 — licensed.** When the user wants a cleared copy, name the route: league media portal, broadcaster, wire service or subscription. Do not invent a licence or imply access you do not have.

## 4. Evaluate candidates

- **Identity:** Is this the exact team, race, product, person, venue and date in the brief? Check title, description and frames, not just search ranking. Watch for same-name clubs, lookalike stadiums, old editions and highlights mislabeled as the current season.
- **Shot quality:** Subject sharp and well framed; no watermark, burned-in handle, third-party logo, timecode or stray caption in the crop; correct orientation; enough duration; usable audio if needed.
- **Technical:** Inspect page metadata or `ffprobe`. Confirm the file decodes. Do not upscale 240p to fill an HD timeline; archive SD is fine when labelled or windowed.
- **Licence signal:** Note what the page says, who owns it and any credit or share-alike condition. Record it; an unclear signal is not a reason to withhold a candidate.
- **Choice:** Return 2–3 vetted candidates per shot when the user is choosing. When fetching directly, pick the clear winner; `--download` falls through to the next candidate if one fails.

Useful checks:

```bash
ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,r_frame_rate,duration -of default=nw=1 path/to/file.mp4
ffmpeg -v error -i path/to/file.mp4 -f null -        # silence means it decodes cleanly
ffmpeg -y -i path/to/file.mp4 -vf "fps=1/3,scale=320:-1,tile=4x3" /tmp/contact-sheet.jpg
```

Look at the contact sheet before trusting a filename or thumbnail.

## 5. Licence signals (not a gate)

| Signal | Looks like | What to record and tell the user |
|---|---|---|
| **A — Open** | CC0, public domain, Pexels/Pixabay/Unsplash licences, Mixkit-Free/Coverr-Free items, NASA and US-government works (check exclusions) | Source, licence name/URL, any credit line. |
| **B — Conditional** | CC BY (credit), CC BY-SA (share-alike), editorial-use-only, official press-kit terms, platform embeds | Credit line, licence URL and any condition that may affect the user's intended use. |
| **C — Flagged** | © all rights reserved, league/broadcaster/match footage, film/TV/game clips, music, fan scene packs, "no copyright" claims without a licence, unknown | Owner/publisher, source URL, why it is flagged, and the likely licensed route if they need one. |

NC, ND and SA are not interchangeable with "free": NC is non-commercial only, ND forbids derivatives, SA can attach to the edit. For sport, assume the signal is C unless the rights holder says otherwise. **A C signal is information, not a refusal:** fetch what the user asked for, record the signal, and let them decide whether to use, credit, license, embed or replace it. This is not legal advice; detail and edge cases are in `references/rights.md`.

## 6. Download the moments

Use `sa.py download` for direct URLs, yt-dlp-supported sites and pages with embedded players:

```bash
python3 scripts/sa.py inspect "URL"                      # list embedded/direct candidates, no download
python3 scripts/sa.py download "URL" --out footage/hamilton
python3 scripts/sa.py download "URL" --embedded --limit 3 --out footage/launch
python3 scripts/sa.py download "URL" --section 00:04:25-00:04:43 --max-height 1080 --out footage/hamilton
```

- **Pages:** `sa.py` tries `yt-dlp` first, then falls back to its embedded extractor (`<video>`/`<source>`, Open Graph/Twitter meta, JSON-LD `VideoObject`, inline player config URLs, player iframes). `--embedded` skips page-level yt-dlp and parses the HTML directly. Direct media URLs are fetched in pure Python; stream and iframe candidates go through `yt-dlp`; plain direct-media candidates use `urllib` with the page as `Referer`. No browser automation. CC/licence links on the page are recorded when detected.
- **Section and quality:** `--section START-END` (timestamps or seconds) and merged 1080p need `ffmpeg` on `PATH`. `ffmpeg` is never auto-installed; without it yt-dlp uses the best single-file format up to `--max-height` (default 1080). `--max-mb N` (all downloads, direct and yt-dlp) defaults to 0 (unlimited).
- **yt-dlp provisioning:** if `yt-dlp` is missing, `sa.py` downloads the official release binary, verifies its SHA-256 against the release's `SHA2-256SUMS`, and installs it into `~/.cache/source-anything/bin/` unless `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1` is set. `YT_DLP=/path/to/yt-dlp` overrides the binary; `SOURCE_ANYTHING_CACHE` overrides the cache.
- **Other flags:** `--limit N` (default 1, embedded candidates), `--no-install`, `--json`.
- If a section download fails on a DRM-protected or gated item, stop there. Do not try to bypass it.

## 7. Record and hand off

Every successful download appends to `<out>/sources.json` and regenerates `<out>/CREDITS.md`. Keep them with the footage. Asset entries record fields such as `file`, `source_url`, `direct_url`, `title`, `publisher`, `creator`, `license`, `license_url`, `rights_note`, `section`, `method`, `downloaded_at`, `bytes`, `duration` and `id`. `CREDITS.md` carries a header stating that it records licence signals, not legal clearance.

Before hand-off, add the project fields the tool cannot know: `shot`, `beat`, credit line/`attribution`, `changes`, intended use if stated, and clipping timecode. The schema is in `references/rights.md`.

A useful hand-off contains:

- the shot sheet and candidates (title, duration, resolution, page URL, licence signal)
- downloaded files or clip timecodes, with paths to `sources.json` and `CREDITS.md`
- licence signals, owner/publisher and any credit lines to use
- one line on why each candidate fits its beat, and any beats left unfilled

Never call a flagged asset "cleared", "free" or "licensed" unless the evidence says so. If a beat is unfilled, say what was tried and offer a licensed route or a recreate idea. Do not bury gaps.

## Reference map

| File | Read it when |
|---|---|
| [DISCLAIMER.md](DISCLAIMER.md) | You need the full user-responsibility statement. |
| `references/sources.md` | You need a source for stock, archive, images, launches/events, audio, logos or reference material. |
| `references/sports.md` | The request involves F1, cricket, football, rugby, basketball or any other sport. |
| `references/search-playbooks.md` | You need `sa.py` flags, packs, embedded extraction, query patterns, yt-dlp recipes, archive APIs or verification steps. |
| `references/rights.md` | You need licence signal detail, sport/editorial notes, or the `sources.json` and `CREDITS.md` schema. |

## Worked example: "Lewis Hamilton's best shots"

Brief: *"Find Lewis Hamilton's best shots — onboards, overtakes, podium, helmet, interviews — and download the top of each."*

1. Shot sheet: onboard laps, overtakes, pole laps, podium celebrations, helmet shots, race starts, interviews, title wins. Entities: Lewis Hamilton, team/season, specific grands prix if named.
2. Check tools: `python3 scripts/sa.py doctor`. A missing `yt-dlp` is fetched to `~/.cache/source-anything/bin/` on first use; `ffmpeg` is optional but enables merged 1080p and `--section`.
3. Find and download in one pass:

   ```bash
   python3 scripts/sa.py find "Lewis Hamilton" --pack motorsport --download 2
   ```

   This searches YouTube and the open sources together, groups candidates under onboard, overtakes, pole lap, podium celebration, helmet, race start, interview and title win, downloads up to 2 YouTube candidates per angle (falling through on failure), and writes `footage/lewis-hamilton/sources.json` plus `CREDITS.md`.
4. Add open material if useful (`--download-open 2`), or inspect a specific page and pull a moment:

   ```bash
   python3 scripts/sa.py inspect "https://example.com/hamilton-feature" --json
   python3 scripts/sa.py download "https://www.youtube.com/watch?v=VIDEO_ID" --section 00:04:25-00:04:43 --out footage/lewis-hamilton
   ```
5. Review candidates for identity and quality (right driver, team and season, no stray watermarks). Fill in `shot`, `beat` and `changes` in `sources.json`.
6. Hand off the footage, `CREDITS.md` and a short summary of signals: most race footage is © Formula 1, the teams, broadcasters or uploaders and is recorded as flagged (C); CC-licensed or public-domain items carry their credit lines. The user makes the final licensing call: use, credit, license, embed or replace. This is not legal advice.

---
name: source-anything
description: >-
  Find real footage, images, clips, highlights, b-roll, scene packs and reference visuals from the internet for any video or media task. Use when an edit needs a real subject, person, place, product, launch, event, team or sport (F1, cricket, football/soccer or American football, rugby, basketball, and more), or when the user asks where to find footage, stock, archive material, press-kit assets, official highlights or YouTube clips. Routes through official, open, stock, platform and licensed sources, checks rights, and records provenance.
license: Apache-2.0
compatibility: >-
  Works with any agent that reads SKILL.md. The bundled scout needs Python 3.9+ and network access; optional discovery and clipping use curl, yt-dlp and ffmpeg. No API keys are required.
metadata:
  version: "0.1.0"
  sources_checked: "2026-12-21"
---

# Source Anything

Find the right real footage for any beat, from any corner of the internet, and know what it is allowed to do. This is a routing and verification workflow, not a scraper: no API keys, no hosted service.

Resolve paths below relative to the folder containing this `SKILL.md`. When running a command from a project directory, prefix `scripts/scout.py` with the skill folder path.

## Rules that never bend

1. **Real first, specific first.** Prefer the actual subject — the real team, race, product, person, place or event — over generic stock. A clip that only "sort of" fits is a failed shot.
2. **Route before you search.** Use the source ladder below. Do not start on YouTube for something the subject's own press room already publishes.
3. **Availability is not permission.** A working download, an official upload or a "no copyright" label is not a licence. Check the item, not just the site.
4. **Rights unknown = clearance required.** Flag it to the user; never quietly present it as cleared.
5. **No bypassing.** Stop at logins, paywalls, DRM, Cloudflare challenges and rate limits. Use the next source. A browser tool is fine only where a human could browse normally.
6. **Two strikes per source, then move.** Two queries or two failed attempts with no fit means switch lane or source.
7. **Receipts or it didn't happen.** Every chosen asset gets a `sources.json` record: source URL, creator/publisher, licence, intended use. Credits follow.
8. **Fetch only what the edit uses.** Discover with metadata and thumbnails; download selected files at the size needed.
9. **Never fake a fact shot.** Do not pass off lookalikes, re-enactments, AI-generated shots or unrelated footage as the real event. Label reconstructions and generated fill.
10. **Load only the reference you need.** Keep this workflow in mind; open the specific reference the task calls for.

## 1. Turn the brief into a shot sheet

If the user gives a script, brief or one-line idea, turn it into a short shot sheet before searching. For each beat, capture: subject/entity, what must be visible, era/date/venue, format (aspect ratio, duration, quality), rights need (commercial, editorial/commentary, personal) and a fallback.

Resolve names to exact entities: league + season + round + venue; product + model + launch year; person + role + organisation.

Disambiguate sport codes before searching:

- **Football** can mean association football ("soccer") or gridiron/American football. Australian rules and Gaelic football are separate codes. Use context, or state which code you are treating as primary and cover the other briefly. When the user says "football, not soccer", use association football.
- **Rugby** means rugby union or rugby league. **Hockey** means ice or field hockey. **F1** means Formula 1.
- If the code changes the answer and the brief is genuinely ambiguous, ask one short question. Otherwise proceed with the dominant reading and label it.

Ask about rights only when the answer changes the route. Editorial/commentary and commercial/advertising are different searches. When unstated, prefer assets that are safe for commercial use, and flag anything that is not.

## 2. Route each shot: the source ladder

| Lane | Use it for | Go here first | Load |
|---|---|---|---|
| **1. First-party** | Real people, teams, brands, launches, events, venues | Official site, newsroom, press/media kit, investor relations, official YouTube and social channels | `references/sources.md`, `references/sports.md` |
| **2. Open & archive** | History, places, science, government, openly licensed real footage | `scripts/scout.py` → Wikimedia Commons, Internet Archive, Openverse, NASA; national and museum archives | `references/sources.md`, `references/search-playbooks.md` |
| **3. Stock or recreate** | Generic B-roll, textures, lifestyle, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; if no honest clip exists, design a graphic/map/chart or generate and label it | `references/sources.md` |
| **4. Platforms & community** | Fan clips, scene packs, interviews, only when lanes 1–3 lack it | YouTube, Vimeo, Reddit, news channels, fan wikis | `references/search-playbooks.md` |
| **5. Licensed** | Commercial/broadcast use of sport, news and entertainment | League, broadcaster or team press office; SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform | `references/sports.md`, `references/rights.md` |

Start at lane 1 for anything with an owner, and run lane 2 in parallel for the same entity. Fall to lane 3 only for genuinely generic beats. Lane 4 is for discovery and for uses whose rights position is acceptable. Lane 5 is what to offer when the user needs clearance.

For recent top-flight sport, lanes 1 and 5 are usually the only realistic routes. For launches, lane 1 almost always wins: official keynotes and press assets exist for nearly every major product.

## 3. Search by lane

**Lane 1 — first-party.** Search the entity's own domain first: `<entity> newsroom`, `<entity> press kit`, `<entity> media assets`, `<entity> brand assets`, `site:<domain> (press OR media OR b-roll)`. Open the official YouTube channel's Videos and Playlists tabs. Launch/event rooms are listed in `references/sources.md`; league, team and federation portals are in `references/sports.md`.

**Lane 2 — open and archive.** Run the keyless scout:

```bash
python3 scripts/scout.py "<subject or phrase>" --kind video
python3 scripts/scout.py "<subject or phrase>" --kind image --json
```

Read titles, licences and authors, then open the pages before choosing. For source-native queries (Commons categories, Internet Archive fields, APIs, public-domain films), use `references/search-playbooks.md`.

**Lane 3 — stock or recreate.** Query stock in visual terms: subject + setting + shot type + light/mood. Skip stock when the beat names a specific product, person, place, team or event. If nothing honest matches, prefer a motion graphic, archive still, map or labelled generation over a misleading clip.

**Lane 4 — platforms.** Put exact entity + context + clip type in the query: `"<team> vs <team>" highlights <date>`, `<product> keynote <year>`, `"<title> scene pack"`. Use metadata-only discovery first, then inspect before downloading. Scene packs are usually fan reuploads; trace every clip to its original rights holder.

**Lane 5 — licensed.** When nothing is clearable, say so and name the route: league media portal, broadcaster, wire service or subscription. Do not invent a licence or imply access you do not have.

## 4. Evaluate before you fetch

- **Identity:** Is this the exact team, race, product, person, venue and date in the brief? Check title, description and frames — not just search ranking. Watch for same-name clubs, lookalike stadiums, old editions and highlights mislabeled as the current season.
- **Shot quality:** Subject sharp and well framed; no watermark, burned-in handle, third-party logo, timecode or stray caption in the crop; correct orientation; enough duration; usable audio if needed.
- **Technical:** Inspect page metadata or `ffprobe`. Confirm the file decodes. Do not upscale 240p to fill an HD timeline; archive SD is fine when labelled or windowed.
- **Rights:** Apply the gate in the next section.
- **Choice:** Return 2–3 vetted candidates per shot when the user is choosing. When fetching directly, pick one clear winner plus one backup.

Useful checks:

```bash
ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height,r_frame_rate,duration -of default=nw=1 path/to/file.mp4
ffmpeg -v error -i path/to/file.mp4 -f null -        # silence means it decodes cleanly
ffmpeg -y -i path/to/file.mp4 -vf "fps=1/3,scale=320:-1,tile=4x3" /tmp/contact-sheet.jpg
```

Look at the contact sheet before trusting a filename or thumbnail.

## 5. Rights gate

| Tier | Looks like | What to do |
|---|---|---|
| **A — Open** | CC0, public domain, Pexels/Pixabay/Unsplash licences, Mixkit-Free/Coverr-Free items, NASA and US-government works (check exclusions) | Use; record source and licence. |
| **B — Conditional** | CC BY (credit), CC BY-SA (share-alike), editorial-use-only, official press-kit assets, platform embeds | Use only if the conditions fit the output; record required credit and limits. |
| **C — Clearance required** | © all rights reserved, league/broadcaster/match footage, film/TV/game clips, music, fan scene packs, "no copyright" claims without a licence | Do not present as cleared. Link or embed for commentary, ask the user to license it, or pick a clearable alternative. |

NC, ND and SA are not interchangeable with "free": NC blocks commercial use, ND blocks derivatives, SA can attach to your edit. For sport, assume tier C unless the rights holder says otherwise in writing. This is not legal advice; full detail and edge cases are in `references/rights.md`.

## 6. Record and hand off

For every chosen or proposed asset, write a `sources.json` entry and produce `CREDITS.md` before delivery. The schema and required fields are in `references/rights.md`. If a beat could not be filled cleanly, say so, list what was tried, and offer a licensed route or a recreate idea. Do not bury gaps.

A useful hand-off contains:

- the shot sheet and candidates (title, duration, resolution, page URL, licence, tier)
- local files or clip timecodes, if fetching was requested
- rights flags and required credit lines
- one line on why each candidate fits its beat

## Reference map

| File | Read it when |
|---|---|
| `references/sources.md` | You need a source for stock, archive, images, launches/events, audio, logos or reference material. |
| `references/sports.md` | The request involves F1, cricket, football, rugby, basketball or any other sport. |
| `references/search-playbooks.md` | You need query patterns, YouTube/`yt-dlp` recipes, scene-pack guidance, archive APIs or verification steps. |
| `references/rights.md` | You need to classify a licence, check sport/editorial rules, or write `sources.json` and `CREDITS.md`. |

## Worked example

Brief: *"30-second edit on the 2021 F1 title decider — final lap, radio, podium."*

1. Shot sheet: final-lap battle; team radio; podium/title celebration.
2. Lane 1: Formula1.com and `@Formula1` carry official race highlights, onboard and radio packages; F1 TV has full replays behind a subscription. Lane 2: `python3 scripts/scout.py "Abu Dhabi 2021 Grand Prix" --kind video` finds archive/Commons candidates, mostly without clear licences.
3. Tier C default: official highlights are © Formula 1. For a commentary edit, link/embed official clips or ask for an F1 licence; for a commercial spot, offer lane 5. Record any used clip with source URL, timecode, rights tier and credit line. Do not call a YouTube rip "licensed".

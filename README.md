# Source Anything

**A free, open-source agent skill and CLI that proactively finds and downloads the real footage, images, clips and highlights to make any video, with licence signals and receipts.**

Give an agent a beat — a football final, an F1 last lap, a phone launch, a 1960s factory, a cricket century, a scene pack — and it routes the search through official, open, stock and platform sources, groups candidates by shot angle, downloads the best ones, and writes `sources.json` and `CREDITS.md` as it goes.

No API keys. No Playwright. No MCP server. No hosted service. Just a skill an agent can read, a stdlib-only Python CLI (`sa.py`) that searches YouTube and keyless open archives and downloads from yt-dlp sites, direct URLs or embedded web players, a keyless open-source scout (`scout.py`), and an optional `yt-dlp` binary that `sa.py` can fetch for you.

> **Disclaimer — sourcing only, no licence granted.** Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it finds or downloads. You are solely responsible for determining whether a licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using anything found with it. It is not legal advice, and it does not bypass DRM, paywalls or logins. Read the full [DISCLAIMER.md](DISCLAIMER.md).

**License:** Apache 2.0 · **Skill:** `source-anything` v0.2.1 · **Sources checked:** 2026-12-21

## Why this exists

Stock libraries are good at "person typing on a laptop" and bad at "the actual thing that happened." Real requests are specific: the 2021 F1 title decider, India vs Australia in the 2023 World Cup final, a Samsung Unpacked keynote, a 1966 World Cup archive film, a scene pack from a specific episode. The footage exists, but it is scattered across press rooms, league channels, archives, stock libraries, subreddits and YouTube reuploads.

An agent with a web search tool can usually *find* a link. Three things are harder: knowing **where to look first**, actually **fetching the right moments** instead of stopping at a search result, and **keeping a usable record** of where each file came from and what licence signals it carries. Source Anything packages all three. Licensing decisions stay where they belong: with you.

## What's inside

```text
source-anything/
├── README.md
├── DISCLAIMER.md                     # sourcing only; no licence granted; user responsible
├── LICENSE                           # Apache License 2.0
├── NOTICE
├── CONTRIBUTING.md
├── tests/                            # unit tests for sa.py, embed.py and scout.py
└── skills/source-anything/
    ├── SKILL.md                      # the workflow the agent loads
    ├── DISCLAIMER.md                 # copy shipped with the skill (same text as repo root)
    ├── references/
    │   ├── sources.md                # stock, archives, launches, images, audio, reference
    │   ├── sports.md                 # F1, cricket, football codes, rugby codes, basketball + 14 more
    │   ├── search-playbooks.md       # sa.py toolkit, queries, yt-dlp, scene packs, archive APIs, QA
    │   └── rights.md                 # licence signals, sport/editorial notes, provenance schema
    └── scripts/
        ├── sa.py                     # find, inspect, download, doctor + automatic provenance
        ├── embed.py                  # embedded-page media extractor used by sa.py
        └── scout.py                  # keyless search: Wikimedia, Openverse, Internet Archive, NASA
```

## Install and requirements

The repository follows the standard `skills/<name>/SKILL.md` layout, so it works with any agent that reads `SKILL.md` and with the [`skills`](https://github.com/vercel-labs/skills) CLI.

```bash
# straight from GitHub (after cloning or using the skills CLI directly)
npx skills add spaxe-dev/source-anything --skill source-anything

# or from a local clone
git clone https://github.com/spaxe-dev/source-anything.git
cd source-anything
npx skills add . --skill source-anything
```

Or copy the skill folder into your agent's skills directory:

```bash
# project-level, for agents that read .agents/skills (Codex, OpenCode and others)
mkdir -p .agents/skills
cp -R skills/source-anything .agents/skills/source-anything

# Claude Code uses .claude/skills instead of .agents/skills
```

Requirements and optional extras:

- **Python 3.9+**, standard library only. The bundled scripts (`sa.py`, `embed.py`, `scout.py`) run with no pip installs.
- **`yt-dlp`** for YouTube and other yt-dlp-supported sites. If it is not on `PATH`, `sa.py` downloads the official release binary from the [yt-dlp releases](https://github.com/yt-dlp/yt-dlp/releases/latest), verifies its SHA-256 against the release's `SHA2-256SUMS`, and installs it into `~/.cache/source-anything/bin/`. Disable that with `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1`. Override the cache with `SOURCE_ANYTHING_CACHE`, or point at a specific binary with `YT_DLP=/path/to/yt-dlp`.
- **`ffmpeg` and `ffprobe`** on `PATH`: optional and never auto-installed. They enable merged 1080p downloads and `--section` clipping. Without `ffmpeg`, `yt-dlp` falls back to the best single-file format up to `--max-height`.
- No browser automation, no API keys, no MCP server, no hosted service.

Check your setup with `python3 skills/source-anything/scripts/sa.py doctor`; add `--install` to fetch `yt-dlp` into the cache.

## Try it

Ask in plain language:

- "Find Lewis Hamilton's best shots — onboards, overtakes, podium, helmet, interviews — and download the top two of each."
- "I need India vs Australia from the 2023 Cricket World Cup final: a wicket celebration, a boundary and a crowd shot. Download candidates and record the licences."
- "Find launch-video B-roll for a new smartwatch: official press renders, two keynote moments and three real wrist shots in 9:16. Save the credits."
- "Find 1950s factory footage from the Internet Archive and a modern B-roll equivalent that matches the camera move."
- "Pull the video from this launch page and tell me what is embedded on it."
- "Find a scene pack for a particular episode, download what you find, and trace each shot back to the original trailer or press kit."

A good hand-off lists what was fetched, where it came from and what the licence signals say. For example:

| # | Beat | Candidate | Where from | Licence signal | Recorded |
|---|---|---|---|---|---|
| 01 | Onboard lap | Lewis Hamilton onboard lap | YouTube — uploader checked | © rights holder; standard YouTube terms — **flagged (C)** | file, `sources.json` entry, URL, timecode, credit line |
| 02 | Podium celebration | Podium and trophy moment | YouTube — official F1 channel | © Formula 1 — **flagged (C)** | file, credit line, licence signal |
| 03 | Title win | Generic trophy-lift atmosphere, labelled generic | Wikimedia Commons / Pexels | CC BY 4.0 or Pexels licence — **open/conditional (A/B)** | author, licence URL, credit line |

Source Anything does not stop at "here is the official source, licensing is unclear". It gets the clip you asked for, writes the receipt, and records the licence signal so you can decide whether to use, credit, license, embed or replace it.

## How the toolkit works

`sa.py` is the main entry point. Run it from the repo root as `python3 skills/source-anything/scripts/sa.py ...`; if the skill folder is your working directory, use `python3 scripts/sa.py ...`.

### `sa.py find SUBJECT` — proactive shot finder

Searches YouTube (via yt-dlp flat search, no API key) and keyless open sources (Wikimedia Commons, Openverse, Internet Archive, NASA via `scout.py`) at the same time, then groups candidates by shot angle. With `--download`, it fetches the best candidates immediately, falling through to the next candidate when one fails.

```bash
# Group candidates into motorsport angles and download the top 2 per angle
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton" --pack motorsport --download 2

# Plain subject search across all sources, no shot-angle grouping
python3 skills/source-anything/scripts/sa.py find "Apollo 11"

# Custom angles; download the top YouTube candidate per angle and the top 2 open-source results
python3 skills/source-anything/scripts/sa.py find "Artemis launch" --angles "liftoff,crowd,rocket" \
  --download 1 --download-open 2 --out footage/artemis
```

| Flag | Default | What it does |
|---|---|---|
| `--pack NAME` | — | Built-in shot-angle pack: `generic`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`. |
| `--angles "a,b,c"` | — | Custom shot angles/types overriding the pack, e.g. `"onboard,overtakes,podium,helmet,interview"`. |
| `--shots` | — | Use the `generic` pack when neither `--pack` nor `--angles` is given. Without any of the three, it runs a plain subject search — except that a subject ending in `best`/`top` + `shots`/`moments`/`clips`/`highlights` (for example "best shots" or "top moments") is trimmed to the subject and treated as the chosen pack (or `--shots`). |
| `--kind video\|image\|all` | `all` | Media kind for open sources. |
| `--sources LIST` | `all` | Comma list of `youtube,wikimedia,openverse,archive,nasa`, or `all`. |
| `--per-angle N` | `3` | YouTube candidates returned per shot angle. |
| `--open-limit N` | `5` | Candidates per open source. |
| `--download N` | off | Proactively download up to the top N YouTube candidates per angle, falling through to the next candidate if one fails. |
| `--download-open N` | off | Download up to the top N open-source results (direct media from Wikimedia and Openverse, NASA asset manifests, Internet Archive video files). |
| `--max-duration SECONDS` | `1800` | When downloading from `find`, skip YouTube candidates longer than this and try the next one; `0` disables the limit. |
| `--out DIR` | `footage/<subject-slug>` when downloading | Output folder. |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB for downloads, direct and yt-dlp; `0` is unlimited. |
| `--no-install` | off | Do not auto-install `yt-dlp`. |
| `--json` | off | Machine-readable output on stdout; logs go to stderr. |

Built-in packs:

| Pack | Shot angles |
|---|---|
| `generic` | highlights, best moments, skills, celebration, interview, behind the scenes, slow motion, iconic moments |
| `motorsport` | onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win |
| `cricket` | batting, bowling, wicket, six, century celebration, crowd, interview, training |
| `football` | goals, skills, celebration, crowd, interview, training, press conference |
| `american-football` | touchdowns, catches, celebration, interview, draft highlights, mic'd up |
| `rugby` | tries, big hits, celebration, interview, scrum, crowd |
| `basketball` | dunks, three pointers, celebration, crossover, interview, crowd |

Every download writes a `sources.json` entry and regenerates `CREDITS.md` in the output folder.

### `sa.py download URL [URL ...]` — fetch media

Handles direct media URLs, yt-dlp-supported sites (YouTube, Vimeo, Dailymotion and more) and pages with embedded players.

```bash
# A yt-dlp-supported page or a direct media URL
python3 skills/source-anything/scripts/sa.py download "https://www.youtube.com/watch?v=VIDEO_ID" --out footage/hamilton

# One 18-second section (requires ffmpeg on the yt-dlp path; timestamps or seconds)
python3 skills/source-anything/scripts/sa.py download "https://www.youtube.com/watch?v=VIDEO_ID" \
  --section 00:04:25-00:04:43 --out footage/hamilton

# A page with an embedded player: skip page-level yt-dlp, parse the HTML
python3 skills/source-anything/scripts/sa.py download "https://example.com/launch" --embedded --limit 2 --out footage/launch
```

| Flag | Default | What it does |
|---|---|---|
| `--out DIR` | `downloads` | Output folder. |
| `--embedded` | off | Skip page-level `yt-dlp` and parse the page HTML for embedded media. |
| `--section START-END` | — | Download a section, e.g. `00:04:25-00:04:43`; timestamp or seconds. Requires ffmpeg on the yt-dlp download path. |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB for any downloaded file (direct or yt-dlp); `0` is unlimited. |
| `--limit N` | `1` | How many embedded candidates to pull with `--embedded`. |
| `--no-install` | off | Do not auto-install `yt-dlp`. |
| `--json` | off | Machine-readable output on stdout; logs go to stderr. |

For a page URL, direct media URLs are downloaded in pure Python. Otherwise `sa.py` tries `yt-dlp` first and falls back to the embedded extractor, which recognises `<video>`/`<source>` tags, Open Graph and Twitter video meta, JSON-LD `VideoObject` `contentUrl`/`embedUrl`, inline player config URLs (`.mp4`, `.webm`, `.mov`, `.m4v`, `.m3u8`, `.mpd`) and player `<iframe>`s. Stream and iframe candidates go through `yt-dlp`; plain direct-media candidates are fetched with Python `urllib` using the page as `Referer`. No browser automation. When the page exposes CC or licence links, `sa.py` records them. Each successful download appends an entry to `<out>/sources.json` and regenerates `<out>/CREDITS.md`.

### `sa.py inspect URL [URL ...]` — look before you download

Lists embedded and direct media candidates on a page without downloading: kind, source, URL, licence link detected and page title.

```bash
python3 skills/source-anything/scripts/sa.py inspect "https://example.com/press-kit" --json
```

### `sa.py doctor [--install] [--json]`

Shows your Python version, `yt-dlp` path and version, `ffmpeg`/`ffprobe` availability and the cache directory. `--install` installs `yt-dlp` into `~/.cache/source-anything/bin/` if it is missing.

```bash
python3 skills/source-anything/scripts/sa.py doctor
python3 skills/source-anything/scripts/sa.py doctor --install --json
```

### `scout.py` — keyless open-source search

`scout.py` still works standalone. It searches four keyless open sources in parallel and prints candidates with licence and author metadata; `sa.py find` uses it for the open-source side of every search.

```bash
python3 skills/source-anything/scripts/scout.py "cricket highlights" --kind video --limit 5
python3 skills/source-anything/scripts/scout.py "Apollo 11" --kind all --source wikimedia,archive,nasa --json
python3 skills/source-anything/scripts/scout.py "collection:(prelinger) AND title:(factory)" --source archive --kind video
```

Example output (trimmed):

```markdown
### Wikimedia Commons (2)
1. **Hamilton vs Verstappen in 2021 Formula 1 season.png** — image · CC BY 4.0 · Shibasishdr
   - Page: https://commons.wikimedia.org/wiki/File:Hamilton_vs_Verstappen_in_2021_Formula_1_season.png
   - File: https://upload.wikimedia.org/wikipedia/commons/a/a4/Hamilton_vs_Verstappen_in_2021_Formula_1_season.png
   - License: https://creativecommons.org/licenses/by/4.0
```

| Source | Media | Key | Good for |
|---|---|---|---|
| Wikimedia Commons | image, video | none | Real places, events, clubs, historic and local footage |
| Openverse | image | none | CC/PD images from Flickr, museums and the web |
| Internet Archive | image, video | none | Archive film, TV, ephemera, old sport |
| NASA Image and Video Library | image, video | none | Space, launches, Earth science |

`scout.py` is a discovery shortcut, not an oracle: results are candidates, and metadata can be incomplete. Open the page, check the item, then record it. See [search-playbooks.md](skills/source-anything/references/search-playbooks.md) for the flags, source-native queries and limits.

### Automatic provenance

Every successful `sa.py find` download or `sa.py download` appends to `<out>/sources.json` and regenerates `<out>/CREDITS.md`. Each asset entry records fields such as `file` (relative), `source_url`, `direct_url`, `title`, `publisher`, `creator`, `license`, `license_url`, `rights_note`, `section`, `method` (`yt-dlp`, `embedded-direct`, `embedded-yt-dlp`, `open-direct`; a plain direct-URL fetch records `direct`), `downloaded_at`, `bytes`, `duration` and `id`.

`license` and `rights_note` are recorded signals, not clearance. A typical undetected case reads "Not detected — verify on source page; user responsible for clearance". `CREDITS.md` carries a header stating that it records licence signals, not legal clearance. The schema and how to extend it are in [rights.md](skills/source-anything/references/rights.md).

## How it thinks

Every shot is routed through five lanes, starting with the source closest to the subject:

| Lane | Use it for | Examples |
|---|---|---|
| **1. First-party** | Real people, teams, brands, products, launches, venues | Newsroom, press kit, official YouTube, investor relations, league/team/club channels |
| **2. Open & archive** | History, places, science, government, openly licensed real footage | Wikimedia Commons, Internet Archive, Openverse, NASA, national archives, museums |
| **3. Stock or recreate** | Generic B-roll, textures, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; motion graphic or labelled generation |
| **4. Platforms & community** | Highlights, fan clips, scene packs, interviews, embedded players | YouTube, Vimeo, Dailymotion, Reddit, news channels |
| **5. Licensed** | When you need a cleared copy for commercial or broadcast use | League/broadcaster media office, SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform |

Then licence signals, not a gate: **A — Open** (CC0, public domain, permissive stock), **B — Conditional** (credit, share-alike, editorial-only, press-kit terms), **C — Flagged** (all rights reserved, league/broadcast footage, film/TV/game clips, unknown). Unknown is flagged as C. The toolkit records the signal and names the likely owner; it does not refuse, block or enforce. You decide whether to use, credit, license, embed or replace.

Two details matter more than they look:

- **Sport codes are disambiguated first.** "Football" is treated as association football when that is the context, but American football, Australian rules and Gaelic football are separate routes. Rugby union and rugby league are separate. "Hockey" means ice or field.
- **Official does not mean free.** Official highlights and press kits are the best way to find the real clip and the right owner; they are rarely a reuse licence. The skill records the difference instead of blurring it.

## What it covers

- **Sport:** Formula 1 and motorsport, cricket, association football, American football, rugby union, rugby league, basketball — plus quick plays for Olympics, tennis, golf, athletics, cycling, combat sports, hockey, baseball, esports, kabaddi, volleyball, table tennis, snooker/darts, surfing and winter sports. Every entry names official channels, archive routes, community leads and fan-style search queries; built-in `sa.py find` packs cover motorsport, cricket, football, American football, rugby and basketball.
- **Launches and events:** Apple, Google, Microsoft, Samsung, OpenAI, Meta, NVIDIA, Tesla, SpaceX, Amazon, CES, MWC and IFA, with the query patterns to find press kits and keynotes.
- **Open and archive:** Internet Archive, Wikimedia Commons, Library of Congress, NARA, NASA, ESA, NOAA, USGS, Smithsonian, The Met, Art Institute of Chicago, Rijksmuseum, Europeana, DPLA, BFI, NFB and national archives.
- **Images:** Wikimedia Commons, Openverse, Unsplash, Pexels, Flickr Commons, museum open access, plus logos, icons, GIFs, maps and screenshots.
- **Audio and reference:** Freesound, Mixkit, Incompetech, Free Music Archive, Jamendo, ccMixter, and study-only references such as film-grab, ShotDeck, Mobbin and Refs.
- **Techniques:** exact-name query grammar, web-search operators, YouTube filters as of late 2026, `sa.py find`/`download`/`inspect`, embedded-player extraction, `yt-dlp` metadata inspection and section clipping, scene-pack tracing, archive APIs and QA checks.

Checked on **2026-12-21**. Directories and APIs drift; when a source changes, fix the reference and bump the checked date.

## What already exists (and how this differs)

Nothing below is a competitor to beat; most are useful and several are excellent at their slice of the problem. As of December 2026, no single project we found combines a general, no-key source-routing skill for real subjects with sports playbooks, proactive download and embedded-player extraction, YouTube scene-pack guidance, and automatic provenance with licence signals. Licensing responsibility stays with the user.

| Project | What it does well | Where Source Anything differs |
|---|---|---|
| [vargHQ/skills — video-asset-sources](https://github.com/vargHQ/skills/blob/main/video-asset-sources/SKILL.md) | The strongest existing directory for **stock and production assets**: 97 databases tested, licence traps, tested no-key queries, B-roll, music, SFX, motion blocks, fonts, icons, LUTs, HDRIs | It is organised around asset libraries for making a video, not around finding the exact real-world subject. No league/team/federation directory, sports playbooks, download workflow or YouTube scene-pack guidance. Use them together: theirs for production assets, ours for real footage. |
| [edotheDev/claude-video-kit — footage-sourcing](https://github.com/edotheDev/claude-video-kit/blob/main/.claude/skills/footage-sourcing/SKILL.md) | Closest in spirit: a concise playbook for choosing real footage over stock, public-domain archives, official uploads, Wikimedia, Internet Archive and provenance. Part of a larger video-editing kit. | Focused on the taste/edit side of real footage, with no source directory per entity, sport playbooks, scene-pack tracing, download tooling or standalone scout. |
| [connerkward/web-media-getter-skill](https://github.com/connerkward/web-media-getter-skill) | Zero-dependency fan-out across free image/video/GIF APIs (Openverse, Wikimedia, Internet Archive, LoC, NASA, Pexels, Pixabay, GIPHY) with attribution sidecars | An API-first retrieval tool. It does not cover first-party press rooms, sports rights holders, launch events, YouTube discovery or embedded-page extraction, and its provenance is an attribution sidecar rather than a licence-signal record. |
| [Clypmint/clypmint-broll](https://github.com/Clypmint/clypmint-broll) | "B-roll of anything": one API key, natural-language shot search across Wikimedia, NASA, Internet Archive and others, vision-checked, with a hosted MCP/REST/CLI | A hosted-service model with a key and a specific B-roll bench. Source Anything is forkable Markdown plus stdlib Python with an optional yt-dlp binary, and treats highlights, launches and sport as first-class. |
| [edigeh/broll-mcp](https://github.com/edigeh/broll-mcp) | Public-domain B-roll from the Internet Archive as an MCP server, with provenance per clip | Single-source (Internet Archive), MCP-shaped, and built around cutting public-domain B-roll rather than sourcing any subject. |
| [louisedesadeleer/b-roll-finder](https://github.com/louisedesadeleer/b-roll-finder) and [matt-j-penny/free-b-roll](https://github.com/matt-j-penny/free-b-roll) | Turn a transcript or voiceover into a B-roll cut from stock libraries | Downstream editing workflows built on Pexels/Pixabay/Unsplash; they assume the right stock clip exists. |
| [DojoCodingLabs/remotion-superpowers — find-footage](https://github.com/DojoCodingLabs/remotion-superpowers/blob/main/skills/find-footage/SKILL.md) | Pexels footage inside a full Remotion production studio | Optimised for Remotion + Pexels; not a general sourcing router. |
| [dtsoden/stock-media-skill](https://github.com/dtsoden/stock-media-skill) | Saves web-ready free stock photos and video from Pexels and Pixabay | Stock-only, two sources. |
| [morluto/rea](https://github.com/morluto/rea) | The inspiration: a sharp agent skill that grew into a CLI/MCP, docs, showcases and a community — while staying free and open source | REA reverse-engineers software; Source Anything sources media. We copied the "skill with its own references and workflows" idea, not the scope: no API keys, no MCP and no hosted service. |

If you know a project this table missed, open an issue or a PR.

## Contributing

Contributions are welcome, especially:

- a league, club, federation, archive or launch room that is missing, with the URL, what it is best for, access method and licence signal;
- a tested search recipe or `sa.py`/`yt-dlp`/API command that reliably finds or fetches something hard;
- tests for `sa.py`, `embed.py` and `scout.py`, or fixes to parsing, downloads and provenance output;
- a sport playbook or shot-angle pack for an under-covered region, league or women's competition;
- corrections to stale links, changed licences or changed platform features.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR. Keep the skill lean: put detail in `references/`, keep `SKILL.md` under roughly 200 lines, and do not add a dependency when a command or paragraph will do.

## License and disclaimer

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it helps you find or download. You are solely responsible for determining whether any licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using any footage found with it. It is not legal advice, and it does not bypass DRM, paywalls or logins. Third-party footage, tools and services mentioned here are not endorsed. Read the full [DISCLAIMER.md](DISCLAIMER.md).

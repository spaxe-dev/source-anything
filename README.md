# Source Anything

**A free, open-source agent skill and CLI that finds and downloads the real footage, images, clips and highlights for any video — with licence signals and receipts.**

Give an agent a beat — a football final, an F1 last lap, a phone launch, a 1960s factory, a cricket century, a scene pack — and Source Anything routes the search through official, open, stock and platform sources, groups candidates by shot angle, downloads the ones you pick, and writes `sources.json` and `CREDITS.md` as it goes.

No API keys. No MCP server. No hosted service. Just a skill an agent can read, a Python 3.9+ standard-library CLI (`sa.py`) that searches YouTube and four keyless open archives and downloads from yt-dlp sites, direct URLs or embedded web players, and an optional `yt-dlp` binary it can fetch for you.

> **Disclaimer — sourcing only, no licence granted.** Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it finds or downloads. You are solely responsible for determining whether a licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using anything found with it. It is not legal advice, and it does not bypass DRM, paywalls, logins or bot challenges. Read the full [DISCLAIMER.md](DISCLAIMER.md).

**License:** Apache-2.0 · **Skill:** `source-anything` v0.2.1 · **Sources checked:** 2026-12-21 · [Worked examples](docs/showcase.md) · [Limits and workarounds](docs/limitations.md)

## Quickstart (30–60 seconds)

```bash
# 1. Get it — install the skill into your agent, or clone and run the CLI from the repo root (below)
npx skills add spaxe-dev/source-anything --skill source-anything
git clone https://github.com/spaxe-dev/source-anything.git && cd source-anything

# 2. Check the toolchain (Python 3.9+ is all that is required)
python3 skills/source-anything/scripts/sa.py doctor

# 3. First search: candidates only, grouped by shot angle
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --per-angle 2
```

`find` prints a Markdown candidate list (or JSON with `--json`), grouped by shot angle. Trimmed from a live run on 2026-12-21 (each angle normally lists several candidates; one is shown):

```text
## Source Anything — Lewis Hamilton · pack: motorsport
Found **16** YouTube candidates and **5** open-source candidates.

### Shot type: onboard (2)
1. 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap — FORMULA 1 · 2:01 · 700.7K views
   https://www.youtube.com/watch?v=PK1_Y9JU1Ow
...

### Open sources
**Wikimedia Commons** (2)
1. Wikipedia speedrunning from Lewis Hamilton to Kamala Harris.webm — video · CC BY 3.0 · Asylumer!

### Notes and errors
- open:openverse/image: HTTP 429 from api.openverse.org
```

Now download the top candidate per angle and watch the receipts appear:

```bash
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport \
  --download 1 --max-height 360 --max-mb 8 --out footage/hamilton
```

```text
### Downloaded (5) → /path/to/footage/hamilton

- `/path/to/footage/hamilton/2017 Azerbaijan Grand Prix ｜ Lewis Hamilton Onboard Pole Lap [PK1_Y9JU1Ow].mp4` — [onboard] 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap
- …4 more files
Provenance: `/path/to/footage/hamilton/sources.json` · Credits: `/path/to/footage/hamilton/CREDITS.md`

### Notes and errors
- youtube/overtakes: download did not complete within --max-mb 8; removed partial files
- youtube/interview: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden
- youtube/title win: yt-dlp failed: ERROR: unable to download video data: HTTP Error 403: Forbidden
```

`footage/hamilton/` then holds the `.mp4` files, `sources.json` (one entry per file) and `CREDITS.md`. In this run 5 of 8 angles landed; the other three hit a 403 or the 8 MB cap and were reported, not hidden. Raise or drop `--max-mb` and `--max-height` for full-size files. Every output ends with a reminder that licence signals are not clearance. If `yt-dlp` is not on `PATH`, `sa.py` fetches the official release binary once into `~/.cache/source-anything/bin/` and verifies its SHA-256; `ffmpeg` is optional and never installed for you. Installed with `npx`? The scripts are inside the installed skill folder (often `.agents/skills/source-anything/scripts/`) — same commands, different prefix. Full transcripts: [docs/showcase.md](docs/showcase.md).

## Try these

1. **Lewis Hamilton's best shots** — all eight motorsport angles (onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win), top candidates downloaded as they are found: `python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --download 2 --download-open 1`
2. **Cricket or football** — custom angles or a built-in pack (`football`, `american-football`, `rugby`, `basketball`, …). The skill disambiguates sport codes first (association football vs American football, rugby union vs league, and 14 more sports in the playbook):
   ```bash
   python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" --angles "wicket,celebration,crowd" --download 2
   python3 skills/source-anything/scripts/sa.py find "cricket world cup final" --pack cricket --download 1 --download-open 2
   ```
3. **An embedded press page** — look before you download, then pull the media embedded in the page HTML (and any licence link it exposes):
   ```bash
   python3 skills/source-anything/scripts/sa.py inspect "https://example.com/launch"
   python3 skills/source-anything/scripts/sa.py download "https://example.com/launch" --embedded --limit 2 --out footage/launch
   ```
4. **Research and archive** — open-archive search with licence and author signals; `scout.py` also takes source-native queries:
   ```bash
   python3 skills/source-anything/scripts/sa.py find "Apollo 11" --sources nasa,archive --kind video --download-open 1
   python3 skills/source-anything/scripts/scout.py "collection:(prelinger) AND title:(factory)" --source archive --kind video
   ```

Search results vary by day, region and upstream rate limits. When a source is down or a download is rejected, the run says so under "Notes and errors". Two real examples from the captures: Openverse answered `429`, and the top Wikimedia hit for Lewis Hamilton was a Wikipedia-speedrunning clip that merely mentions him — candidates are candidates, so check them before you edit.

## Provenance is automatic

Every successful `sa.py find ... --download` or `sa.py download` appends to `<out>/sources.json` and regenerates `<out>/CREDITS.md`. A real entry from a YouTube `--section` clip (long free-text fields shortened with `…` here; the files contain the full text):

```json
{
  "project": "section", "updated": "2026-12-21T18:29:21Z",
  "disclaimer": "Licence fields record signals found by Source Anything at download time; they are not legal clearance. …",
  "assets": [{
    "file": "Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4",
    "source_url": "https://www.youtube.com/watch?v=_1JcfJ21ebg", "direct_url": null,
    "title": "Lewis Hamilton Best F1 Celebrations",
    "publisher": "Mercedes-AMG PETRONAS F1 Team", "creator": "Mercedes-AMG PETRONAS F1 Team",
    "license": "Not detected — verify on source page; user responsible for clearance", "license_url": null,
    "rights_note": "Licence signal recorded only; Source Anything grants no licence. …",
    "section": "00:00:10-00:00:18", "method": "yt-dlp", "downloaded_at": "2026-12-21T18:29:21Z",
    "bytes": 1550564, "duration": 8.0, "source_duration": 52, "id": "_1JcfJ21ebg",
    "extractor": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=_1JcfJ21ebg"
  }]
}
```

```markdown
# Credits and rights
_Generated by Source Anything from `sources.json`. Licence fields record signals found at download time, not legal clearance. …_

## 1. `Lewis Hamilton Best F1 Celebrations [_1JcfJ21ebg] [00.00.10-00.00.18].mp4`
- **Title:** Lewis Hamilton Best F1 Celebrations
- **Publisher / creator:** Mercedes-AMG PETRONAS F1 Team
- **Licence signal:** Not detected — verify on source page; user responsible for clearance
- **Source:** https://www.youtube.com/watch?v=_1JcfJ21ebg
- **Section:** 00:00:10-00:00:18
- **Downloaded:** 2026-12-21T18:29:21Z via yt-dlp (1550564 bytes)
```

`license` and `rights_note` are recorded signals, not clearance. Other entries add context fields: `angle` for `find`, `embedded_source` / `embedded_on` / `page_title` for embedded pages, `open_source` / `open_kind` for open archives, `extractor` / `webpage_url` / `source_duration` for yt-dlp. Add your own `shot`, `beat`, `attribution` and `changes` before hand-off; the schema is in [rights.md](skills/source-anything/references/rights.md).

## Commands at a glance

Run from the repo root as `python3 skills/source-anything/scripts/sa.py COMMAND`; from inside the skill folder use `python3 scripts/sa.py COMMAND`. `find` and `download` both accept `--no-install` (do not auto-install `yt-dlp`) and `--json` (JSON on stdout; logs/progress on stderr).

### `find SUBJECT` — search by subject and shot angle

Searches YouTube (via `yt-dlp` flat search, no API key) and the keyless open sources (Wikimedia Commons, Openverse, Internet Archive, NASA) in parallel, groups candidates by shot angle, and optionally downloads with fall-through to the next candidate on failure.

| Flag | Default | What it does |
|---|---|---|
| `--pack NAME` | — | Shot-angle pack: `generic`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`. |
| `--angles "a,b,c"` | — | Custom shot angles overriding the pack (up to 12), e.g. `"onboard,overtakes,podium,helmet,interview"`. |
| `--shots` | off | Use the `generic` pack. With none of `--pack` / `--angles` / `--shots`, `find` does a plain subject search — except a subject ending in *best/top + shots/moments/clips/highlights* is trimmed to the subject and treated as `--shots` (or the chosen pack). |
| `--kind` | `all` | Media kind for open sources: `video`, `image` or `all`. |
| `--sources LIST` | `all` | Comma list from `youtube,wikimedia,openverse,archive,nasa`, or `all`. Aliases: `yt`, `commons`, `ia`, `internetarchive`. |
| `--per-angle N` | `3` | YouTube candidates returned per angle (1–10). |
| `--open-limit N` | `5` | Candidates per open source (1–25). |
| `--download N` | off | Download up to the top N YouTube candidates per angle (max 20); falls through to the next candidate if one fails. |
| `--download-open N` | off | Download up to the top N open-source results (max 20). |
| `--max-duration SECONDS` | `1800` | Skip YouTube candidates longer than this when downloading; `0` = no limit. |
| `--out DIR` | `footage/<subject-slug>` when downloading | Output folder. |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB for downloads (direct, yt-dlp and open). |

| Pack | Shot angles |
|---|---|
| `generic` | highlights, best moments, skills, celebration, interview, behind the scenes, slow motion, iconic moments |
| `motorsport` | onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win |
| `cricket` | batting, bowling, wicket, six, century celebration, crowd, interview, training |
| `football` | goals, skills, celebration, crowd, interview, training, press conference |
| `american-football` | touchdowns, catches, celebration, interview, draft highlights, mic'd up |
| `rugby` | tries, big hits, celebration, interview, scrum, crowd |
| `basketball` | dunks, three pointers, celebration, crossover, interview, crowd |

### `download URL [URL ...]` — fetch direct media, yt-dlp sites or embedded players

Direct media URLs are fetched with pure Python. For a page, `sa.py` tries `yt-dlp` first, then parses the HTML for `<video>` / `<source>`, Open Graph and Twitter video meta, JSON-LD `VideoObject`, inline player-config URLs (`.mp4`, `.webm`, `.mov`, `.m4v`, `.m3u8`, `.mpd`) and player `<iframe>`s. Stream and iframe candidates go through `yt-dlp`; plain direct-media candidates use `urllib` with the page as `Referer`. CC/licence links on the page are recorded when detected. No browser automation.

| Flag | Default | What it does |
|---|---|---|
| `--out DIR` | `downloads` | Output folder. |
| `--embedded` | off | Skip page-level `yt-dlp`; parse the page HTML for embedded media. |
| `--section START-END` | — | Download one range, e.g. `00:04:25-00:04:43` or `265-283`. Requires `ffmpeg` on `PATH`. |
| `--max-height N` | `1080` | Maximum video height for yt-dlp downloads. |
| `--max-mb N` | `0` (unlimited) | Maximum file size in MB (direct and yt-dlp); `0` = unlimited. |
| `--limit N` | `1` | How many embedded candidates to pull with `--embedded`. |

### `inspect`, `doctor` and `scout.py`

| Command | Flags | What it does |
|---|---|---|
| `inspect URL [URL ...]` | `--json` | Lists embedded/direct candidates on a page — kind, source, URL, priority, licence link, title — without downloading. Probes `yt-dlp` metadata only if a binary is already available (never auto-installs). |
| `doctor` | `--install`, `--json` | Shows Python version, cache dir, `yt-dlp` path/version, `ffmpeg`/`ffprobe` paths and whether auto-install is disabled. `--install` fetches `yt-dlp` into the cache if missing. |
| `scout.py "QUERY"` | `--kind`, `--source` / `--sources`, `--limit N` (6), `--timeout SEC` (20), `--json` | Standalone keyless open-source search: Wikimedia Commons, Openverse (images only), Internet Archive, NASA. `--kind` takes `video`, `image` or `all`. Returns raw results with page URL, direct file URL or asset manifest, author and licence. |

Source-native `scout.py` queries and limits are in [search-playbooks.md](skills/source-anything/references/search-playbooks.md).

## How it works

`find` runs the YouTube search and the open-source queries concurrently, then ranks YouTube hits with a lexical score over the title (subject and angle tokens), plus small bonuses for views, verified channels and workable durations. Open-source hits are filtered to titles that mention most of the subject and ranked by title relevance. Candidate lists are a starting point, not a verdict: check frames, dates and owners before you edit.

Every shot is routed through five lanes, starting with the source closest to the subject:

| Lane | Use it for | Go first |
|---|---|---|
| **1. First-party** | Real people, teams, brands, products, launches, venues | Newsroom, press kit, official YouTube, investor relations, league/team channels |
| **2. Open & archive** | History, places, science, government, openly licensed footage | Wikimedia Commons, Internet Archive, Openverse, NASA, national archives, museums |
| **3. Stock or recreate** | Generic B-roll, textures, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; or a labelled graphic/generation |
| **4. Platforms & community** | Highlights, fan clips, scene packs, interviews, embedded players | YouTube, Vimeo, Dailymotion, Reddit, news channels |
| **5. Licensed** | When a cleared copy is needed for commercial or broadcast use | League/broadcaster media office, SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform |

Licence signals, not a gate: **A — Open** (CC0, public domain, permissive stock), **B — Conditional** (credit, share-alike, editorial-only, press-kit terms), **C — Flagged** (all rights reserved, league/broadcast footage, film/TV/game clips, unknown). Unknown is flagged as C. The toolkit records the signal and names the likely owner; it does not refuse, block or enforce. Official does not mean free: an official upload proves the clip exists and shows who owns it.

The agent-facing workflow — turning a brief into a shot sheet, disambiguating sport codes, choosing lanes, checking candidates and handing off — is in [SKILL.md](skills/source-anything/SKILL.md), backed by [sources.md](skills/source-anything/references/sources.md), [sports.md](skills/source-anything/references/sports.md), [search-playbooks.md](skills/source-anything/references/search-playbooks.md) and [rights.md](skills/source-anything/references/rights.md).

## What it does not do yet

- **No autonomous research.** `sa.py` and `scout.py` run the queries you give them; they do not browse pages or decide what to search next. Planning, entity checks and candidate vetting are the agent's job with [SKILL.md](skills/source-anything/SKILL.md). Stock libraries, wires and many national archives are listed in the references as places to go, not automated `find` sources.
- **No vision check or verification model.** Ranking is lexical on titles, channel and duration heuristics; frames are never inspected. A top result can be the wrong season, a different sport code, or off-topic. Check frames and `ffprobe` output before you edit.
- **Open archives are noisy and rate-limited.** Results depend on upstream APIs and anonymous limits: Openverse returns `429`s, Internet Archive items often carry no licence field, and NASA video renditions can be large. Failures and size caps are reported under "Notes and errors", not hidden.
- **No browser automation.** JavaScript-only or MSE-only players with no media URLs in the HTML cannot be read; `inspect` says so and `--embedded` fails cleanly. `yt-dlp` may still handle known hosts. Playwright-style browser automation is not bundled; any future browser support would be an opt-in extra — never a default, and never a way around DRM, logins, paywalls or bot challenges.
- **No automatic licence clearance.** `license`, `license_url` and `CREDITS.md` record what was detected; detection can be missing or wrong, and open-archive metadata is unverified. You decide whether to use, credit, license, embed or replace.
- **No benchmark yet.** We publish no accuracy, recall or speed benchmark. Correctness rests on unit tests (`python3 -m unittest discover -s tests`) and manual live runs on Linux; macOS and Windows are untested in this repo. YouTube downloads also depend on `yt-dlp` keeping pace with the platform, and 403s happen.
- **`ffmpeg` is optional and never installed.** Without it there is no merged 1080p and no `--section`; without `ffprobe` the recorded `duration` falls back to extractor metadata.

Full list with mitigations: [docs/limitations.md](docs/limitations.md).

## Prior art (and how this differs)

Nothing below is a competitor to beat; most are useful and several are excellent at their slice of the problem. As of December 2026, no single project we found combines a general, no-key source-routing skill for real subjects with sports playbooks, proactive download and embedded-player extraction, YouTube scene-pack guidance, and automatic provenance with licence signals. Licensing responsibility stays with the user.

| Project | What it does well | Where Source Anything differs |
|---|---|---|
| [vargHQ/skills — video-asset-sources](https://github.com/vargHQ/skills/blob/main/video-asset-sources/SKILL.md) | The strongest existing directory for **stock and production assets**: 97 databases tested, licence traps, tested no-key queries, B-roll, music, SFX, motion blocks, fonts, icons, LUTs, HDRIs | Organised around asset libraries for making a video, not around finding the exact real-world subject. No league/team/federation directory, sports playbooks, download workflow or YouTube scene-pack guidance. Use them together: theirs for production assets, ours for real footage. |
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

Contributions are welcome, especially: a missing league, club, federation, archive, press room or launch room (with URL, best use, access route and licence signal); a tested search recipe or `sa.py` / `yt-dlp` / API command that reliably finds or fetches something hard; tests or fixes for `sa.py`, `embed.py` and `scout.py`; a sport playbook or shot-angle pack for an under-covered region, league or women's competition; and corrections to stale links or changed licences and platform features.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR. Keep the skill lean: detail goes in `references/`, `SKILL.md` stays under roughly 200 lines, scripts stay Python-3.9+ stdlib-only (optional `yt-dlp`/`ffmpeg` only), and licence signals stay non-blocking. `DISCLAIMER.md` exists at the repo root and inside `skills/source-anything/`; the two copies must stay byte-identical. Before a PR, run `python3 -m unittest discover -s tests -v` and `python3 -m py_compile skills/source-anything/scripts/sa.py skills/source-anything/scripts/embed.py skills/source-anything/scripts/scout.py`.

## License and disclaimer

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it helps you find or download. You are solely responsible for determining whether any licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using any footage found with it. It is not legal advice, and it does not bypass DRM, paywalls or logins. Third-party footage, tools and services mentioned here are not endorsed. Read the full [DISCLAIMER.md](DISCLAIMER.md).

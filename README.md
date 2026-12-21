# Source Anything

**A free, open-source agent skill for finding the footage, images, clips and highlights to make any video — with receipts.**

Give an agent a beat — a football final, an F1 last lap, a phone launch, a 1960s factory, a cricket century, a scene pack — and it should know where to look, what to bring back and what the rights allow. Source Anything packages that knowledge as one lean skill: a routing workflow, a checked source directory, sport-by-sport playbooks, search recipes and a keyless scout.

No API keys. No MCP server. No hosted service. Just a skill an agent can read and a small script it can run.

**License:** Apache 2.0 · **Skill:** `source-anything` · **Sources checked:** 2026-12-21

## Why this exists

Stock libraries are good at "person typing on a laptop" and bad at "the actual thing that happened." Real requests are specific: the 2021 F1 title decider, India vs Australia in the 2023 World Cup final, a Samsung Unpacked keynote, a 1966 World Cup archive film, a scene pack from a specific episode. The footage exists, but it is scattered across press rooms, league channels, archives, stock libraries, subreddits and YouTube reuploads — and the best-looking result is often the one you are least allowed to use.

An agent with a web search tool can usually *find* something. The hard parts are knowing **where to look first**, **stopping it from grabbing the wrong clip**, and **knowing what it can legally do with the clip it found**. Source Anything is a compact playbook for those three things.

## What's inside

```text
source-anything/
├── README.md
├── LICENSE                         # Apache License 2.0
├── NOTICE
├── CONTRIBUTING.md
└── skills/source-anything/
    ├── SKILL.md                      # the workflow the agent loads
    ├── references/
    │   ├── sources.md                # stock, archives, launches, images, audio, reference
    │   ├── sports.md                 # F1, cricket, football codes, rugby codes, basketball + 14 more
    │   ├── search-playbooks.md       # queries, yt-dlp, scene packs, archive APIs, QA
    │   └── rights.md                 # licence gate, sport/editorial rules, provenance schema
    └── scripts/
        └── scout.py                  # keyless search: Wikimedia, Openverse, Internet Archive, NASA
```

## Install

The repository follows the standard `skills/<name>/SKILL.md` layout, so it works with any agent that reads `SKILL.md` and with the [`skills`](https://github.com/vercel-labs/skills) CLI.

```bash
git clone <repository-url> source-anything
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

No dependencies are needed for the skill itself. `scripts/scout.py` uses only Python 3.9+ and the standard library. Optional discovery and clipping work best with `curl`, `yt-dlp` and `ffmpeg`.

## Try it

Ask in plain language:

- "Cut me a 30-second vertical edit of the 2021 F1 title decider. Find the final-lap, team-radio and podium footage, and tell me what's cleared and what needs a licence."
- "Find launch-video B-roll for a new smartwatch: official press renders, two keynote moments and three real wrist shots in 9:16. Save the credits."
- "I need India vs Australia from the 2023 Cricket World Cup final: a wicket celebration, a boundary and a crowd shot. Find candidates with sources and licences; don't use anything that can't be cleared."
- "Find 1950s factory footage from the Internet Archive and a modern B-roll equivalent that matches the camera move."
- "Find a scene pack for a particular episode, then trace each shot back to the official trailer or press kit so we know what we can actually use."

A good hand-off looks like this:

| # | Beat | Candidate | Where from | Licence / tier | What to do |
|---|---|---|---|---|---|
| 01 | Final-lap overtake | Formula 1 — 2021 Abu Dhabi GP race highlights, 00:04:25–00:04:43 | [Official F1 channel](https://www.youtube.com/watch?v=7QJ-N-AQJYc) | © Formula 1 — **C** | Embed/link or license; record timecode and credit |
| 02 | "Ford v Ferrari" pit stop comparison | — | — | — | No clearable source; offer recreate or licensed route |
| 03 | Night race atmosphere | Pexels — generic floodlit circuit | Pexels | Pexels licence — **A** | Use only as clearly generic atmosphere, not as the real venue |

Some prompts will end in "here is the official source, here is why it is tier C, and here is what a licence costs you." That is a successful outcome, not a failure.

## How it thinks

Every shot is routed through five lanes, starting with the source closest to the subject:

| Lane | Use it for | Examples |
|---|---|---|
| **1. First-party** | Real people, teams, brands, products, launches, venues | Newsroom, press kit, official YouTube, investor relations, league/team/club channels |
| **2. Open & archive** | History, places, science, government, openly licensed real footage | Wikimedia Commons, Internet Archive, Openverse, NASA, national archives, museums |
| **3. Stock or recreate** | Generic B-roll, textures, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; motion graphic or labelled generation |
| **4. Platforms & community** | Fan clips, scene packs, interviews, when official/open routes lack it | YouTube, Vimeo, Reddit, news channels |
| **5. Licensed** | Commercial/broadcast use of sport, news and entertainment | League/broadcaster media office, SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform |

Then the rights gate: **A — Open** (use it), **B — Conditional** (credit / editorial-only / share-alike conditions apply), **C — Clearance required** (link, embed, license, or replace). Unknown counts as C. Every chosen asset gets a `sources.json` entry, so the credits write themselves and nobody has to remember where a clip came from three weeks later.

Two details matter more than they look:

- **Sport codes are disambiguated first.** "Football" is treated as association football when that is the context, but American football, Australian rules and Gaelic football are separate routes. Rugby union and rugby league are separate. "Hockey" means ice or field.
- **Official does not mean free.** Official highlights and press kits are the best way to find the real clip and the right owner; they are rarely a reuse licence. The skill records the difference instead of blurring it.

## The scout tool

`scout.py` searches four keyless open sources in parallel and prints candidates with licence and author metadata:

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

## What it covers

- **Sport:** Formula 1 and motorsport, cricket, association football, American football, rugby union, rugby league, basketball — plus quick plays for Olympics, tennis, golf, athletics, cycling, combat sports, hockey, baseball, esports, kabaddi, volleyball, table tennis, snooker/darts, surfing and winter sports. Every entry names official channels, archive routes, community leads and fan-style search queries.
- **Launches and events:** Apple, Google, Microsoft, Samsung, OpenAI, Meta, NVIDIA, Tesla, SpaceX, Amazon, CES, MWC and IFA, with the query patterns to find press kits and keynotes.
- **Open and archive:** Internet Archive, Wikimedia Commons, Library of Congress, NARA, NASA, ESA, NOAA, USGS, Smithsonian, The Met, Art Institute of Chicago, Rijksmuseum, Europeana, DPLA, BFI, NFB and national archives.
- **Images:** Wikimedia Commons, Openverse, Unsplash, Pexels, Flickr Commons, museum open access, plus logos, icons, GIFs, maps and screenshots.
- **Audio and reference:** Freesound, Mixkit, Incompetech, Free Music Archive, Jamendo, ccMixter, and study-only references such as film-grab, ShotDeck, Mobbin and Refs.
- **Techniques:** exact-name query grammar, web-search operators, YouTube filters as of late 2026, `yt-dlp` metadata inspection and section clipping, scene-pack tracing, archive APIs and QA checks.

Checked on **2026-12-21**. Directories and APIs drift; when a source changes, fix the reference and bump the checked date.

## What already exists (and how this differs)

Nothing below is a competitor to beat; most are useful and several are excellent at their slice of the problem. As of December 2026, no single project we found combines a general, no-key source-routing skill for real subjects with sports playbooks, YouTube scene-pack guidance and a provenance/rights gate.

| Project | What it does well | Where Source Anything differs |
|---|---|---|
| [vargHQ/skills — video-asset-sources](https://github.com/vargHQ/skills/blob/main/video-asset-sources/SKILL.md) | The strongest existing directory for **stock and production assets**: 97 databases tested, licence traps, tested no-key queries, B-roll, music, SFX, motion blocks, fonts, icons, LUTs, HDRIs | It is organised around asset libraries for making a video, not around finding the exact real-world subject. No league/team/federation directory, sports playbooks or YouTube scene-pack workflow. Use them together: theirs for production assets, ours for real footage. |
| [edotheDev/claude-video-kit — footage-sourcing](https://github.com/edotheDev/claude-video-kit/blob/main/.claude/skills/footage-sourcing/SKILL.md) | Closest in spirit: a concise playbook for choosing real footage over stock, public-domain archives, official uploads, Wikimedia, Internet Archive and provenance. Part of a larger video-editing kit. | Focused on the taste/edit side of real footage, with no source directory per entity, sport playbooks, scene-pack tracing or standalone scout. |
| [connerkward/web-media-getter-skill](https://github.com/connerkward/web-media-getter-skill) | Zero-dependency fan-out across free image/video/GIF APIs (Openverse, Wikimedia, Internet Archive, LoC, NASA, Pexels, Pixabay, GIPHY) with attribution sidecars | An API-first retrieval tool. It does not cover first-party press rooms, sports rights holders, launch events, YouTube discovery or licence judgement. |
| [Clypmint/clypmint-broll](https://github.com/Clypmint/clypmint-broll) | "B-roll of anything": one API key, natural-language shot search across Wikimedia, NASA, Internet Archive and others, vision-checked, with a hosted MCP/REST/CLI | A hosted-service model with a key and a specific B-roll bench. Source Anything is forkable Markdown plus a stdlib script, and treats highlights, launches and sport as first-class. |
| [edigeh/broll-mcp](https://github.com/edigeh/broll-mcp) | Public-domain B-roll from the Internet Archive as an MCP server, with provenance per clip | Single-source (Internet Archive), MCP-shaped, and built around cutting public-domain B-roll rather than sourcing any subject. |
| [louisedesadeleer/b-roll-finder](https://github.com/louisedesadeleer/b-roll-finder) and [matt-j-penny/free-b-roll](https://github.com/matt-j-penny/free-b-roll) | Turn a transcript or voiceover into a B-roll cut from stock libraries | Downstream editing workflows built on Pexels/Pixabay/Unsplash; they assume the right stock clip exists. |
| [DojoCodingLabs/remotion-superpowers — find-footage](https://github.com/DojoCodingLabs/remotion-superpowers/blob/main/skills/find-footage/SKILL.md) | Pexels footage inside a full Remotion production studio | Optimised for Remotion + Pexels; not a general sourcing router. |
| [dtsoden/stock-media-skill](https://github.com/dtsoden/stock-media-skill) | Saves web-ready free stock photos and video from Pexels and Pixabay | Stock-only, two sources. |
| [morluto/rea](https://github.com/morluto/rea) | The inspiration: a sharp agent skill that grew into a CLI/MCP, docs, showcases and a community — while staying free and open source | REA reverse-engineers software; Source Anything sources media. We copied the "skill with its own references and workflows" idea, not the scope. No CLI framework or MCP is needed here. |

If you know a project this table missed, open an issue or a PR.

## Contributing

Contributions are welcome, especially:

- a league, club, federation, archive or launch room that is missing, with the URL, what it is best for, access method and licence signal;
- a tested search recipe or `yt-dlp`/API command that reliably finds something hard;
- a sport playbook for an under-covered region, league or women's competition;
- corrections to stale links, changed licences or changed platform features.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR. Keep the skill lean: put detail in `references/`, keep `SKILL.md` under roughly 250 lines, and do not add a dependency when a command or paragraph will do.

## License and disclaimer

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

Source Anything is a sourcing and provenance workflow, not legal advice, and it does not grant rights to any third-party footage, image, logo, music or trademark. It intentionally gives no instructions for bypassing paywalls, logins, DRM or access controls. You are responsible for the rights and permissions for what you publish.

# Source Anything

**A free, open-source agent skill and CLI that searches the open web, researches, verifies and downloads real footage, images, clips and highlights for any video — with evidence, licence signals and receipts.**

Give an agent a beat — a football final, an F1 last lap, a phone launch, a 1960s factory, a cricket century, a scene pack, or an obscure archive reel — and Source Anything searches the open web for it (using the host agent's web search or an optional search provider, then a bounded crawl/media extractor), resolves entities, discovers official sites and press pages when they are not in its directory, searches YouTube and open archives, scores candidates with evidence, previews real sampled frames/contact sheets for visual verification, downloads the best ones and writes `sources.json` and `CREDITS.md` as it goes.

No API keys required. No MCP server. No hosted service. Just a skill an agent can read, a Python 3.9+ stdlib-only CLI (`sa.py`), an optional `yt-dlp` binary it can fetch (SHA-256 verified), optional `ffmpeg`/`ffprobe`, and optional browser rendering with a user-installed Playwright or Obscura backend.

> **Disclaimer — sourcing only, no licence granted.** Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it finds or downloads. You are solely responsible for determining whether a licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using anything found with it. It is not legal advice, and it does not bypass DRM, paywalls, logins or bot challenges. Read the full [DISCLAIMER.md](DISCLAIMER.md).

**License:** Apache-2.0 · **Skill:** `source-anything` v0.3.0 · **Sources checked:** 2026-12-21 · [Worked examples](docs/showcase.md) · [Limits and workarounds](docs/limitations.md) · [Evals](evals/README.md)

## Quickstart (30–60 seconds)

```bash
# 1. Install the skill into your agent, or clone and run the CLI from the repo root
npx skills add spaxe-dev/source-anything --skill source-anything
git clone https://github.com/spaxe-dev/source-anything.git && cd source-anything

# 2. Check the toolchain (Python 3.9+ is all that is required; --check-stock shows optional stock key status)
python3 skills/source-anything/scripts/sa.py doctor

# 3. Research a subject that is not in the directory: entity + official sites + press/media leads
python3 skills/source-anything/scripts/sa.py research "Lewis Hamilton" --limit 8

# 4. First search: verified candidates grouped by shot angle (candidates only)
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --per-angle 1

# 5. Open-web discovery: save result URLs from your agent's web search to search-results.txt (or configure a provider), then crawl/extract/rank
python3 skills/source-anything/scripts/sa.py discover "obscure 1906 archive film" --url-file search-results.txt --json

# 6. Visually verify a finalist: real sampled frames -> contact sheet + pixel checks (open the JPEG yourself)
python3 skills/source-anything/scripts/sa.py preview "https://www.youtube.com/watch?v=VIDEO_ID" --out previews
```

**Agent-first usage.** Install the skill into an agent that reads `SKILL.md` and has web search/browser tools (OpenCode, Claude Code, Codex-style agents, etc.). Ask naturally: *“Use source-anything to find the most obscure real footage of X; search the open web, crawl what you find, download and visually verify it.”* The agent plans the queries, runs its own web search, passes result URLs to `sa.py discover`, picks candidates, downloads them, opens the real-frame contact sheets and records review verdicts. `sa.py` is deterministic tooling — it does not contain an LLM — so the **agent** is the open-web search fan-out; `discover` is the CLI crawler/extractor/ranker it calls. The commands in this README are what the agent (or you, directly) runs under the hood. If you configure `SOURCE_ANYTHING_SEARXNG_URL`, `SOURCE_ANYTHING_BRAVE_API_KEY`/`BRAVE_API_KEY` or `SOURCE_ANYTHING_TAVILY_API_KEY`/`TAVILY_API_KEY` (environment or project `.env`), `sa.py discover "query"` can also perform query-expanded search itself.

`research` resolves named entities via Wikipedia/Wikidata (aliases, official website, YouTube channel, social handles; a YouTube channel fallback from Wikipedia external links fills `entity.youtube` when Wikidata P2397 is missing) and probes official sites for press/media pages, sitemaps, feeds and embedded media. Generic/b-roll and vague news-event requests are classified separately and return honest leads without entity resolution or official-site probing; historical/named events with a clear date/entity phrase (for example "Apollo 11 Moon landing 1969" or "1906 San Francisco earthquake") attempt resolution but only accept near-exact, high-coverage Wikipedia titles whose page type is a historical event, disaster, mission, film or similar — sports clubs, organisations and unrelated people are rejected. Search matches need title-token, type/context corroboration and are flagged or rejected when weak or ambiguous. Probable-official fallback sites (Wikipedia external links, never confirmed official) report skipped reasons and counts in `skipped_sites`/stats; `--probe-probable-official` probes entity-specific seed URLs first, requires subject-term overlap in link text/URL (never just the seed page header/domain), and drops seed candidates whose page returns 404/410. Probed subject-relevant media from probable-official institutional (.gov/.edu/.mil/.int) hosts stays a lead by default (`download_candidates: []`); `--allow-probable-official-downloads` opts it into download candidates with `official: false` and explicit `download_provenance`. Every candidate carries `auto_download`, `role` (`download_candidate` or `lead`), `relevance`, and preserved `page_title` / `page_origin` evidence; `download_candidates` is a list of candidate dicts (same schema as `candidates`, filtered to `auto_download: true`):

```text
## Research — Lewis Hamilton
**Entity:** Lewis Hamilton — British racing driver (born 1985)
- Official website: https://www.lewishamilton.com/
- YouTube: https://www.youtube.com/channel/UCHl4MB8UalGLUydbWdBzG1Q
...
### Official sources (11)
- **official_website** · confidence 0.97 — Wikidata P856 (official website)
  https://www.lewishamilton.com/
- **youtube** · confidence 0.88 — Wikidata P2397 (YouTube channel ID)
  https://www.youtube.com/channel/UCHl4MB8UalGLUydbWdBzG1Q
```

`find` prints a Markdown candidate list (or JSON with `--json`). Trimmed from a live run on the merged v0.3.0 build:

```text
## Source Anything — Lewis Hamilton · pack: motorsport
Found **8** YouTube candidates.
Verification focus: sport: motorsport · shots (short clips).

### Shot type: onboard (1)
1. 2017 Azerbaijan Grand Prix | Lewis Hamilton Onboard Pole Lap — FORMULA 1 · 2:01 · 700.7K views · confidence 0.96
   signals: + title contains exact subject phrase 'lewis hamilton' · + angle match: 'onboard' · + verified channel: FORMULA 1 · + duration 2:01 fits the shots target · + sport match: motorsport · +1 more
   https://www.youtube.com/watch?v=PK1_Y9JU1Ow

### Shot type: helmet (1)
1. Unboxing F1: Lewis Hamilton's new 2016 helmet — Mercedes-AMG PETRONAS F1 Team · 1:51 · 157.4K views · confidence 0.95
   signals: + title contains exact subject phrase 'lewis hamilton' · + angle match: 'helmet' · + verified channel: Mercedes-AMG PETRONAS F1 Team · + duration 1:51 fits the shots target · + sport match: motorsport
```

Now research, verify deeply, download and get receipts in one pass:

```bash
python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton" --pack motorsport \
  --research --deep --download 2 --max-height 1080 --max-duration 1200 --out footage/hamilton
# Add --download-research 2 only when you explicitly want relevant, confirmed-official research candidates too.
```

`--download N` downloads up to N YouTube candidates per angle; it never triggers research downloads. Research downloads are opt-in with `--download-research N` (default 0) and only consider candidates marked `auto_download: true` (confirmed official-site evidence plus a subject/relevance match). Both Markdown and JSON report the download split (`youtube`, `open`, `research`). `--deep` checks chapters and public captions for finalists and reports matching moments. Every download appends to `footage/hamilton/sources.json` and regenerates `CREDITS.md`. If `yt-dlp` is not on `PATH`, `sa.py` fetches the official release binary into `~/.cache/source-anything/bin/` and verifies its SHA-256 against `SHA2-256SUMS`; `ffmpeg` is optional, never auto-installed. Installed with `npx`? The scripts are inside the installed skill folder (often `.agents/skills/source-anything/scripts/`) — same commands, different prefix.

## What's inside

```text
source-anything/
├── README.md · LICENSE (Apache-2.0) · NOTICE · DISCLAIMER.md · CONTRIBUTING.md
├── docs/
│   ├── showcase.md                   # dated real runs and outputs
│   └── limitations.md                # honest limits with mitigations
├── evals/                            # 87-case dataset, offline fixtures, labelled baselines, README
├── tests/                            # offline unittest suite and local loopback fixtures
├── scripts/
│   ├── run_evals.py                  # offline/live eval runner + loopback fixture checks
│   └── check_docs.py                 # links, versions, disclaimers, CLI-doc coverage, policy scan
├── .github/workflows/                # CI matrix (Ubuntu 24.04/macOS/Windows × Python 3.9/3.12/3.14) + manual live evals
└── skills/source-anything/
    ├── SKILL.md                      # the agent workflow
    ├── DISCLAIMER.md                 # copy shipped inside the installed skill
    ├── references/                   # open web, research, verification, open search, sources, sports,
    │                                 # playbooks, download reliability, optional browser, licence signals
    └── scripts/
        ├── sa.py                     # research · find · discover · preview · review · download · inspect · doctor
        ├── discover.py               # open-web search fan-out, robots-aware crawl, embedded/feed media extraction
        ├── research.py               # entity resolution + official-site discovery
        ├── verify.py                 # intent parsing, confidence/signals, deep captions/chapters
        ├── visual.py                 # real-frame extraction, contact sheets, pixel checks, review records
        ├── embed.py                  # pure-Python static embedded-player extraction
        ├── browser_fetch.py          # optional --render backends (Playwright / Obscura)
        ├── licensing.py              # structured licence-signal normalization
        ├── partial.py                # native time-range partial downloads (MP4/HLS/DASH)
        └── scout.py                  # keyless open-archive search
```

## Try these (CLI examples the agent runs)

This is a demonstration list of what the agent invokes under the hood, not a separate end-user flow. You normally ask the agent for footage in natural language and it chooses among these lanes (starting with open-web discovery for obscure subjects).

1. **Open-web discovery for obscure media** — save your agent's web-search results (or paste URLs/Markdown/JSON into a file) and crawl/extract/rank them, or use a configured provider to run expanded queries:
   ```bash
   python3 skills/source-anything/scripts/sa.py discover "obscure 1906 archive film" --url-file search-results.txt --depth 1 --max-pages 15 --json
   python3 skills/source-anything/scripts/sa.py discover --url "https://museum.example.org/collection" --query "rare film" --render
   python3 skills/source-anything/scripts/sa.py discover "obscure 1906 archive film" --queries 3 --limit 15 --json   # provider required
   ```
2. **Research-first for a subject not in the source directory**
   ```bash
   python3 skills/source-anything/scripts/sa.py research "Apollo 11" --json
   python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --sources nasa,archive --kind video --download-open 1
   python3 skills/source-anything/scripts/sa.py find "Apollo 11" --research --download-research 1
   ```
3. **Lewis Hamilton's best shots, verified and downloaded**
   ```bash
   python3 skills/source-anything/scripts/sa.py find "Lewis Hamilton's best shots" --pack motorsport --deep --research --download 2
   ```
4. **Cricket, football, rugby, basketball, generic b-roll** — custom angles or a built-in pack; pass extra intent constraints without polluting search:
   ```bash
   python3 skills/source-anything/scripts/sa.py find "India vs Australia 2023 World Cup final" --angles "wicket,celebration,crowd" --download 2
   python3 skills/source-anything/scripts/sa.py find "football" --pack football --words "not soccer, 2024" --deep
   python3 skills/source-anything/scripts/sa.py find "rainy city street at night b-roll" --pack broll --angles "rain,neon" --deep --download 1
   ```
5. **Editor-ready clip with guardrails** — H.264/AAC preference, codec fields, size/duration caps, section clipping, optional transcode:
   ```bash
   python3 skills/source-anything/scripts/sa.py download "https://www.youtube.com/watch?v=VIDEO_ID" \
     --section 00:04:25-00:04:43 --max-height 1080 --max-duration 600 --max-mb 250 --out footage/clip
   python3 skills/source-anything/scripts/sa.py download "https://example.org/clip.webm" --transcode h264 --out footage/clip
   ```
6. **Real-frame preview and visual review** — inspect decoded frames, not just titles/metadata. Downloads auto-generate contact sheets when ffmpeg/ffprobe are on PATH; `preview` samples real frames before downloading; `review` records the verdict after you open the sheet:
   ```bash
   python3 skills/source-anything/scripts/sa.py preview "https://www.youtube.com/watch?v=VIDEO_ID" --out previews --samples 6 --columns 3
   python3 skills/source-anything/scripts/sa.py preview "URL" --out previews --start 10 --end 20 --frame-width 320
   python3 skills/source-anything/scripts/sa.py preview "URL" --out previews --thumbnail-only   # poster only; flagged as not video frames
   python3 skills/source-anything/scripts/sa.py review footage/clip --file clip.mp4 --verdict pass \
     --matches "raw moonwalk, Apollo 11, 1969" --notes "6 frames checked; no watermark" --reviewer agent
   ```
7. **Embedded press pages, and optional JS rendering** — static HTML extraction is free; `--render` needs a user-installed backend:
   ```bash
   python3 skills/source-anything/scripts/sa.py inspect "https://example.com/launch"
   python3 skills/source-anything/scripts/sa.py download "https://example.com/launch" --embedded --limit 2 --out footage/launch
   python3 skills/source-anything/scripts/sa.py inspect "https://example.com/js-player" --render --json
   ```

Search results vary by day, region and upstream rate limits. When a source is down or a download is rejected, the run says so under "Notes and errors" — Openverse rate limits, Wikimedia busy responses and YouTube 403s are surfaced, not hidden. Candidates are candidates: check confidence, frames and the source page before editing.

## Provenance is automatic

Every successful download is persisted immediately: `sa.py` appends (or updates the existing entry for that file) in `<out>/sources.json` and regenerates `<out>/CREDITS.md` with atomic writes after each completed file, so an interrupted run keeps provenance for everything that already landed. `find`/`download` also write incremental `<out>/find-state.json` / `<out>/download-state.json`; an interrupted CLI run cleans active partials, updates the state, prints partial JSON (so a redirected `find.json` is valid) and exits 128+signal. `project` defaults to the subject for `find` (or `--project-name`) and to the first downloaded item's readable title for `download`; an existing manifest `project` is kept unless `--project-name` is passed. Real entry from a merged v0.3.0 run (long evidence text shortened here):

```json
{
  "file": "Dickson Greeting (1891) – ... [YulAIPiwaVA].mp4",
  "source_url": "https://www.youtube.com/watch?v=YulAIPiwaVA",
  "title": "Dickson Greeting (1891) – ... Public Domain Film",
  "publisher": "History of Cinema. Public domain films",
  "license": "Creative Commons Attribution license (reuse allowed) → CC-BY (version unspecified) (yt-dlp metadata; verify on source page)",
  "license_spdx": "CC-BY",
  "license_display": "CC-BY (version unspecified)",
  "license_scope": "platform-metadata",
  "license_confidence": "medium",
  "license_source": "yt-dlp",
  "license_reason": "yt-dlp platform metadata declares CC-BY (version unspecified). … verify at source.",
  "license_signals": [{"spdx": "CC-BY", "scope": "platform-metadata", "confidence": "medium", "source": "yt-dlp", "raw": "Creative Commons Attribution license (reuse allowed)"}],
  "section": null, "method": "yt-dlp", "bytes": 500865, "duration": 17.694,
  "video_codec": "h264", "audio_codec": "aac", "container": "mp4", "editor_ready": true
}
```

```markdown
## 1. `Dickson Greeting (1891) – … [YulAIPiwaVA].mp4`
- **Title:** Dickson Greeting (1891) – William K.L. Dickson & William Heise – Public Domain Film
- **Publisher / creator:** History of Cinema. Public domain films
- **Licence signal:** CC-BY (version unspecified) — scope: platform-metadata; confidence: medium
- **Licence evidence:** yt-dlp platform metadata declares CC-BY (version unspecified). … (source: yt-dlp)
- **Source:** https://www.youtube.com/watch?v=YulAIPiwaVA
- **Downloaded:** … via yt-dlp (500865 bytes)
```

`license` and `rights_note` record signals, not clearance. Other fields appear as relevant: `angle` / `shot` (labels; `download` accepts `--angle` and `--shot`), `origin_page` / `page_title` (origin page context for direct/CDN/research media), `embedded_source` / `embedded_on` / `embedded_url` / `page_title`, `rendered`, `license_checked_on`, `research` (with `found_on`, surfaced in `CREDITS.md` as "Found on page" / "Research provenance"), `extractor` / `webpage_url` / `source_duration`, `resumed_from_bytes`, `transcode` / `transcode_source` / `transcode_failed`, `visual` (decoded-frame evidence: `evidence_type`, `contact_sheet`, `frames`, `sheet_sha256`, `media`, `mechanical` pixel checks and `review` verdict/actor/time/sheet hash) plus top-level `contact_sheet` / `needs_visual_review`. Add your own `beat`, `attribution` and `changes` before hand-off. Schema: [rights.md](skills/source-anything/references/rights.md) and [download-reliability.md](skills/source-anything/references/download-reliability.md).

## Commands at a glance

Run from the repo root as `python3 skills/source-anything/scripts/sa.py COMMAND` (or `python3 scripts/sa.py` inside the skill folder). All commands support `--json`; `find`/`download` accept `--no-install`.

### `research SUBJECT` — when the directory has no answer

Resolves named entities via Wikipedia/Wikidata (no keys), then probes official sites within strict bounds (robots.txt, home/newsroom/press links, sitemaps, RSS/Atom feeds, up to 3 inspected pages, embedded media, licence links). Generic/b-roll and vague news-event queries skip entity resolution and official-site probing and return provider leads only; historical/named events with an explicit date/entity phrase resolve only to near-exact, high-coverage event/disaster/mission/film-type titles, rejecting sports clubs, organisations and unrelated people. Weak or ambiguous Wikipedia matches are rejected rather than forced. `--entity NAME` (alias `--as-entity NAME`) forces entity resolution for a supplied phrase even on a vague event/generic subject. Official-domain probing requires Wikidata P856 or a clear entity-name link, blocks archives/news aggregators/labs/unrelated institutions, short-circuits failed/blocked sites and caps sitemaps at 1 MB; probable-official fallback sites that are skipped are reported in `skipped_sites` with reason/count, and `--probe-probable-official` strictly probes only subject-relevant seed URLs/links (still `official: false`). Optional search providers (SearXNG, Brave, Tavily, Google Programmable Search, Bing, Mojeek, Marginalia, Common Crawl, GDELT via env/project `.env`) add leads; keyless mode works without them. Flags: `--limit N` (1–50, default 12), `--entity NAME` / `--as-entity NAME`, `--probe-probable-official`, `--allow-probable-official-downloads`, `--json`. Details: [research-playbook.md](skills/source-anything/references/research-playbook.md).

### `find SUBJECT` — search, verify, optionally research and download

Searches YouTube (yt-dlp flat search) and the keyless open sources (Wikimedia Commons, Openverse, Internet Archive, NASA) in parallel, adds configured optional stock providers (Pexels/Pixabay/Unsplash keys from the environment or a project `.env`) or prints a lane-3 stock prompt, adds research candidates with `--research`, scores with evidence, groups by shot angle and can download with fall-through. Angle matching handles common lemmas/synonyms (`rain` ↔ `rainy`/`raining`, `neon` ↔ `neon-lit`) and treats angles as soft hints for generic/b-roll requests while keeping them strict for entity/sport packs. Open results carry licence tier/subtier, resolution/duration/size evidence and a `rank_reason`; ranking orders Public Domain/CC0 ahead of CC-BY/BY-SA, other open terms, conditional and unknown signals, applies a low-resolution quality penalty and prefers original archival sources (Wikimedia/LOC) over Archive reuploads. `--download-open` applies the same `--min-height` gate as YouTube auto-selection (unknown dimensions pass with a note), skips candidates without usable media, records `pick_reason` and skip reasons, and stays within the find total byte budget. Open auto-download selects only `license_tier: open` results by default; conditional/unknown-licence results stay listed and are skipped with a `--allow-conditional` remedy (opt in with `--allow-conditional`), and budget exhaustion reports the skipped open pick instead of silently falling through to a conditional/NC-ND item. `find` also supports `--dry-run` to print the projected selection and sizes without downloading or writing files. Interrupted `find`/`download` runs remove active/stale partial artifacts and record removed names (including the active `.part`) in `partial_files_cleaned`, write incremental `<out>/find-state.json` / `download-state.json`, and print partial JSON on interrupt; completed files remain in `sources.json`/`CREDITS.md`.

| Flag | Default | What it does |
|---|---|---|
| `--pack NAME` | — | Shot-angle pack: `generic`, `broll`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`. `broll` covers city street, rain, neon, night, crowd, hands, aerial, traffic, slow motion and coffee clips. |
| `--angles "a,b,c"` | — | Custom shot angles overriding the pack (up to 12). |
| `--shots` | off | Use the `generic` pack; a subject ending in *best/top + shots/moments/clips/highlights* is trimmed and treated as a shot search automatically. |
| `--words TEXT` | — | Extra verification constraints, e.g. `"not soccer, women, 2024"`; not added to the search query. |
| `--deep` | off | Check chapters and public captions for finalists (metadata/subtitles only) and report matched moments; slower. |
| `--research` / `--research-limit N` | off / `12` | Add entity resolution + official-site candidates. `--download N` still affects only YouTube per-angle downloads; research candidates are leads unless explicitly downloaded. |
| `--entity NAME` / `--as-entity NAME` | — | With `--research`: force Wikipedia/Wikidata resolution for `NAME` instead of the subject phrase (even on event/generic subjects). |
| `--probe-probable-official` | off | With `--research`: strictly probe only subject-relevant seed URLs/links on Wikipedia-external-link probable-official domains; candidates remain `official: false`. Skipped probable-official sites are reported either way. |
| `--allow-probable-official-downloads` | off | With `--probe-probable-official`: allow subject-relevant media from probed probable-official institutional (.gov/.edu/.mil/.int, e.g. NASA `.mov`) hosts into `download_candidates`; `official` stays `false` and `download_provenance` records host/opt-in/not-confirmed note. Non-institutional hosts remain leads. |
| `--download-research N` | `0` | Download up to N `auto_download` research candidates (confirmed official-site evidence + subject/relevance match); requires `--research`. Default 0 keeps research downloads opt-in. |
| `--kind` | `all` | Open-source media kind: `video`, `image` or `all`. |
| `--sources LIST` | `all` keyless | Comma list from `youtube,wikimedia,openverse,archive,nasa`, optional `stock,pexels,pixabay,unsplash`, or `all`. Aliases: `yt`, `commons`, `ia`, `internetarchive`. Configured stock keys are added automatically to default `all`; unconfigured requested stock is reported with the needed env var. |
| `--per-angle N` / `--open-limit N` | `3` / `5` | YouTube candidates per angle / candidates per open source. |
| `--download N` / `--download-open N` | off | Download up to N YouTube candidates per angle / up to N usable open-source results (open-licence tier only by default, better quality first; explicit downloads remain allowed for any licence signal). Downloads never trigger research media; the split is reported in Markdown and JSON (`download_summary`). Limit skips/errors report duration/size and suggest raising the cap or using `--section START-END`. |
| `--allow-conditional` | off | With `--download-open`, also allow conditional/unknown-licence open results (e.g. CC-BY-NC/ND) as auto-download picks; open-tier candidates are still tried first and budget exhaustion never silently falls through. |
| `--download-commentary` | off | With `--download`, allow commentary/OSINT/analysis sources for event/news queries when no verified news agency/archive/official channel is selected. By default event/news auto-download requires an authentic source and skips commentary; explicit `sa.py download URL` is always allowed. |
| `--max-duration SECONDS` | `1800` | Skip candidates longer than this when downloading; `0` = no limit. `find` uses 1800 as an auto-download guardrail while `download` defaults to 0 for explicit URLs; skipped candidates report their duration and suggest raising the cap or using `--section START-END` on the chosen URL. |
| `--max-height N` / `--max-mb N` | `1080` / `0` | Height cap for yt-dlp / per-file size cap in MB across download paths (`0` = unlimited); same defaults on `find` and `download`. |
| `--total-mb N` | `500` | Total projected/actual byte budget across `find` auto-downloads (YouTube, open and research picks): sizes are projected before fetching from declared bytes, metadata bitrate/duration or a height-based estimate, and over-budget candidates are skipped with `projected_bytes` and a clear reason in `budget.skips`/`download_skips`; `0` = unlimited. Explicit `sa.py download` stays unlimited by default. |
| `--min-confidence X` | `auto` (`0.60` entity/news/sport, `0.42` generic/b-roll) | Auto-download confidence floor (0–1): lower-confidence finalists stay listed with skip reasons but are not auto-fetched. When omitted, generic/b-roll requests use `0.42` and entity/news/sport requests use `0.60`; an explicit value overrides, `0` disables. |
| `--min-height P\|auto` | `auto` | Source-height gate for `--download` (YouTube) and `--download-open` (open results): known heights below the floor stay listed but are skipped with a remedy hint (`use --min-height 480 (or 720) for archive footage`); unknown/resolution-probe-failed heights pass with a note. `auto` uses 1080px for modern entity/news/product requests and 480px for historical/archive requests (years <= 1995, archive/footage terms, archive-institution sources such as LOC/NASA/British Pathé, or `--archive`) and archive-source candidates. Explicit `P` overrides; `0` disables. Finalist YouTube resolution comes from a bounded metadata-only `yt-dlp --skip-download --dump-json` probe (cached per video id). If every high-confidence candidate is skipped only on resolution, auto mode selects the best verified/archive candidate as a recorded fallback or reports the remedy; low-value title/channel flags (commentary, explainer, reaction, infographic, static-card, blurred, end-card) still skip; a misleading resolution title overclaim is penalised/demoted and blocks auto-download only when egregious (e.g. a 4K claim at <=720p) or already below `--min-height`, while a 4K-titled 1080p clip remains eligible. Generic/b-roll resolution skips do not suggest an archive-footage gate. Explicit `sa.py download URL` remains allowed. |
| `--archive` | off | Treat the request as historical/archive footage: `--min-height auto` resolves to 480px and open ranking prefers original archival sources over Archive reuploads. Auto detection already covers years <= 1995, archive/newsreel/historical wording and archive institutions (Library of Congress, NASA, British Pathé, NARA, Prelinger). |
| `--dry-run` | off | Plan `find` auto-download selections with projected sizes, pick reasons and skip reasons without downloading media or writing manifests/files; JSON adds `dry_run`, `plan`, `projected_total_bytes`/`projected_total_mb` and `budget`. |
| `--project-name TEXT` | subject | Top-level `project` in `sources.json`; an existing manifest project is kept unless set here. |
| `--transcode h264` | off | Re-encode non-H.264/AAC downloads with ffmpeg + ffprobe. |
| `--no-contact-sheet` | off (sheets generated when ffmpeg/ffprobe exist) | Skip automatic post-download real-frame contact sheets/pixel checks; use `sa.py preview` later for selected files. |
| `--out DIR` | `footage/<subject-slug>` when downloading | Output folder. |
| `--no-install` | off | Do not auto-install `yt-dlp`. |

### `download URL [URL ...]` — direct media, yt-dlp sites, embedded players, optional render

| Flag | Default | What it does |
|---|---|---|
| `--out DIR` | `downloads` | Output folder. |
| `--embedded` | off | Skip page-level yt-dlp; parse page HTML for embedded media. |
| `--render` / `--render-backend NAME` | off / `auto` | Optional browser render for JS-only public pages; backend `auto`, `playwright` or `obscura` (user-installed; never auto-installed; no stealth/bypass). |
| `--section START-END` | — | Download only a time range, e.g. `00:04:25-00:04:43` or `265-283`. Native partial engines fetch only needed HTTP byte ranges/segments for progressive MP4/MOV, HLS VOD and static DASH SegmentTemplate; other formats use yt-dlp + ffmpeg. Exact cuts/HLS remux/DASH mux use ffmpeg; without it MP4/HLS keep keyframe/segment-aligned clips (see [download-reliability.md](skills/source-anything/references/download-reliability.md)). |
| `--source-page URL` | — | Provenance page URL for an explicit direct asset (e.g. the article/page where a CDN file was found). Records `origin_page`/`page_title`, fetches page title/licence evidence, and merges page-level signals as secondary without overwriting platform/media primary signals. Wikimedia Commons `upload.wikimedia.org` downloads and Commons `File:` pages also get Commons `File:` page provenance and extmetadata rights evidence automatically. Explicit downloads remain allowed for any licence signal. |
| `--angle TEXT` / `--shot TEXT` | — | Optional labels recorded on each downloaded entry (`angle` = shot type, `shot` = free-form label) and shown in `CREDITS.md`. |
| `--project-name TEXT` | first item's title | Top-level `project` in `sources.json`; an existing manifest project is kept unless set here. |
| `--max-height N` | `1080` | Height cap for yt-dlp (same default as `find`). |
| `--max-mb N` | `0` (unlimited) | File-size cap across direct and yt-dlp paths; partial/oversized files are removed (same default as `find`). |
| `--max-duration SECONDS` | `0` (off) | Reject longer videos and remove the file; with `--section` the clip length is checked. Explicit URLs default to `0` (no limit) while `find` auto-downloads default to `1800`; pass `0` or a value to either command to align them. |
| `--transcode h264` | off | Re-encode non-editor-ready video after download (needs ffmpeg + ffprobe). |
| `--no-contact-sheet` | off (sheets generated when ffmpeg/ffprobe exist) | Skip automatic post-download real-frame contact sheets/pixel checks; explicit downloads are still never blocked by missing visual evidence. |
| `--limit N` | `1` | Embedded/render candidates to pull (`--embedded` or `--render`). |
| `--no-install` | off | Do not auto-install `yt-dlp`. |

### `discover QUERY [--url URL ...]` — search/crawl the open web for media

Turns your agent's web-search result URLs (`--url`, `--url-file`) or a configured provider's query-expanded results into ranked media candidates. Fetches a bounded set of HTML pages, RSS/Atom feeds and XML sitemaps with robots.txt respected and per-host delay, extracts embedded/direct media (Open Graph/Twitter meta, JSON-LD `VideoObject`, `<video>/<source>`, HLS `.m3u8`/DASH `.mpd`, JWPlayer/video.js/Brightcove configs, YouTube/Vimeo iframes, oEmbed discovery, feed enclosures, video sitemaps `content_loc`/`player_loc`, relevant image links), dedupes/merges and ranks candidates. Page-level topic gating rejects unrelated pages (title/description/body must match query subject terms), link following requires subject-term overlap in anchor/URL (homepages, taxonomy/nav links and boilerplate filtered), images need their own URL/alt subject hit, and video/player candidates rank above images. `--kind video` (alias `--media video`) filters to videos/iframes/streams. Feeds and sitemaps use separate endpoint budgets (they do not consume the `--max-pages` HTML budget), and direct/stream candidates are validated with bounded HEAD then tiny Range GET probes (non-media/HTTP-error results move to `skipped` with validation evidence). Archive `/details/` pages are crawled rather than treated as direct files, `/embed/` becomes an iframe lead, `/images/cc/` and badge UI assets are filtered, and Archive derivative URL variants are merged with `variants`/`also_found_on`. Direct/stream candidates get bounded HEAD/Range validation; iframe/player/embed candidates get bounded GET availability probes (401/403/202 bounces, Cloudflare/challenge or login pages are recorded as `availability` + `validation`, kept as leads with `downloadable: false`, never bypassed), reachable self-hosted `/embed/` pages are inspected once for nested media, and accessed iframe/player candidates rank below validated direct/stream media. Feed/sitemap links declared by a page are fetched independently of `--depth` within their separate endpoint budgets. It lists URLs only unless `--preview N`/`--download N` handoff is requested; pass them to `preview`/`download`.

| Flag | Default | What it does |
|---|---|---|
| `QUERY ...` | — | Subject/query for provider search expansion and relevance ranking; optional with explicit seeds. |
| `--url URL` | — | Seed page/media URL (repeatable), e.g. from your agent's web search. |
| `--url-file PATH` | — | File of URLs, pasted search text, Markdown links or JSON search results (`-` reads stdin; repeatable). |
| `--limit N` | `15` | Max web-search results collected (`1-50`). |
| `--queries N` | `3` | Expanded provider queries (`1-4`). |
| `--kind KIND` / `--media KIND` | `all` | Only return candidates of this media kind: `all`, `video` (direct video, HLS/DASH streams, iframes/players), `image` or `audio`. |
| `--site DOMAIN` | — | Provider query recipe: append `site:DOMAIN` to expanded queries (repeatable; rotates across variants). |
| `--filetype EXT` | — | Provider query recipe: append `filetype:EXT` (`OR`-ed list; repeatable/comma-separated, e.g. `mp4,webm,mov`). |
| `--after DATE` / `--before DATE` | — | Provider query recipes: append `after:`/`before:` date operators (provider-dependent; e.g. `2020-01-01`). |
| `--lang CODE` | — | Provider query recipe: append `lang:CODE` (e.g. `fr`; provider-dependent). |
| `--aggressive` | off | Explicit opt-in HTML search fallback when no provider is configured (best-effort public search-result HTML; search-engine terms are the user's responsibility; still never bypasses challenges/logins; default stays provider/URL-only and robots/403-respecting). |
| `--max-pages N` | `15` | Max HTML pages fetched (`1-40`); feeds and sitemaps have separate small endpoint budgets (8 feeds / 5 sitemaps) and direct/stream candidates are probed (up to 30 bounded validations). |
| `--depth N` | `1` | Follow relevant links from seeds up to N hops (`0-2`). |
| `--same-site` | off | Follow only same-site pages; strongly relevant cross-site pages are eligible by default. |
| `--render` / `--render-backend NAME` | off / `auto` | Render JS-only pages with an optional user-installed Playwright or Obscura backend. |
| `--no-provider` | off | Ignore configured provider; crawl only supplied URLs. |
| `--preview N` | `0` | One-command handoff: after discovery, extract real-frame contact sheets for the top N eligible validated video/stream candidates (`0-10`; `handoff.previews`). Default `0` = discovery only. |
| `--download N` | `0` | One-command handoff: download the top N eligible validated video/stream candidates through `download_any` into `<out>/downloads` with manifest/credits and visual evidence when available (`0-10`; `handoff.downloads`). Default `0` = discovery only. |
| `--out DIR` | `discover-out` (when handing off) | Handoff output root: previews go to `<DIR>/previews`, downloads to `<DIR>/downloads` (ignored for discovery-only runs). |
| `--timeout SECONDS` / `--delay SECONDS` | `15` / `0.25` | Per-request timeout and minimum delay between same-host requests (`0` disables delay). |
| `--json` | off | Emit machine-readable JSON (provider summary, seeds, pages, ranked candidates, errors, skipped, stats, limits, and `handoff` when `--preview`/`--download` is set). |

Provider setup (`SOURCE_ANYTHING_SEARXNG_URL`, Brave/Tavily keys, Google CSE key+cx, Bing key, Mojeek key, Marginalia key/URL, Common Crawl index, GDELT opt-in, and `SOURCE_ANYTHING_SEARCH_PROVIDER`; exact env names are in `discover --help` and the provider-error message) and full crawl/extraction/query-recipe details are in [open-web.md](skills/source-anything/references/open-web.md). Run `sa.py doctor --check-search` to list configured/unconfigured providers without printing secrets. Default `discover` does not scrape search-engine HTML: without a provider, supplied URLs, or explicit `--aggressive`, it gives guidance and exits 2.

### `preview TARGET [TARGET ...]` — real frames, contact sheets and pixel checks

Extracts real decoded frames with ffmpeg/ffprobe from local files, direct media URLs or yt-dlp-supported video URLs, writes timestamped JPEGs plus a contact-sheet grid under `<out>/previews/<slug>-<hash>/`, probes decoded dimensions/duration/codecs and measures objective pixel properties (dark/black frames, very low detail, near-static/freeze, letterbox/pillarbox bars). Every extracted frame also gets per-frame detail/entropy/Laplacian/signature metrics: near-duplicate frames (signature distance ≤10) and severe blank/dark frames are dropped from the sheet (with `dropped_frames` evidence), remaining low-information frames warn, and similar kept pairs are reported in `same_shot_pairs`/warnings. JSON/Markdown include frame timestamps, metrics, `sheet_sha256`, decoded `media` and `mechanical` warnings. URL targets download up to six short best-available ≤480p preview segments spread from 10% to 90% of the range (~1.6 s each); each segment samples three candidate frames locally and keeps the best detail/entropy frame, so the sheet has one frame per surviving segment. A transiently failed segment is retried once at a shifted offset, failures are listed in `segment_errors` (plus legacy `preview_segment_errors`), and `segment_frame_selection` records candidate counts/selected metrics. Same-shot warnings skip distant low-information pairs. When segments fail or are unavailable (or with `--thumbnail-only`), the uploader thumbnail is saved to a separate `...-thumbnail-<hash>` preview folder and clearly marked `thumbnail_only` — uploader artwork is **not** video frames; when unavailable (or with `--thumbnail-only`) it fetches the uploader thumbnail into a separate `...-thumbnail-<hash>` preview folder and clearly marks the evidence `thumbnail_only` — uploader artwork is **not** video frames. A local file inside a folder with `sources.json` is attached to its manifest entry automatically. Flags: `--out DIR` (default `previews`), `--samples N` (1–12, default 6), `--columns N` (1–4, default 3), `--frame-width PX` (160–960, default 320), `--start SECONDS`, `--end SECONDS`, `--thumbnail-only`, `--no-install`, `--json`. The agent/person must open and inspect the contact sheet: the CLI has no semantic vision model.

### `review OUT_OR_FILE` — record the visual verdict

Records the result of inspecting a downloaded asset's contact sheet in `sources.json` and `CREDITS.md`: `pass`, `reject` or `uncertain`. Requires existing `visual` evidence (automatic post-download sheet or `sa.py preview`), resolves a media file or output folder, verifies the contact-sheet SHA-256 so a verdict cannot be attached to changed frames, requires `--matches` describing what the frames actually show for `pass`, refuses `pass` on `thumbnail_only` uploader artwork, and requires `--issues` or `--notes` for reject/uncertain. On `pass`, `needs_visual_review` becomes false; on reject/uncertain it stays true. Flags: `--file FILE` (needed when the folder has multiple assets), `--verdict pass|reject|uncertain`, `--matches TEXT` (what frames actually show; required for pass), `--issues TEXT`, `--notes TEXT`, `--reviewer NAME` (default `agent`), `--json`.

### `inspect`, `doctor`, `scout.py`

| Command | Flags | What it does |
|---|---|---|
| `inspect URL [URL ...]` | `--render`, `--render-backend NAME`, `--json` | Lists embedded/direct candidates and structured licence signals without downloading; `--render` uses an optional browser backend for JS-only pages. |
| `doctor` | `--install`, `--check-stock`, `--check-search`, `--json` | Shows Python, cache dir, `yt-dlp`, `ffmpeg`/`ffprobe`; `--install` fetches `yt-dlp` into the cache. `--check-stock` shows configured/missing Pexels/Pixabay/Unsplash keys (environment or project `.env`, values never printed) and the keyless lane-3 stock prompt. `--check-search` lists configured/unconfigured optional open-web search providers (SearXNG, Brave, Tavily, Google CSE, Bing, Mojeek, Marginalia, Common Crawl, GDELT, aggressive fallback) with exact env-var names and active selection; secret values are never printed. |
| `scout.py [QUERY ...]` | `--query TEXT`, `--queries A\|B\|C`, `--lang` / `--expand-langs`, `--license-type`, `--kind`, `--source` / `--sources`, `--limit`, `--timeout`, `--json` | Keyless open-source search: Wikimedia Commons, Openverse (images only), Internet Archive, NASA, plus optional key-gated `stock`/`pexels`/`pixabay`/`unsplash`. Enriched licence/resolution/quality evidence, dedupe, licence-aware ranking, optional Wikipedia-langlink translations, Openverse licence filter, bounded retries and a `stock` guidance/prompt block. See [open-search.md](skills/source-anything/references/open-search.md). |

## How it works

- **Search the open web.** `discover.py` + `sa.py discover` is the wide-net lane for obscure media beyond fixed APIs: agent-native web-search results (or optional SearXNG/Brave/Tavily/Google CSE/Bing/Mojeek/Marginalia/Common Crawl/GDELT query expansion, with site/filetype/date/language recipes) feed a bounded, robots-respecting crawl of pages, feeds and sitemaps, which extracts embedded/direct media (JSON-LD `VideoObject`, `<video>/<source>`, HLS/DASH, player configs, oEmbed, feeds, video sitemaps), applies page/link/image topic gating, filters noise and ranks video/player candidates above images. By default it never scrapes search-engine HTML, bypasses logins/challenges/robots, or crawls social profile pages; an explicit `--aggressive` opt-in enables best-effort public search-result HTML fallback when no provider is configured (terms risk is the user's). Host-agent search supplies the breadth and `discover` supplies the extraction/ranking. Direct/stream candidates are validated with bounded HEAD/Range probes and iframe/player candidates with bounded GET availability probes (login/challenge/403/202 bounces become non-downloadable leads, never bypassed; reachable self-hosted `/embed/` pages can yield nested media), validated direct/stream media rank above unvalidated/blocked iframes, UI badge paths and boilerplate pages are filtered, feeds/sitemaps have separate budgets (explicit feed/sitemap links are also fetched at `--depth 0`) and Archive URL forms are normalised (details page vs embed lead vs merged `/download/` variants). `--preview N`/`--download N` hand off the top validated candidates in the same command. Details: [open-web.md](skills/source-anything/references/open-web.md).
- **Research first.** `research.py` resolves named entities via Wikipedia/Wikidata (aliases, official website P856, YouTube channel, social handles, plus a YouTube channel fallback from Wikipedia external links when P2397 is missing), skips entity resolution/site probing for vague news-event and generic/b-roll requests while still resolving historical/named events with near-exact event-type titles, requires corroborated matches, then probes official sites for press/media pages, sitemaps and feeds. Fallback domains need an entity-name link in the domain or URL and are blocklisted for archives, news aggregators, government labs and unrelated institutions; skipped probable-official sites are reported with reason/count, and `--probe-probable-official` prioritises entity-specific seed URLs, requires subject terms in link text/URL (not just a seed page header/domain), and drops 404/410 seed candidates. It respects robots.txt, caps requests/pages/bytes, short-circuits blocked/TLS-broken/oversized probes, groups repeated probe errors with one prefix, and never bypasses blocks. Research media is harvested only from subject-relevant pages, keeps page-title/origin evidence, and auto-downloads only with confirmed official evidence plus a relevance match; `--allow-probable-official-downloads` explicitly opts in subject-relevant media from probed probable-official institutional hosts while keeping `official: false` and provenance. Multi-download planning prioritises media over page/gallery leads, resolves page candidates to embedded direct/stream media (skipping unresolved pages and deduping media already listed), and probes HTTP `Content-Length`/`Content-Range` so `--total-mb`/`--dry-run` can project and pre-skip sizes where headers allow. The directory in `sources.md` remains a seed list for sources that are hard to discover automatically.
- **Search wide.** `find` queries YouTube, Wikimedia Commons, Openverse, Internet Archive, NASA, optional key-gated stock providers and (with `--research`) discovered official pages. Open queries support variants, multilingual stopwords, langlink expansion, title-first Archive search, identifier/title dedupe, licence/quality-aware ranking (known open licences and better resolution/duration first) and partial-error reporting. Keyless automated coverage is lanes 2 and 4; without stock keys the CLI prints a lane-3 stock-search prompt with citation/licence caveats. Failures are reported, not hidden.
- **Verify evidence.** `verify.py` classifies a request as entity, event/news or generic footage; event/issue/month terms become soft signals while explicit `--words` constraints stay hard. It parses aliases/demonyms, years/seasons, model numbers, matchups, exclusions, sport code, angle (including event synonyms and agency angle softening) and duration expectations, then scores each candidate with confidence + human-readable signals (verified news agencies/official channels, archive/institution prior across domains, product/tech brand channels, resolution and low-value title/channel/kids flags). Wrong-entity/season/sport/gender mismatches cap confidence at 0.60; candidates are never hidden. Finalist metadata is probed metadata-only (`--skip-download`: resolution, categories, tags, channel, uploader_id, description, verified flag) and reported with a reason; candidates are classified as news/agency, archive/institution, kids/edutainment/animation, commentary/OSINT/analysis, stock or other. Event/news auto-download requires an authentic source (known agency/archive/official channel) and skips commentary with a clear reason unless `--download-commentary` overrides it; kids/edutainment is demoted/blocked for factual/history queries. `--deep` reads chapters/public captions (metadata/subtitles only) for finalists, ignores generic chapter labels, and keeps missing/unavailable deep evidence neutral. **Metadata is evidence, not visual verification.**
- **Visual verification (real frames).** `sa.py preview` and every successful `find --download`/`download` (default; disable with `--no-contact-sheet`) extract real decoded frames + a timestamped contact-sheet grid and record `visual` evidence in `sources.json`, `CREDITS.md` and JSON/Markdown output. `visual.py` also runs mechanical checks on real pixels: mostly dark/black frames, very low detail (possible blank/blurred card), near-static sequence, letterbox/pillarbox bars, plus decoded width/height/duration/codecs. Per-frame detail/entropy/Laplacian/signature metrics drop near-duplicates (≤10 signature distance) and severe blank frames, warn on low-information kept frames, and warn on similar/same-shot pairs (`same_shot_pairs`, suppressing distant low-information pairs). URL previews sample up to six best-available ≤480p preview segments spread from 10% to 90%, extract three candidate frames per segment, keep the best detail/entropy frame per segment, retry a failed segment once at a shifted offset, and report failures in `segment_errors`; thumbnail fallback uses its own preview folder and marks `thumbnail_only` with a warning (uploader artwork, not frame verification). Open the contact sheet with your image/vision tool, check identity/kit/year/watermark/crop/odd frames, and record the verdict with `sa.py review` (`pass`/`reject`/`uncertain`); a `pass` requires `--matches` describing what the frames show and is refused for `thumbnail_only` uploader artwork; the review stores the sheet SHA-256, and `sources.json`/`CREDITS.md` show pending vs reviewed status. The CLI has no built-in semantic vision model and does not analyse audio: the visual judgement about who/what is in the frames is made by the agent or person viewing the sheet.
- **Download reliably.** Static HTML extraction handles Open Graph/Twitter, JSON-LD, `<video>/<source>`, JWPlayer, video.js, Brightcove, lazy attributes and inline configs. `--render` is optional. Direct downloads use pure Python with Range resume/retries, a descriptive policy-compliant User-Agent (`SOURCE_ANYTHING_CONTACT`/`SOURCE_ANYTHING_WEB_UA`), bounded `Retry-After` waits with jitter, and clean rate-limit errors. With `--section`, native partial engines (`partial.py`) preflight HTTP Range and fetch only the MP4 sample ranges, HLS segments or DASH SegmentTemplate segments covering the requested interval, then rebuild/remux the clip; `section_bytes_transferred`, `section_requests`, `section_engine`, `section_aligned_start/end`, `section_exact` and `section_keyframe_aligned` are recorded. yt-dlp + ffmpeg remain the fallback for other formats and for unsupported containers. yt-dlp prefers H.264/AAC with ffmpeg and records actual codecs; transient 403/5xx/network failures get one bounded retry before falling through. Every successful file is immediately merged into `sources.json` and `CREDITS.md` with readable titles/origin provenance; generated filenames normalize fullwidth/awkward punctuation (`：`, `｜`, etc.) and avoid overwriting existing files. All paths enforce size caps and clean partials; `find` auto-download runs (when any `--download`/`--download-open`/`--download-research` count is > 0) remove stale `.part`/`.ytdl` artifacts recursively at the start (bounded depth 4/5000 files; not on `--dry-run`, not on download-less planning runs), installs SIGINT/SIGTERM handlers, cleans active partials on interrupt and records removed active/relative partial names in `partial_files_cleaned`, and writes incremental `find-state.json`/`download-state.json` (completed files stay in the manifest). Errors are concise one-line summaries by default (set `SOURCE_ANYTHING_VERBOSE=1` for raw diagnostics); login/sign-in/challenge URLs are skipped and reported, never followed, and repeated research page errors are grouped so install guidance appears once.
- **Record carefully.** Structured licence signals record SPDX-like IDs where unambiguous, plus scope (media-level/page-level/platform-metadata/unknown), confidence, source and reason. Page-level links never become primary evidence for an embedded player video. Signals are not clearance; the user decides.

The agent-facing workflow is in [SKILL.md](skills/source-anything/SKILL.md), backed by [open-web.md](skills/source-anything/references/open-web.md), [research-playbook.md](skills/source-anything/references/research-playbook.md), [verification.md](skills/source-anything/references/verification.md), [open-search.md](skills/source-anything/references/open-search.md), [sources.md](skills/source-anything/references/sources.md), [sports.md](skills/source-anything/references/sports.md), [search-playbooks.md](skills/source-anything/references/search-playbooks.md), [download-reliability.md](skills/source-anything/references/download-reliability.md), [optional-browser.md](skills/source-anything/references/optional-browser.md) and [rights.md](skills/source-anything/references/rights.md).

## What it does not do yet

- **Open-web discovery is bounded, not a complete web index.** `discover` depends on URLs from your host agent's web search or a configured search provider (SearXNG, Brave, Tavily, Google Programmable Search, Bing, Mojeek, Marginalia, Common Crawl, GDELT; env or project `.env`), and does not scrape search-engine HTML by default (explicit `--aggressive` enables a best-effort HTML search fallback when no provider is configured; search-engine terms are the user's responsibility and challenges/logins are still not bypassed). Provider keys/quotas are not live-tested in this environment. Source Anything has no bundled web index. Crawling is capped by `--max-pages`/`--depth` (plus separate feed/sitemap endpoint budgets, bounded direct/stream validation up to 30 and player validation up to 20), respects robots.txt and host delay, stops on blocks/challenges/logins, skips social profile pages, and uses static HTML/feed/sitemap/video-sitemap/oEmbed extraction plus an optional user-installed renderer for JS-only pages. Iframe/player validation probes headers/a small HTML body and records `availability`/`validation`; blocked/login-gated/404 players stay listed as non-downloadable leads. `--aggressive` is the only search-engine HTML path (explicit opt-in) and reports anti-bot/empty pages instead of bypassing them. Page/link/image topic gating, link relevance and boilerplate/UI filters are heuristic and can reject an unusual valid page or miss a niche term; supply more queries/URLs and inspect pages/candidates yourself. Discovery validates content type, not identity, quality or licence.
- **Verification combines metadata heuristics with real-frame evidence, but semantic judgement is not automated.** Confidence/signals, content-type classification and `--deep` use titles, channels, descriptions, durations, format metadata, chapters and English captions; those tables are hand-tuned and can miss niche or non-English cases. Frame evidence (`preview`/auto contact sheets/`review`) is real decoded pixels and mechanical warnings, but the CLI has no semantic vision model or audio analysis: identity, kit/year, subject relevance and watermark judgement require the agent or person to open the contact sheet and record a verdict. URL previews sample low-resolution preview segments; when frame sampling fails it falls back to `thumbnail_only` (uploader artwork, clearly warned) rather than claiming frame evidence. Without ffmpeg/ffprobe, downloads record `visual.evidence_type: unavailable` and no frames are extracted. Mechanical checks and per-frame detail/entropy/Laplacian/signature heuristics (near-duplicate threshold 10, same-shot warning ≤18) can flag duplicate/blank/low-information/static/letterboxed frames and may drop a frame that is merely dark or similar to another, but cannot prove a clip is the right shot or good-looking. Preview segments sample three candidate frames and keep the best detail/entropy one; segments can still fail after one shifted-offset retry (recorded in `segment_errors`), leaving fewer frames/segments. Previewing HLS/DASH or yt-dlp URLs and one-command handoff downloads need ffmpeg/yt-dlp; direct MP4 downloads and discovery work without them. Alias/event/agency/archive/kids/commentary patterns are approximate. Clickbait, mislabelled clips, static cards with normal titles and non-English titles can still fool metadata ranking — preview and review frames. Auto-download gates (including the event/news authentic-source requirement and `--download-commentary` override) are selection preferences, not a restriction on explicit downloads or a licence judgement.
- **Open archives remain noisy and rate-limited.** Openverse may return `429`, Wikimedia CirrusSearch can be busy (retried up to five attempts with Retry-After-aware 2/4/8/16s backoff and jitter, then bounded MediaSearch/title/category/Wikipedia-Wikidata fallbacks; fallback use or combined failure is surfaced), Archive full-text is noisy (mitigated by title-first search, fallbacks, metadata enrichment and title/proximity gates) and NASA renditions vary in size. Failures are surfaced. Known-licence ranking is a preference from declared metadata, not clearance; unknown-licence results stay visible and explicit downloads are allowed.
- **Stock lane needs optional keys or agent search.** Pexels, Pixabay and Unsplash use official APIs only when `PEXELS_API_KEY`/`PIXABAY_API_KEY`/`UNSPLASH_ACCESS_KEY` (or `UNSPLASH_API_KEY`) are set in the environment or a project `.env` (environment values win; `.env` is in `.gitignore`); there is no keyless stock-video API integrated. Mixkit/Coverr remain site-search leads through the printed prompt. Run `doctor --check-stock` to see configured/missing providers. Direct Wikimedia downloads use a descriptive UA and stop cleanly on long `Retry-After` waits rather than working around them.
- **Optional render requires a user-installed backend.** No Playwright, browser or Obscura binary is bundled or auto-installed; JS-only/MSE/DRM pages still fail cleanly without a backend, and no stealth/anti-detection or access-control bypass is supported.
- **Licence signals are not clearance.** Normalization covers Creative Commons/CC0/PDM plus standard YouTube/NASA labels; source-page rights evidence (Wikimedia Commons templates and MediaWiki extmetadata, Library of Congress rights statements, page rights statements, `--source-page` page evidence) is recorded separately from uploader/platform metadata as page-level evidence, while stock/editorial/press-kit/custom licences stay raw text. Page evidence can be incomplete or wrong; verify at source.
- **Benchmarks are early.** The eval harness ships 87 cases (including offline research-guard, licence-order, quality-filter, archive/authentic-source and confidence-gate regression cases), offline fixture checks and a 10-case live baseline (small and volatile — live results drift by day/region/rate limits). The CI matrix passes on GitHub-hosted Ubuntu 24.04, macOS and Windows with Python 3.9/3.12/3.14; CI runners lack ffmpeg/ffprobe, so ffmpeg-dependent preview/section tests skip (Windows also skips 54 POSIX-shebang fake-tool tests).
- **Downloads still depend on third parties.** yt-dlp formats/403s change over time; H.264 preference can pick a lower resolution than VP9/AV1 when only low-res H.264 exists (`--transcode h264` helps); without ffmpeg there is no merge/codec check or exact re-encode (native partial returns keyframe/segment-aligned MP4/HLS clips); occasional YouTube 403s are normal and reported.
- **Partial sections are container- and protocol-specific.** Native engines cover progressive non-fragmented MP4/MOV (HTTP Range + sample tables), unencrypted HLS VOD playlists (TS/fMP4, BYTERANGE, master variant choice) and static single-Period DASH SegmentTemplate MPDs. Servers without HTTP Range, WebM/MKV/other containers, fragmented progressive MP4, HLS live/encrypted playlists, DASH dynamic/SegmentBase/SegmentList/DRM and complex multi-entry edit lists fall back to yt-dlp + ffmpeg or stop with a clear error; DRM is never bypassed. Exact cuts re-encode only the fetched clip when ffmpeg is available, otherwise the clip is keyframe/segment-aligned with pre-roll recorded.

Full list with mitigations: [docs/limitations.md](docs/limitations.md).

## Evals and CI

- `python3 -m unittest discover -s tests -v` — offline unit/integration tests (no external network; local loopback fixtures only), including open-web discovery/crawl/extraction tests.
- `python3 scripts/check_docs.py` — relative links, byte-identical DISCLAIMER copies, version alignment, SKILL frontmatter, CLI flag documentation, no-gatekeeping scan.
- `python3 scripts/run_evals.py` — offline fixture regression baseline; `--check-fixtures` runs loopback CLI checks; `--mode live` is the opt-in, metadata-only live baseline.
- `.github/workflows/ci.yml` — Ubuntu 24.04/macOS/Windows × Python 3.9/3.12/3.14; offline tests, syntax checks, docs checks, offline evals with thresholds.
- `.github/workflows/live-evals.yml` — manual/weekly live eval, no secrets, uploads reports as artifacts.

Baselines and how to add cases are in [evals/README.md](evals/README.md).

## Prior art (and how this differs)

Nothing below is a competitor to beat; most are useful and several are excellent at their slice. As of December 2026, no single project we found combines research-first source discovery for arbitrary subjects, sports playbooks, evidence-based verification, optional JS rendering, hardened downloading and structured licence signals with provenance. Licensing responsibility stays with the user.

| Project | What it does well | Where Source Anything differs |
|---|---|---|
| [vargHQ/skills — video-asset-sources](https://github.com/vargHQ/skills/blob/main/video-asset-sources/SKILL.md) | Strongest directory for stock/production assets: 97 databases tested, licence traps, tested no-key queries, B-roll, music, SFX, motion blocks, fonts, icons, LUTs, HDRIs | Organised around asset libraries, not the exact real-world subject; no research loop, league/team directory, download workflow or verification. Use together. |
| [edotheDev/claude-video-kit — footage-sourcing](https://github.com/edotheDev/claude-video-kit/blob/main/.claude/skills/footage-sourcing/SKILL.md) | Concise playbook for choosing real footage over stock, archives, official uploads and provenance; part of an editing kit | No standalone source directory, research/verification/download tooling or structured licence signals. |
| [connerkward/web-media-getter-skill](https://github.com/connerkward/web-media-getter-skill) | Zero-dependency fan-out across free image/video/GIF APIs with attribution sidecars | API-first retrieval; no press rooms, sports rights holders, research, YouTube discovery, embedded-page extraction or structured licence signals. |
| [Clypmint/clypmint-broll](https://github.com/Clypmint/clypmint-broll) | "B-roll of anything": API key, natural-language shot search, vision-checked, hosted MCP/REST/CLI | Hosted-service model with a key; Source Anything is forkable Markdown + stdlib Python with optional yt-dlp/browser backends and treats highlights, launches and sport as first-class. |
| [edigeh/broll-mcp](https://github.com/edigeh/broll-mcp) | Public-domain B-roll from Internet Archive as an MCP server with provenance | Single-source, MCP-shaped, cutting-oriented. |
| [louisedesadeleer/b-roll-finder](https://github.com/louisedesadeleer/b-roll-finder) / [matt-j-penny/free-b-roll](https://github.com/matt-j-penny/free-b-roll) | Transcript/voiceover to B-roll cuts from stock | Downstream editing workflows assuming the right stock exists. |
| [DojoCodingLabs/remotion-superpowers — find-footage](https://github.com/DojoCodingLabs/remotion-superpowers/blob/main/skills/find-footage/SKILL.md) | Pexels footage inside a Remotion studio | Optimised for Remotion + Pexels. |
| [dtsoden/stock-media-skill](https://github.com/dtsoden/stock-media-skill) | Saves web-ready Pexels/Pixabay stock | Stock-only, two sources. |
| [morluto/rea](https://github.com/morluto/rea) | The inspiration: a skill that grew into a CLI/MCP, docs, showcases and community, free and open source | REA reverse-engineers software; Source Anything sources media. We borrowed the "skill with references, tools and evals" idea, not the scope. |

## Contributing

Contributions welcome: missing leagues, clubs, federations, archives, press rooms or launch rooms (URL, best use, access, licence signal); tested research/search recipes; new eval cases; verification signals; optional render backends (non-stealth only); tests and docs fixes. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Keep `SKILL.md` lean, scripts Python-3.9+ stdlib-only (optional `yt-dlp`/`ffmpeg`/browser backends only), licence signals non-blocking, and both `DISCLAIMER.md` copies byte-identical. Before a PR run `python3 -m unittest discover -s tests -v`, `python3 scripts/check_docs.py` and `python3 scripts/run_evals.py --check-fixtures`.

## License and disclaimer

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

Source Anything is only a sourcing tool. It grants no licence to any footage, image, audio, logo or trademark it helps you find or download. You are solely responsible for determining whether any licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity and privacy rules, platform terms of service and all applicable laws when using any footage found with it. It is not legal advice, and it does not bypass DRM, paywalls or logins. Third-party footage, tools and services mentioned here are not endorsed. Read the full [DISCLAIMER.md](DISCLAIMER.md).

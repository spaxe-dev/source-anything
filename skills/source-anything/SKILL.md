---
name: source-anything
description: >-
  Proactively find, verify and download real footage, images, clips, highlights, b-roll, scene packs and reference visuals from the internet for any video or media task. Searches the open web when a subject is obscure (using the host agent's web search or optional SearXNG/Brave/Tavily, then a bounded crawl/media extractor), researches official sources, and searches YouTube and open archives. Use when an edit needs a real subject, person, place, product, launch, event, team or sport (F1, cricket, football/soccer or American football, rugby, basketball, and more), or when the user asks where to find, fetch or verify footage. Routes through official, open, stock, platform and licensed sources, records evidence-based confidence, extracted-frame visual evidence, structured licence signals and provenance. Downloads selected moments; the user decides licensing.
license: Apache-2.0
compatibility: >-
  Works with any agent that reads SKILL.md; an agent with web search/browser tools can cover the open web and pass result URLs to `sa.py discover`. Bundled scripts need Python 3.9+, the standard library and network access. sa.py can auto-provision the official yt-dlp binary (SHA-256 verified) into a user cache; optional ffmpeg/ffprobe enable merged 1080p downloads, exact/remuxed section cuts, codec checks, transcoding and real-frame previews/contact sheets (without them URL previews fall back to an uploader thumbnail with a warning; native partial MP4/HLS sections work without ffmpeg in keyframe/segment-aligned mode). JavaScript-only pages optionally use --render with a user-installed Playwright or Obscura backend; neither is required for normal use. No API keys, MCP or hosted service required.
metadata:
  version: "0.3.0"
  sources_checked: "2026-12-21"
---

# Source Anything

Find, verify and fetch the right real footage for any beat, from any corner of the internet, and keep a receipt of what it is and where it came from. This is a proactive, research-first sourcing workflow: research → search → verify → download → record. No API keys or hosted service required; no browser is used unless you explicitly ask for one.

**Source Anything is only a sourcing tool.** It grants no licence to any footage, image, audio, logo or trademark. The user is solely responsible for determining whether a licence or permission is needed, obtaining it, and complying with copyright, trademark, personality/publicity/privacy rules, platform terms of service and all applicable laws when using anything it finds. Not legal advice. It does not bypass DRM, paywalls or logins. Full statement: [DISCLAIMER.md](DISCLAIMER.md) (also at the repo root).

Resolve paths below relative to the folder containing this `SKILL.md`, so `scripts/sa.py` means `<skill folder>/scripts/sa.py`. From a repo root checkout, prefix it as `skills/source-anything/scripts/sa.py`.

## Rules that never bend

1. **Real first, specific first.** Prefer the actual subject — the real team, race, product, person, place or event — over generic stock. A clip that only "sort of" fits is a failed shot.
2. **Open-web first, then route and research.** `sources.md` and the fixed APIs are a start, not a ceiling — obscure media often lives on an unlisted museum page, old blog, forum or personal archive. For obscure subjects, use your own web search/browser with query fan-out (exact names, synonyms, era, local language, `site:`, `filetype:`, archive/restoration/raw/newsreel terms), save result URLs and run `sa.py discover --url-file results.txt --query "..." --json`; if a search provider is configured, `sa.py discover "query"` does provider fan-out itself. Then run `sa.py research` / `find --research` to resolve named entities and probe official sites, feeds, sitemaps and press pages. Do not start on YouTube for something the subject's own press room publishes.
3. **Licensing is the user's call.** Record licence signals, scope and confidence; never present an asset as cleared, and never refuse or block a search or download because a licence signal is unclear. Tier C means flagged, not forbidden.
4. **Be proactive.** When the user asks for footage, fetch it: `sa.py find ... --download N` or `sa.py download`. Do not stop at "here is a link, licensing is unclear".
5. **Verify before you trust a ranking — visually.** Use `confidence`/`signals`, `--deep` transcript/chapter evidence and `--words` constraints, then check the source page **and actual frames**. Generate a real-frame contact sheet with `sa.py preview URL` (or open the automatic post-download sheet), actually view the JPEG with your image/vision tool, and check identity, kit/year, watermark/caption, bars/crop and odd frames. Record the verdict with `sa.py review` (`pass` requires `--matches` describing what the frames show; `reject`/`uncertain` need `--issues` or `--notes`). Metadata or a thumbnail URL alone is not visual verification. Low confidence is a warning to look, not a reason to hide a candidate.
6. **No bypassing access controls.** Stop at DRM, paywalls, logins, bot challenges and rate limits. Never use stealth/anti-detection modes, cookie extraction, modified clients or workarounds. Use the next source.
7. **Two strikes per source, then move.** Two queries or two failed attempts with no fit means switch lane or source.
8. **Receipts or it didn't happen.** `sa.py` writes `sources.json` and regenerates `CREDITS.md` on every download. Keep them with the footage and fill in shot, beat and timecode details before hand-off.
9. **Fetch what the edit uses, preview freely.** Use `sa.py inspect`, `--deep` moments and `sa.py preview` (real sampled frames/contact sheet) to choose; download selected moments, sections or top candidates and keep their contact sheets with the provenance.
10. **Never fake a fact shot.** Do not pass off lookalikes, re-enactments, AI-generated shots or unrelated footage as the real event. Label reconstructions and generated fill.
11. **Load only the reference you need.** Keep this workflow in mind; open the specific reference the task calls for.

## 1. Turn the brief into a shot sheet

For each beat capture: subject/entity, what must be visible, era/date/venue, format (aspect ratio, duration, quality), intended use if stated, and a fallback. Resolve names to exact entities: league + season + round + venue; product + model + launch year; person + role + organisation.

Disambiguate sport codes before searching:

- **Football** can mean association football ("soccer") or gridiron/American football. Australian rules and Gaelic football are separate codes. "Football, not soccer" means association football.
- **Rugby** means rugby union or rugby league. **Hockey** means ice or field. **F1** means Formula 1.
- If the code changes the answer and the brief is genuinely ambiguous, ask one short question. Otherwise use the dominant reading and label it. Pass extra constraints explicitly: `--words "not soccer, women, 2024"`.

If intended use is unstated, do not interrogate the user: surface the strongest real footage, record licence signals, and note that clearance for commercial or broadcast use is their call.

## 2. Route each shot: the source ladder

| Lane | Use it for | Go here first | Load |
|---|---|---|---|
| **0. Open web** | Obscure subjects, unlisted archives, old blogs/museums, anything outside fixed APIs | Host agent web search/browser → `sa.py discover --url-file ...`; configured SearXNG/Brave/Tavily via `sa.py discover "query"` | `references/open-web.md` |
| **1. First-party** | Real people, teams, brands, launches, events, venues | `sa.py research` → official site, newsroom, press/media kit, sitemaps, feeds, official YouTube/social channels | `references/research-playbook.md`, `references/sources.md`, `references/sports.md` |
| **2. Open & archive** | History, places, science, government, openly licensed real footage | `sa.py find --research` and `scout.py` → Wikimedia Commons, Internet Archive, Openverse, NASA; national and museum archives | `references/open-search.md`, `references/search-playbooks.md` |
| **3. Stock or recreate** | Generic B-roll, textures, lifestyle, concepts, missing shots | Pexels, Pixabay, Mixkit, Coverr, Unsplash; otherwise design a graphic/map/chart or generate and label it | `references/sources.md` |
| **4. Platforms & community** | Highlights, fan clips, scene packs, interviews, embedded players | YouTube, Vimeo, Dailymotion, Reddit, news channels, fan wikis; `--render` only for JS-only public pages | `references/search-playbooks.md`, `references/optional-browser.md` |
| **5. Licensed** | When the user needs a cleared copy for commercial or broadcast use | League, broadcaster or team press office; SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform | `references/sports.md`, `references/rights.md` |

Run lanes 1, 2 and 4 in parallel (`find --research` does this for you). Fall to lane 3 only for genuinely generic beats. Lane 5 is what to offer when the user wants certainty or a licence, not a reason to withhold lane 4 candidates.

## 3. Research, search and verify

**Open-web discovery is the wide-net lane.** Use your native web search tool with several query variants (exact phrase, misspellings/old names, local language, era/date, media terms like `footage`, `raw`, `unedited`, `archive`, `newsreel`, `restoration`, `b-roll`, `press kit`, plus `site:`, `filetype:mp4|webm|mov`, `intitle:` where your search tool supports them). Save the URLs, Markdown links, pasted answer or JSON search output to a file and run `sa.py discover --url-file results.txt --query "subject" --depth 1 --max-pages 15 --json`. `discover` fetches those pages/feeds/sitemaps (robots.txt respected), extracts embedded/direct media, player iframes, feed enclosures and relevant image links, validates direct/stream candidates with bounded HEAD/Range probes, filters boilerplate/UI badge assets, dedupes Archive URL variants, gives feeds/sitemaps their own endpoint budgets, and ranks candidates; use `--render` only when a JS-only page needs a user-installed browser backend. If the environment sets `SOURCE_ANYTHING_SEARXNG_URL`, `SOURCE_ANYTHING_BRAVE_API_KEY`/`BRAVE_API_KEY` or `SOURCE_ANYTHING_TAVILY_API_KEY`/`TAVILY_API_KEY` (or the same names in a project `.env`), `sa.py discover "subject"` runs expanded queries itself. Without either a host search result file or a provider, `discover` exits with guidance rather than scanning search-engine HTML. Feed discovered candidate URLs to `inspect`/`preview`/`download`.

**Research first when the subject is not in the directory.** `sa.py research` resolves named entities via Wikipedia/Wikidata (aliases, official website, YouTube channel, social handles — with a YouTube channel fallback from Wikipedia external links when Wikidata P2397 is missing), then probes official sites: robots.txt, homepage links, sitemaps, RSS/Atom feeds, newsroom/press/media pages and embedded media. Generic/b-roll and vague news-event requests are not resolved to bare Wikipedia entities and skip site probing; historical/named events with a clear date/entity phrase resolve only to near-exact high-coverage event/disaster/mission/film-type titles (sports clubs, organisations and unrelated people are rejected). Weak/ambiguous matches are rejected, and provider results remain leads. Use `--entity NAME` (alias `--as-entity NAME`) to force entity resolution for a supplied phrase on a vague event/generic subject. Probable-official sites (Wikipedia external links, never confirmed official) report skipped reasons/counts in `skipped_sites`; `--probe-probable-official` prioritises entity-specific seed URLs, requires subject terms in link text/URL (not just the seed page header/domain), and drops 404/410 seed candidates. `download_candidates` is a list of candidate dicts (same schema as `candidates`, filtered to `auto_download: true`). Candidates carry `auto_download`, `role` (`download_candidate`/`lead`), `relevance` and preserved page-title/origin evidence. Optional search providers (SearXNG, Brave, Tavily via env; see `references/research-playbook.md`) add leads; keyless mode works without them.

```bash
# Open web: pass URLs from your own web search or configure a provider for provider-run queries
python3 scripts/sa.py discover "obscure 1906 archive film" --url-file search-results.txt --depth 1 --max-pages 15 --json
python3 scripts/sa.py discover --url "https://museum.example.org/collection" --url "https://blog.example.net/restoration" --query "rare film" --render
python3 scripts/sa.py discover "obscure 1906 archive film" --queries 3 --limit 15 --json   # needs configured provider
python3 scripts/sa.py research "Lewis Hamilton" --limit 12
python3 scripts/sa.py research "Apollo 11" --json
python3 scripts/sa.py research "Tel Aviv protests December 2026" --entity "Tel Aviv"
python3 scripts/sa.py research "Apollo 11" --probe-probable-official
python3 scripts/sa.py find "Apollo 11" --research --research-limit 12 --download 1
python3 scripts/sa.py find "Apollo 11" --research --download-research 1
```

`discover` flags and output schema are documented in `references/open-web.md` and `sa.py discover --help`: `--url`, `--url-file`, `--limit`, `--queries`, `--max-pages`, `--depth`, `--same-site`, `--render`, `--render-backend`, `--no-provider`, `--timeout`, `--delay`, `--json`. Pass candidate URLs to `sa.py preview`/`download`.

**One-pass finder (`sa.py find`).** Searches YouTube (yt-dlp flat search, no key) and open sources in parallel, optionally adds research candidates, verifies and ranks results, and removes cross-angle duplicates:

```bash
python3 scripts/sa.py find "Lewis Hamilton" --pack motorsport --deep --research --download 2
python3 scripts/sa.py find "football" --pack football --words "not soccer, 2024" --deep
python3 scripts/sa.py find "India vs Australia 2023 World Cup final" --angles "wicket,celebration,crowd" --download 2
python3 scripts/sa.py find "rainy city street at night b-roll" --pack broll --angles "rain,neon" --deep --download 1
python3 scripts/sa.py find "Apollo 11" --sources nasa,archive --kind video --download-open 2
python3 scripts/sa.py doctor --check-stock
```

- `--pack NAME`: `generic`, `broll`, `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`; `--angles "a,b,c"` overrides; `--shots` uses `generic`. `broll` is a generic-footage pack (city street, rain, neon, night, crowd, hands, aerial, traffic, slow motion, coffee). A subject ending in `best`/`top` + `shots`/`moments`/`clips`/`highlights` is trimmed and treated as a shot search automatically.
- `--deep` inspects chapters and public captions for finalists (metadata/subtitles only) and reports matched moments; `--words TEXT` adds verification constraints without changing the search query. See `references/verification.md`.
- Angle matching handles common lemmas/synonyms (`rain` matches `rainy`/`raining`, `neon`/`neon-lit`/`neon lights`). For generic/b-roll requests (`kind: generic`, including `--pack broll`) angle terms are soft hints (small `-0.3` `angle_missing` when the subject is fully covered) instead of the strict entity penalty; explicit `--words` constraints remain hard.
- `--research` adds entity resolution and official-site candidates as leads (`auto_download` must also be true for automatic fetching). `--download N` pulls up to N YouTube candidates per angle only; `--download-open N` pulls top usable open-source results (open-licence tier only by default; `--allow-conditional` opts into conditional/unknown-licence auto-picks, and budget exhaustion is reported rather than silently falling through to NC/ND); `--download-research N` (default 0, requires `--research`) downloads up to N `auto_download` research candidates. `--entity NAME` / `--as-entity NAME` forces research resolution for a supplied phrase, and `--probe-probable-official` strictly probes subject-relevant seed URLs/links on Wikipedia-external-link probable-official domains. The download split is reported in Markdown and JSON (`download_summary`).
- Auto-download gates (`--min-confidence`, `--min-height`, `--total-mb`, `--download-commentary`): `find --download N` / `--download-open N` skips candidates below the confidence floor, below the effective source-height gate, over the projected total byte budget, carrying low-value title/channel flags (commentary/OSINT families, explainer, reaction, infographic, static card, blurred, end card, kids/edutainment for factual queries) or with egregious misleading resolution claims (title claims 4K at <=720p etc.; a 4K-titled 1920×1080 clip is penalised and noted only). The default confidence floor is intent-specific via `verify.min_confidence_for_intent`: `0.60` entity/news/sport, `0.42` generic/b-roll; explicit `--min-confidence X` overrides (`0` disables). `--min-height` defaults to `auto`: 1080px for modern requests and 480px for historical/archive requests (years <= 1995, archive/footage terms, archive-institution sources such as LOC/NASA/British Pathé, `--archive`) or archive-source candidates; explicit `P` overrides and `0` disables. Skip messages for entity/news/archive requests include `use --min-height 480 (or 720) for archive footage` (generic/b-roll skips omit that hint). When every high-confidence candidate is skipped only on resolution, auto mode selects the best verified/archive candidate as a recorded fallback or reports the remedy. For event/news queries auto-download also requires an authentic source (known news agency, archive/institution or verified official channel) and skips commentary/OSINT with a clear reason; `--download-commentary` opts back into commentary auto-download. Candidates stay listed with `quality`/`content_type`/`auto_download` reasons and skipped items appear in `download_skips`/Markdown; resolution and richer metadata are probed metadata-only for finalists (unknown resolution passes with a note). Explicit `sa.py download URL` remains allowed for any listed candidate.
- Open-source ranking orders `license_tier` (`open`/`conditional`/`unknown`) and finer subtiers (Public Domain/CC0 > CC-BY/BY-SA > other open terms > conditional > unknown), applies a low-resolution quality penalty so an SD reupload cannot outrank an HD original on a tiny relevance edge, prefers original archival sources (Wikimedia/LOC) over Archive reuploads, shows `rank_reason` and a `picked:` reason for `--download-open`, and skips candidates without usable media, below the `--min-height` gate, or outside the `open` tier unless `--allow-conditional` is passed (recorded in `download_skips`) from auto-download. Wikimedia Commons extmetadata promotes readable creators (e.g. `Prelinger Archives` from `Credit`), strips `File:` title prefixes, and can promote strong page-level evidence over a weak `open-source:wikimedia` media-level primary while keeping the old signal secondary. Explicit downloads are never refused for licence reasons. Optional stock keys: `PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY`/`UNSPLASH_API_KEY` are read from the environment and a project `.env` (existing environment values win; only these stock key names are loaded; values are never printed; `.env` is git-ignored). Run `python3 scripts/sa.py doctor --check-stock` to see configured/missing providers and the keyless stock prompt; without keys the CLI prints a ready lane-3 stock prompt and site-search URLs.
- Budget and planning: `--total-mb N` (default 500, `0` = unlimited) caps the projected bytes selected across `find` auto-downloads before fetching and records over-budget skips with `projected_bytes`; explicit `download` stays unlimited. `--dry-run` returns/renders `plan`, `projected_total_bytes`/`projected_total_mb` and `budget` without fetching media or writing files.
- Other flags: `--kind video|image|all` (default `all`), `--sources youtube,wikimedia,openverse,archive,nasa` plus optional `stock,pexels,pixabay,unsplash`, or `all`, `--per-angle N` (3), `--open-limit N` (5), `--research-limit N` (12), `--entity NAME` / `--as-entity NAME`, `--probe-probable-official`, `--download-research N` (0), `--download-commentary` (off), `--allow-conditional` (off), `--max-duration SECONDS` (1800 default auto-download guardrail for `find`; 0 = no limit; `download` defaults to 0 for explicit URLs), `--max-height N` (1080), `--max-mb N` (0 = unlimited), `--total-mb N` (500), `--min-confidence X` (auto: 0.60 entity/news/sport, 0.42 generic/b-roll; explicit overrides), `--min-height P|auto` (auto), `--archive`, `--dry-run`, `--project-name TEXT` (top-level `project` in `sources.json`, default subject; existing project kept), `--transcode h264` (optional, off), `--out DIR`, `--no-install`, `--json`. Candidates skipped by `--max-duration`, `--total-mb` or rejected by `--max-mb` are reported with duration/size/limit fields and guidance to raise the cap or use `--section START-END` on the chosen URL. An interrupted CLI `find`/`download` removes active partials, cleans stale `.part` artifacts at find start, writes incremental `<out>/find-state.json` / `download-state.json`, and prints partial JSON on SIGINT/SIGTERM; completed files remain in `sources.json`/`CREDITS.md`.

| Pack | Shot angles |
|---|---|
| `generic` | highlights, best moments, skills, celebration, interview, behind the scenes, slow motion, iconic moments |
| `broll` | city street, rain, neon, night, crowd, hands, aerial, traffic, slow motion, coffee |
| `motorsport` | onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win |
| `cricket` | batting, bowling, wicket, six, century celebration, crowd, interview, training |
| `football` | goals, skills, celebration, crowd, interview, training, press conference |
| `american-football` | touchdowns, catches, celebration, interview, draft highlights, mic'd up |
| `rugby` | tries, big hits, celebration, interview, scrum, crowd |
| `basketball` | dunks, three pointers, celebration, crossover, interview, crowd |

**Lane 1 — first-party.** Use `research-playbook.md` and the launch rooms/sport portals in `references/sources.md` and `references/sports.md`. Pull direct files or embedded press-page video with `sa.py download URL --embedded`; use `--render` only when a public page builds its player in JavaScript (see `references/optional-browser.md`).

**Lane 2 — open and archive.** `find` queries Wikimedia Commons, Openverse, Internet Archive and NASA. For aliases, filters or source-native queries use `scout.py` (multiple `--query`/`--queries`, `--lang` for Wikipedia langlink expansion, `--license-type` for Openverse):

```bash
python3 scripts/scout.py "India vs Australia 2023 World Cup final" --kind video --limit 5
python3 scripts/scout.py --queries "Copa do Mundo 2014 final|World Cup 2014 final" --kind video --json
```

Results carry `license_tier` (`open`/`conditional`/`unknown`), finer licence/resolution ranking fields, resolution/duration/size where available and a ranking reason; Public Domain/CC0 and HD originals rank ahead of SD Archive reuploads and duplicates are collapsed by media URL, Archive identifier, page URL and normalized title. Read titles, licences and authors, then open the pages before choosing. Details: `references/open-search.md`, `references/search-playbooks.md`.

**Lane 3 — stock or recreate.** Query stock in visual terms: subject + setting + shot type + light/mood. Skip stock for specific products, people, places, teams or events. Automated keyless coverage is lanes 2 and 4; the CLI's optional stock providers use official APIs only when their free keys are set in the environment or a project `.env` (`PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY`/`UNSPLASH_API_KEY`; `--sources stock,pexels,pixabay,unsplash`; check with `sa.py doctor --check-stock`). Mixkit/Coverr have no public search API: use the lane-3 stock prompt and site-search URLs printed by `scout.py`/`find` (also in the `stock` JSON block), cite each item page/creator/licence URL and check restrictions. Prefer a motion graphic, archive still, map or labelled generation over a misleading clip.

**Lane 4 — platforms.** Put exact entity + context + clip type in the query: `"<team> vs <team>" highlights <date>`, `<product> keynote <year>`, `"<title> scene pack`. Scene packs are usually fan reuploads: download if the user asked, trace each clip to its original rights holder, and record both signals. For a specific page use `inspect` then `download`.

**Lane 5 — licensed.** Name the route: league media portal, broadcaster, wire service or subscription. Do not invent a licence or imply access you do not have.

## 4. Evaluate before you fetch

- **Verification evidence:** Candidates carry `confidence` (0–1), `signals`, `quality` (expected resolution/reason, title/channel/kids flags, `content_type`, `authentic_source`, `thumbnail`, `needs_visual_review`) and `auto_download`. Intent parsing separates core subjects from soft event/date terms (news/event requests, demonyms and aliases) while explicit `--words` stay hard; product/tech queries favor official company/brand channels, event/news queries favor known news agencies/archives/official channels and skip commentary/OSINT unless `--download-commentary` is passed, and archive/institution channels get a credibility prior for historical/entity queries too. Kids/edutainment/animation sources are demoted/blocked for factual/history queries. Hard mismatches cap confidence at 0.60; candidates are never hidden. `--deep` adds substantive chapter/transcript matches (generic chapters ignored, chapter weight < transcript); missing, unavailable or non-matching deep evidence never lowers confidence. Treat metadata scores as evidence to check, not proof: titles can be clickbait or mislabelled, and **actual visual verification is separate and required**.
- **Visual evidence (real frames):** Run `sa.py preview URL_OR_FILE --out previews` for finalists, or use the contact sheet generated automatically after each download when `ffmpeg`/`ffprobe` are on PATH (disable with `--no-contact-sheet`). It extracts sampled decoded JPEG frames, builds a contact-sheet grid with timestamps, probes decoded resolution/codecs, and runs mechanical pixel checks (mostly dark/black, very low detail, near-static/freeze, letterbox/pillarbox, plus warning flags). URL previews download a few short low-resolution preview segments for actual frames; if that fails or `--thumbnail-only` is passed, it explicitly marks the evidence `thumbnail_only` (uploader artwork, not video frames). Open the contact sheet with your image viewer and judge it yourself; the CLI has no semantic vision model. Record the result with `sa.py review` (`pass` requires `--matches` describing what frames show; `reject`/`uncertain` require `--issues` or `--notes`; `pass` is refused for `thumbnail_only` artwork). Mechanical checks are objective warnings, not identity or quality approval.
- **Identity:** Check the exact team, race, product, person, venue and date in the sampled frames and description. Watch for lookalike names/numbers (Pixel 9 vs 10, Formula E vs F1), wrong season, wrong sport code or fan reuploads.
- **Shot quality:** Sharp, well framed, no watermark/burned-in handle/third-party logo/timecode in the crop, correct orientation, enough duration, usable audio. Inspect the contact sheet before trusting a thumbnail or download.
- **Technical:** `ffprobe` for codec/resolution/duration and decoded dimensions; confirm decode. Prefer H.264/AAC MP4 (`editor_ready: true`); avoid upscaling archive SD. Do not fake a fact shot.
- **Licence signal:** Note wording, owner, scope/confidence and credit conditions; record them. An unclear signal is not a reason to withhold a candidate.
- **Choice:** Return 2–3 vetted candidates per shot when the user is choosing. When fetching directly, pick the clear winner; `--download` falls through on failure.

```bash
python3 scripts/sa.py preview "https://www.youtube.com/watch?v=ID" --out previews
python3 scripts/sa.py preview footage/clip.mp4 --out footage/clip --samples 6 --columns 3 --frame-width 320
python3 scripts/sa.py preview "URL" --out previews --thumbnail-only   # poster only; flagged as not video frames
python3 scripts/sa.py review footage/clip --file clip.mp4 --verdict pass \
  --matches "raw moonwalk, Apollo 11, 1969" --notes "6 frames checked; no watermark"
ffprobe -v error -show_entries stream=codec_name,width,height,r_frame_rate,duration -of default=nw=1 path/to/file.mp4
ffmpeg -v error -i path/to/file.mp4 -f null -        # silence means it decodes cleanly
```

## 5. Licence signals (not a gate)

Signals are recorded as structured evidence: `license`, `license_url`, `license_spdx`, `license_label`, `license_display`, `license_scope` (media-level, page-level, platform-metadata, unknown), `license_confidence` (high/medium/low), `license_source`, `license_reason` and `license_signals`. Page/footer or platform metadata is not proof for an embedded player video; CC/CC0/PDM strings are normalized, everything else stays raw text with `spdx: null`. A page-level signal is never upgraded to media-level. See `references/rights.md` for normalization, scope semantics and limits.

| Signal | Looks like | What to record and tell the user |
|---|---|---|
| **A — Open** | CC0, public domain, Pexels/Pixabay/Unsplash licences, Mixkit-Free/Coverr-Free, NASA/US-government works (check exclusions) | Source, licence name/URL, credit line. |
| **B — Conditional** | CC BY (credit), CC BY-SA (share-alike), editorial-only, press-kit terms, platform embeds | Credit line, licence URL, conditions affecting intended use. |
| **C — Flagged** | © all rights reserved, league/broadcaster/match footage, film/TV/game clips, music, fan scene packs, unsupported "no copyright" claims, unknown | Owner/publisher, source, why flagged, likely licensed route. |

NC, ND and SA are not interchangeable with "free". For sport, assume C unless the rights holder says otherwise. **A C signal is information, not a refusal:** fetch what the user asked for, record the signal, and let them decide whether to use, credit, license, embed or replace it. Not legal advice; details in `references/rights.md`.

## 6. Download the moments

Use `sa.py inspect` / `sa.py download` for direct URLs, yt-dlp-supported sites and embedded pages:

```bash
python3 scripts/sa.py inspect "URL"                          # static embedded/direct candidates, no download
python3 scripts/sa.py inspect "URL" --render --json         # optional JS render (Playwright/Obscura, user-installed)
python3 scripts/sa.py download "URL" --out footage/hamilton --max-duration 600 --max-mb 250
python3 scripts/sa.py download "URL" --embedded --limit 3 --out footage/launch
python3 scripts/sa.py download "URL" --section 00:04:25-00:04:43 --max-height 1080 --out footage/hamilton
python3 scripts/sa.py download "URL" --source-page "https://example.com/article" --out footage/press
python3 scripts/sa.py download "URL" --render --render-backend obscura --out footage/js-page
python3 scripts/sa.py download "URL" --transcode h264 --out footage/editor
```

- **Pages:** `sa.py` tries `yt-dlp` first, then falls back to its hardened static extractor (Open Graph/Twitter meta, JSON-LD `VideoObject`, `<video>`/`<source>`, JWPlayer/video.js/Brightcove configs, lazy attributes, inline configs, player iframes). `--embedded` skips page-level yt-dlp. Direct media uses pure-Python `urllib` with `Referer`, a descriptive non-browser User-Agent (override `SOURCE_ANYTHING_WEB_UA`/`SOURCE_ANYTHING_UA`, contact via `SOURCE_ANYTHING_CONTACT`), bounded `Retry-After` waits plus jitter, and stops cleanly on long rate limits (never works around them); stream/iframe candidates go to `yt-dlp`. Blob/MSE players are reported as needing `--render`; Source Anything does not bypass DRM. Login/sign-in/account/challenge URLs (e.g. `accounts.google.com/ServiceLogin`) are skipped and reported in inspect/download failures, never followed.
- **Optional render:** `--render` (`inspect`/`download`) uses a user-installed **Playwright** or **Obscura** backend (`--render-backend auto|playwright|obscura`). It is never auto-installed or required, never uses stealth/anti-detection, and never logs in, uses cookies or bypasses challenges. See `references/optional-browser.md`.
- **Editor-ready downloads:** with ffmpeg, yt-dlp prefers H.264 + AAC MP4 up to `--max-height`, falling back safely. Manifest entries gain `video_codec`, `audio_codec`, `container`, `editor_ready` (and `codec_note` if not H.264/AAC MP4). With ffmpeg/ffprobe on PATH, `find` and `download` also auto-extract real sampled frames into `previews/<slug>-<hash>/contact-sheet.jpg`, record `visual` evidence + mechanical pixel checks + per-frame detail/entropy/Laplacian/signature metrics (dropping near-duplicate/severe-blank frames with warnings) in `sources.json`/`CREDITS.md`, and leave `needs_visual_review: true` until `sa.py review` is recorded; `--thumbnail-only` fallback uses a separate `...-thumbnail-<hash>` folder; pass `--no-contact-sheet` to skip automatic extraction. `find` defaults `--max-duration` to 1800 s (auto-download guardrail) while `download` defaults to 0 for explicit URLs; `--max-mb N` (0 = unlimited) applies to direct and yt-dlp paths on both. Limit skips/errors report candidate duration/size and suggest raising the cap or using `--section START-END` on the chosen URL. Direct downloads resume `.part` files with HTTP Range and retry transient failures; yt-dlp download failures get one bounded retry for transient 403/429/5xx/network errors before fall-through; `--transcode h264` optionally re-encodes non-editor-ready video (needs ffmpeg + ffprobe; off by default).
- **Partial sections (`--section`):** native partial engines fetch only the required byte ranges/segments for progressive MP4/MOV (HTTP Range + sample tables), HLS VOD (selected segments/init map/BYTERANGE) and static single-Period DASH SegmentTemplate; they rebuild/remux only the clip and report `section_engine`, `section_bytes_transferred`, `section_requests`, `section_aligned_start/end`, `section_exact` and `section_keyframe_aligned` in `sources.json`. Exact cuts/HLS remux/DASH mux need ffmpeg; without it MP4/HLS clips are keyframe/segment-aligned (pre-roll recorded). Other containers, no-Range servers, live/encrypted playlists, DRM-protected media and unsupported DASH profiles fall back to yt-dlp + ffmpeg or stop cleanly; encrypted/DRM media is never bypassed. Details: `references/download-reliability.md`.
- **Errors and filenames:** errors are concise one-line summaries by default; set `SOURCE_ANYTHING_VERBOSE=1` for raw stderr and tracebacks. Repeated research page failures with the same error/install guidance are grouped once. Generated yt-dlp filenames normalize fullwidth/awkward punctuation (e.g. `：`, `｜`) and collisions add ` (2)` instead of overwriting. Manifest updates are keyed by `file`, so a collision-suffixed file such as a repeated `--section` clip (`name (2).mp4`) is recorded as a new asset rather than overwriting the earlier one; delete/move the old file to reuse its name.
- **yt-dlp provisioning:** if missing, `sa.py` downloads the official release, verifies its SHA-256 against `SHA2-256SUMS`, and installs it to `~/.cache/source-anything/bin/` unless `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1`. `YT_DLP=/path/to/yt-dlp` overrides strictly; `SOURCE_ANYTHING_CACHE` overrides the cache. ffmpeg is never auto-installed.
- **Other flags:** `--limit N` (embedded/render candidates, default 1), `--source-page URL` (provenance page for an explicit direct asset: records `origin_page`/`page_title` and merges fetched page title/licence evidence as secondary without overwriting platform/media primary signals; explicit downloads remain allowed for any licence signal), `--angle TEXT` / `--shot TEXT` (optional labels on downloaded entries, e.g. manual/research downloads), `--project-name TEXT` (top-level `project`; default title/derived, existing project kept), `--no-contact-sheet` (skip automatic post-download contact sheets), `--no-install`, `--json`. If a section/render fails on a gated or DRM-protected item, stop; do not bypass. Full preview/review options: `sa.py preview --samples N --columns N --frame-width PX --start SECONDS --end SECONDS --thumbnail-only --no-install --json`; `sa.py review --file FILE --verdict pass|reject|uncertain --matches TEXT --issues TEXT --notes TEXT --reviewer NAME --json` (see `references/verification.md`).

## 7. Record and hand off

Every successful download is persisted immediately: `sa.py` appends/updates the entry in `<out>/sources.json` and regenerates `<out>/CREDITS.md` atomically after each completed file, so an interrupted run keeps provenance for completed downloads without duplicates. Keep them with the footage. `project` defaults to the subject for `find` (or `--project-name`) and to the first item's readable title for `download`; an existing project is kept unless `--project-name` overrides it. Entries include `file`, `source_url`, `direct_url`, `title`, `publisher`, `creator`, structured licence fields, `rights_note`, `section`, `method`, `downloaded_at`, `bytes`, `duration`, `id`, plus codec fields (`video_codec`, `audio_codec`, `container`, `editor_ready`) and context fields (`angle`, `shot`, `origin_page`, `page_title`, `source_page_error`, `embedded_*`, `license_checked_on`, `research`, `rendered`) plus `visual` (`evidence_type`, `contact_sheet`, `frames` with timestamps/paths/metrics, `dropped_frames`, `sheet_sha256`, decoded `media`, `mechanical` pixel checks, `warnings`, `review` verdict/time/sha256) and top-level `contact_sheet`/`needs_visual_review`. Direct `upload.wikimedia.org` downloads and Commons `File:` pages derive the Commons page, set `publisher` to `Wikimedia Commons` and `creator` from `Artist`/`Credit` (parsing a readable name from `Credit` when `Artist` is a URL), strip `File:` from titles, and record page-level `wikimedia:extmetadata` rights evidence (never clearance; never overwriting a player/platform primary, though stronger page-level metadata can be promoted over a weak `open-source:wikimedia` media-level primary for open downloads); `--source-page URL` adds the same provenance/evidence merge for any direct asset. `CREDITS.md` shows normalized signal, scope/confidence, evidence, secondary signals, "Found on page" / "Research provenance" for research media, and `Shot type` / `Shot label`; it records signals, not clearance. Research/direct downloads carry a human-readable page/asset title and origin-site publisher where available instead of a CDN host or filename.

`download --angle` and `--shot` (or a hand-added `shot` field in `sources.json`) let manual/research downloads carry labels from the start. Before hand-off, open the contact sheet and run `sa.py review` on every downloaded asset you intend to use; a pending review (`needs_visual_review: true`) is not a verified shot. Add what the tool cannot know: `beat`, `attribution`, `changes`, intended use and timecodes. A useful hand-off contains the shot sheet/candidates with confidence, visual review verdicts and contact-sheet paths, licence signals, downloaded files or timecodes with `sources.json`/`CREDITS.md`, owner/licence/credit notes, and unfilled beats with what was tried and a licensed or recreate fallback. Never call a flagged asset "cleared", "free" or "licensed" unless evidence says so.

## Reference map

| File | Read it when |
|---|---|
| [DISCLAIMER.md](DISCLAIMER.md) | You need the full user-responsibility statement. |
| `references/open-web.md` | You need open-web discovery, search-provider setup, `sa.py discover` flags/crawl rules or query recipes for obscure media. |
| `references/research-playbook.md` | You need entity resolution, official-site probing, search providers or `sa.py research` / `find --research`. |
| `references/verification.md` | You need confidence/signals, `--deep` transcript/chapter checks, `--words`, or limits of verification. |
| `references/open-search.md` | You need multi-query/alias search, ranking, `--lang` expansion, retries or archive details. |
| `references/sources.md` | You need a source for stock, archive, images, launches/events, audio, logos or reference material. |
| `references/sports.md` | The request involves F1, cricket, football, rugby, basketball or any other sport. |
| `references/search-playbooks.md` | You need query grammar, yt-dlp recipes, scene-pack guidance, archive APIs, contact sheets or QA. |
| `references/download-reliability.md` | You need format selection, codecs, `--max-duration`/`--max-mb`, resume/retries, `--transcode` or `--render` download behavior. |
| `references/optional-browser.md` | A public page is JavaScript-only and you are considering `--render` with Playwright or Obscura. |
| `references/rights.md` | You need structured licence signals, scope/confidence, sport/editorial notes, or the `sources.json`/`CREDITS.md` schema. |
| `evals/README.md` | You need benchmark cases, metrics, offline/live eval commands or baselines. |

## Worked example: "Lewis Hamilton's best shots"

1. Shot sheet: onboards, overtakes, pole laps, podium celebrations, helmet shots, race starts, interviews, title wins. Entities: Lewis Hamilton; note exact season/team if named.
2. Tooling check: `python3 scripts/sa.py doctor`. yt-dlp auto-installs (SHA-256 verified) on first use; ffmpeg is optional but enables H.264/AAC selection, codec checks, exact `--section` cuts/remuxing and `--transcode` (native MP4/HLS partial sections work without it, keyframe/segment-aligned).
3. Research first: `python3 scripts/sa.py research "Lewis Hamilton"` resolves Lewis Hamilton, finds `lewishamilton.com`, his official social/YouTube profiles and any press/media pages. Sparse official sites may yield few pages; that is reported honestly.
4. Find, verify and download in one pass:

   ```bash
   python3 scripts/sa.py find "Lewis Hamilton" --pack motorsport --deep --research \
     --download 2 --max-height 1080 --max-duration 1200 --out footage/lewis-hamilton
   ```

   This searches YouTube + open sources + research candidates, scores each with confidence/signals, inspects chapters/captions for finalists, groups results by shot angle, downloads up to 2 YouTube candidates per angle (research candidates are leads unless you add `--download-research N` for confirmed-official, subject-relevant `auto_download` candidates), skips over-long ones, and writes `footage/lewis-hamilton/sources.json` + `CREDITS.md`.
5. Inspect a JS-only official page if needed: `python3 scripts/sa.py inspect "PAGE_URL" --render --json`, then `sa.py download "PAGE_URL" --render --out footage/lewis-hamilton`. Without Playwright/Obscura installed, `--render` fails cleanly with install guidance; static extraction still works.
6. Actually verify frames: open `footage/lewis-hamilton/previews/<slug>-<hash>/contact-sheet.jpg` (or run `python3 scripts/sa.py preview "CANDIDATE_URL" --out previews` on finalists before downloading). Check identity, kit/year, watermark, crop/bars and odd frames with your image viewer; record `python3 scripts/sa.py review footage/lewis-hamilton --file FILE --verdict pass --matches "..." --notes "..."`. Fill in `shot`, `beat`, `changes`; confirm `editor_ready` and codecs. Licence entries show formula/team uploads as platform/© signals (flagged C), while CC/public-domain items carry normalized IDs, scope and confidence. The user makes the final licensing call.

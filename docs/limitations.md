# Limitations and workarounds

Current as of **Source Anything v0.2.1** (commit `5d20f93`, sources checked 2026-12-21). This file collects the real limits of the toolkit as shipped, with what to do about each one. Nothing here is a roadmap promise; "future" means a direction, not a feature you can switch on today.

**The stance does not change:** Source Anything is a sourcing tool. It records licence signals and provenance; it grants no licence, does not gatekeep and does not bypass access controls. See [DISCLAIMER.md](../DISCLAIMER.md). Live transcripts for several of the examples below are in [showcase.md](showcase.md).

## 1. Static sources, and no autonomous research

**Limit.** `sa.py find` searches a fixed set: YouTube (through `yt-dlp` flat search) plus four keyless open sources — Wikimedia Commons, Openverse, Internet Archive and NASA — through `scout.py`. It does not search the web, crawl press rooms, query stock libraries (Pexels, Pixabay, Mixkit, Coverr, Unsplash), search national archives (Library of Congress, NARA, BFI, Europeana, museums), scan Reddit, or follow links. `scout.py` runs the query it is given against those four APIs; `sa.py download` fetches a URL you supply. Neither browses, reads result pages, or decides what to try next. There is no autonomous research loop in the code.

**Mitigation.**

- Put the agent to work with [SKILL.md](../skills/source-anything/SKILL.md) and the references: the five-lane source ladder, per-entity directories in [sources.md](../skills/source-anything/references/sources.md), sport playbooks in [sports.md](../skills/source-anything/references/sports.md), and query grammar/operators in [search-playbooks.md](../skills/source-anything/references/search-playbooks.md). Entity checks, fallbacks and stop rules are agent work, not CLI flags.
- Use `sa.py download URL` on direct files, yt-dlp-supported pages and embedded players once you have a URL from a press room or stock page. `sa.py inspect URL` lists what a page exposes before you fetch.
- Feed source-native queries to `scout.py` (for example `collection:(prelinger) AND title:(factory)` for Internet Archive), or use its `--source`, `--kind`, `--limit` and `--json` flags.
- For neighbouring jobs the repo ships recipes, not automation: subtitle/caption search, channel/playlist scanning, scene-pack tracing and archive API calls are hand-run commands in [search-playbooks.md](../skills/source-anything/references/search-playbooks.md), and `yt-dlp` recipes for sections/captions are manual.

## 2. Title-based ranking, no vision verification, no verification model

**Limit.** Candidate order comes from text and numbers, not from looking at the footage.

- **YouTube candidates** are scored by `score_candidate()`: subject tokens found in the title (×3, with a penalty if none), angle tokens in the title (×1.5), a small views bonus (up to +2), duration bands (+0.5 for 45 s–30 min, penalties for very short or very long), a verified-channel bonus (+1.25), and a small penalty for "shorts" in the title. Ties break on views.
- **Open-source candidates** in `find` are first filtered to titles containing at least 60% of the subject tokens, then ranked by token coverage, title precision and exact-phrase presence. `scout.py` standalone returns the raw API ordering.
- **No frames are inspected.** There is no vision model, no shot-boundary detection, no audio analysis and no fact-check that a clip really shows the requested person, team, season, venue or moment. `--download` downloads the top-ranked candidate(s) automatically; fall-through happens on download *failure*, not on a wrong match. `embed.py` does not execute JavaScript and does not check that a licence link covers the clip.

**What went wrong in real runs** (see [showcase.md](showcase.md)):

- The top Wikimedia hit for "Lewis Hamilton" was `Wikipedia speedrunning from Lewis Hamilton to Kamala Harris.webm` — mentions him, unrelated footage.
- For `"India vs Australia 2023 World Cup final" --angles "wicket,celebration,crowd"`, the first "wicket" hit in a live candidate run was *Super11 Asia Cup 2023 Final India vs Sri Lanka Highlights* — wrong tournament, matched on words like "final" and "wicket".
- For "Apollo 11" on Internet Archive, the top ranked hit was `Artemis 1 Apollo 11 Donald Trump Jfk Lincoln Julius Caesar assassination parallels`.
- A small channel's reupload can outrank an official channel when title, views and duration line up.

**Mitigation.**

- Run `find` without `--download` first, read titles/channels/durations, and download only what you chose (`sa.py download URL` or a narrower `find`).
- Use exact entities and event context in the subject, `--angles` (or a pack) for shot types, `--sources` to narrow, and `--per-angle`/`--open-limit` to see more options. A subject ending in "best shots / top moments" is auto-trimmed to the subject and treated as a shot search, so the angle list decides what is searched.
- Check candidates as [SKILL.md](../skills/source-anything/SKILL.md) section 4 describes: read the description and channel, pull a contact sheet or thumbnail, run `ffprobe` and a decode check (`ffmpeg -v error -i file -f null -`), and look at the frames before trusting a filename.
- Treat open-archive hits as leads; `find` filters them by title, but the API metadata (author, licence, date) is not verified.
- A semantic or vision-based verifier would be a new capability, not a switch that exists today. Until then the verification step is human or agent review.

## 3. Open archives: noise, uneven metadata and rate limits

**Limit.** The four keyless sources are free precisely because they are best-effort public APIs.

- **Openverse** has images only (no video endpoint) and anonymous rate limits. In live runs on 2026-12-21 it returned `HTTP 429 from api.openverse.org` and, in another run, `URLError: <urlopen error [Errno 32] Broken pipe>`. Either way `find` keeps the other sources and lists the failure under "Notes and errors".
- **Wikimedia Commons** search occasionally answers `cirrussearch-too-busy-error`; `scout.py` retries a few times and then reports it. Video files are often WebM/OGV rather than MP4.
- **Internet Archive** plain-text queries are converted to title-only searches (`title:(...)`) because full-text/subject indexes were too noisy; an item that only mentions the subject in its description will be missed unless you pass Lucene syntax (`title:`, `description:`, `subject:`, `collection:`, `AND`/`OR`). Licence fields are frequently absent (`unknown — check the item page`), even for material that is clearly a broadcast recording. `--download-open` resolves video files from an item's metadata, but archive *image* results are not auto-resolved.
- **NASA Image and Video Library** returns its media-usage-guidelines signal + URL for everything, which is a policy link, not per-item clearance (third-party material, logos and people have separate limits). Video renditions can be large: in the capture, all four "Apollo 11" video results were rejected by `--max-mb 10`. Only NASA `video`/`image` items are handled; the asset manifest is resolved at download time.
- Open-source downloads only resolve automatically for direct media (Wikimedia, Openverse), NASA asset manifests and Internet Archive videos. Everything else needs a URL from the item page.

**Mitigation.**

- Set a contactable User-Agent for API-heavy use: `export SOURCE_ANYTHING_UA="your-project/1.0 (you@example.com)"`.
- Narrow with `--sources` and `--kind`, retry later on 429s, and do not hammer the APIs in a loop. There are no API keys or hosted proxies to raise the limits.
- Use `scout.py` with source-native queries when `find`'s title filter is too strict or too loose; open the item page for licence and rights notes before use.
- Raise or drop `--max-mb` when fetching NASA/Archive video, or pick a smaller rendition on the item page (for NASA, `curl -sS "https://images-api.nasa.gov/asset/<nasa_id>"` lists renditions); for Wikimedia/Archive files in WebM/OGV, transcode with `ffmpeg` if the editor needs H.264.
- See [search-playbooks.md](../skills/source-anything/references/search-playbooks.md) section 6 for the hand-run API recipes and their caveats.

## 4. JavaScript-only and MSE players; no browser automation

**Limit.** `embed.py` reads the HTML a server returns. It finds `<video>`/`<source>`, Open Graph/Twitter video metadata, JSON-LD `VideoObject` `contentUrl`/`embedUrl`, inline player-config URLs ending in `.mp4`, `.webm`, `.mov`, `.m4v`, `.ogv`, `.m3u8` or `.mpd`, and `<iframe>`/`<embed>` sources. It ignores `data:`/`blob:` URLs and audio-only sources.

If a page builds its media URL at runtime, loads it through Media Source Extensions (MSE), or hides it behind a session/token exchange, the static HTML contains nothing usable. `sa.py` has no JavaScript engine, no headless browser and does not capture network traffic. In the capture ([showcase.md](showcase.md) section 3.2), `inspect` reported:

```text
- Note: No media found in the page HTML (the player may be JavaScript-only); yt-dlp may still support this URL.
```

and `download --embedded` exited 1 with `no direct media, stream or player iframe found in the page HTML (the player may need JavaScript; try a direct URL or another source)`.

**Mitigation.**

- Let auto mode try `yt-dlp` first on pages you do not control with `--embedded`: `yt-dlp` has dedicated extractors for YouTube, Vimeo, Dailymotion, Twitch, TikTok, Instagram, Facebook, X/Twitter, Bilibili, Rumble and `archive.org` (the extractors `sa.py` recognises as platforms). That covers many JS-heavy players without a browser.
- Look for a direct media URL or an open API on the page (JSON-LD, player config, `<video>` inside an iframe, a press-kit download link) and pass it to `sa.py download`; `sa.py inspect URL` helps on static pages.
- Use another lane: the rights holder's press room, a direct file, or a licensed/archive copy.
- **Playwright is not included.** Browser automation is not a dependency, not a default, and not a fallback. If optional browser support is ever explored, it would have to be an opt-in extra, would still stop at DRM, paywalls, logins and bot challenges, and would need to justify its weight against the no-browser stance in [CONTRIBUTING.md](../CONTRIBUTING.md). Do not expect it in this release.

## 5. Licence signals are not clearance

**Limit.** `license`, `license_url` and `CREDITS.md` are recorded signals, and they can be incomplete or wrong:

- **YouTube / yt-dlp downloads** usually record "Not detected — verify on source page; user responsible for clearance". yt-dlp's `license` field is only set when the platform exposes one, and even a Creative Commons mark does not prove the uploader owns the footage. For non-platform pages that yt-dlp handles, `sa.py` makes a best-effort fetch of the page to look for a licence link (`license_checked_on`).
- **Embedded pages** record a page-level licence link only when one exists as `rel="license"` or a Creative Commons URL outside scripts/styles; the value is `"Licence link detected on page — verify and follow its terms"`. It does not check that the link covers the specific clip, or that the clip's owner authorised it.
- **Open archives** pass through what the API returns: Wikimedia's short licence name, Openverse's CC code, Internet Archive's `rights`/`licenseurl`, and NASA's usage-guidelines URL. These are metadata, not verified facts; NASA's signal in particular is a general policy, not a clearance for every frame or logo.
- **No licence classification is enforced in code.** The A/B/C tiers in `SKILL.md` are agent guidance; the scripts do not evaluate NC/ND/SA, editorial-only or press-kit terms, and they do not block downloads based on a signal.

**Mitigation.**

- Read the signal, open the source page, and record what you saw. [rights.md](../skills/source-anything/references/rights.md) has the tier definitions, NC/ND/SA and editorial notes, and the fields to add by hand (`shot`, `beat`, `attribution`, `changes`, `notes`).
- For sport, assume tier C unless the rights holder says otherwise; official uploads prove the clip exists and show the owner, not that reuse is licensed. The licensed route (league/broadcaster media office, SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform) is listed in [sports.md](../skills/source-anything/references/sports.md).
- Never describe an asset as cleared, free or licensed unless the source says so. Licence signals are information for your decision to use, credit, license, embed or replace. This is not legal advice; see [DISCLAIMER.md](../DISCLAIMER.md).

## 6. YouTube, yt-dlp dependency and platform responsibility

**Limit.** YouTube search and every non-direct download depend on `yt-dlp`, an external project that tracks platform changes:

- If `yt-dlp` is missing from `PATH`, the cache and `YT_DLP`/`SOURCE_ANYTHING_YTDLP`, `sa.py` downloads the official release binary from GitHub, checks its SHA-256 against the release's `SHA2-256SUMS`, and stores it in `~/.cache/source-anything/bin/` (override the cache with `SOURCE_ANYTHING_CACHE`). That needs network access to GitHub; `--no-install` or `SOURCE_ANYTHING_NO_INSTALL=1` disables it. `inspect` never auto-installs.
- A `YT_DLP` override is strict: if it points to a missing or non-executable path, `sa.py` reports it and does not fall back to `PATH`, the cache or auto-install.
- YouTube changes break older `yt-dlp` builds. In the live "Lewis Hamilton" capture, three of eight angles failed (403s from YouTube, one candidate also over the 8 MB cap), while an earlier run the same evening failed only one angle. Bot checks, geo-blocks, rate limits and format changes happen; `sa.py` records them under "Notes and errors" and falls through to the next candidate where it can.
- Search uses `yt-dlp`'s flat `ytsearch` (no API key) and fetches `min(20, max(8, per-angle × 4))` results per angle; `--max-duration 1800` skips longer candidates only at download time, not at search time.
- `sa.py` does not extract browser cookies, spoof clients, rotate proxies or solve challenges. Downloading a video does not grant a licence or override the platform's terms.

**Mitigation.**

- Keep `yt-dlp` current (`sa.py doctor` shows path and version; `sa.py doctor --install` provisions it) and retry later or on another candidate/source when a 403 or bot check appears.
- For section clips that fail repeatedly, fetch the full file when it works and trim with `ffmpeg` (recipes in [search-playbooks.md](../skills/source-anything/references/search-playbooks.md) section 4).
- You are responsible for complying with platform terms of service and copyright law when downloading; the records exist so you can make that call. See [rights.md](../skills/source-anything/references/rights.md) "Platform terms".

## 7. `ffmpeg`/`ffprobe` and codec caveats

**Limit.** `ffmpeg` and `ffprobe` are optional tools on `PATH`; `sa.py` never installs them.

- **Without `ffmpeg`:** `yt-dlp` cannot merge separate video+audio streams, so `sa.py` requests the best single-file format up to `--max-height` (default 1080) instead of merged 1080p MP4; `--section` fails with an error (`--section needs ffmpeg on PATH`); `CREDITS.md`/`sources.json` still work.
- **Without `ffprobe`:** `duration` for yt-dlp downloads comes from extractor metadata or is absent; direct downloads record `null` unless `ffprobe` is available. On images with `ffprobe` present, `duration` can show a meaningless value (0.04 s for the NASA JPEG in the showcase).
- **Formats:** direct downloads keep what the server sends. Wikimedia video is frequently `.webm` or `.ogv`; Internet Archive derivatives may be MPEG-4/WebM/OGV. `sa.py` does not transcode; use `ffmpeg` yourself, for example `ffmpeg -i input.webm -c:v libx264 -crf 18 -c:a aac output.mp4`.
- **`--section`** only applies to the yt-dlp path (not plain direct downloads), accepts `HH:MM:SS` or seconds (`00:04:25-00:04:43`, `265-283`) and triggers a re-encode with forced keyframes at the cuts, so the clip size/duration can differ slightly from the request.
- **Size caps and cleanup:** `--max-mb` is checked before and during direct downloads (by `Content-Length` when present and by bytes written), mapped to yt-dlp's `--max-filesize`, and re-checked after a yt-dlp download; oversized or partial files are removed. Direct downloads also reject HTML/text bodies served under a media URL and never fetch `.m3u8`/`.mpd` manifests directly.

**Mitigation.** Install `ffmpeg` (which bundles `ffprobe`) and confirm with `sa.py doctor`; pass `--max-mb` while experimenting and drop it for full-size files; transcode or trim after download with the ffmpeg commands in [search-playbooks.md](../skills/source-anything/references/search-playbooks.md).

## 8. No benchmark yet

**Limit.** There is no published benchmark for ranking quality, retrieval recall, download success rate or speed, and this README/docs set does not claim one. No claim like "finds the right clip 90% of the time" is backed by numbers.

**What exists instead:**

- **55 deterministic unit tests** (`python3 -m unittest discover -s tests`) covering ranking, angle/pack parsing, "best shots" trimming, section parsing, source parsing, archive query building, manifest writing/corruption recovery, embedded/licence enrichment, direct-download validation, size-cap cleanup, yt-dlp info-json handling and error paths. Network calls are mocked or local; the suite is stdlib-only and runs in about a second.
- **Manual live smoke runs** on 2026-12-21 against live YouTube (via yt-dlp 2026.12.12), NASA, Internet Archive, Wikimedia Commons and Openverse, recorded in [showcase.md](showcase.md). They are transcripts, not a statistical evaluation.
- There is no CI workflow in the repository; run the tests and smoke checks yourself as described in [CONTRIBUTING.md](../CONTRIBUTING.md).

**Mitigation / help wanted.** If you want to measure it, a useful benchmark would fix a set of briefs with known-good sources, then report candidate recall@k, wrong-subject rate, download success rate and time-to-first-file, with dates and tool versions. Contributions of a reproducible harness and dated results are welcome; until then treat ranking as a heuristic.

## 9. Platform and testing status

**Tested for this release (2026-12-21):**

| Area | Status |
|---|---|
| Linux (x86_64), Python 3.14.10 | Unit tests pass (55/55); live smoke runs in [showcase.md](showcase.md) were captured here. |
| Python 3.9+ | The scripts target 3.9+ syntax with standard library only (`from __future__ import annotations`, `typing` generics), and README/SKILL state 3.9+; this capture used 3.14.10, so 3.9–3.13 are not re-verified here. |
| `yt-dlp` | 2026.12.12 used from `/tmp/yt-dlp` via `YT_DLP`. Auto-install logic exists (platform binary names `yt-dlp`, `yt-dlp_macos`, `yt-dlp.exe`; SHA-256 check) but was not exercised in the captures because a binary was supplied. |
| `ffmpeg` / `ffprobe` | 9.1 on `PATH`; merged MP4, `--section` and duration probing worked. Behaviour without them is inferred from code paths and unit tests, not from a live capture. |
| macOS and Windows | Not tested in this repository for v0.2.1. The code has branches for `yt-dlp_macos` / `yt-dlp.exe` and safe filenames, but they are unverified; expect to report issues if you run there. |
| Live sources | YouTube (via yt-dlp), Wikimedia Commons, Openverse, Internet Archive and NASA were reachable but variable: Openverse rate-limited, YouTube returned 403s on some candidates, NASA videos exceeded the demo cap. |
| Agent hosts | The repo follows the `skills/<name>/SKILL.md` layout used by the `skills` CLI. Behaviour inside any particular agent host depends on that host reading `SKILL.md` and the references; the captures here exercised the bundled scripts directly, not an agent host. |

**Mitigation.** Run `python3 skills/source-anything/scripts/sa.py doctor` first on a new machine; set `YT_DLP` to a known binary if auto-install cannot reach GitHub; pin `ffmpeg`/`ffprobe` on `PATH` for merged downloads and clipping; if you hit a platform-specific bug, file it with the command, Python version, OS and full error (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## 10. Scope notes worth knowing

- **Sourcing only.** Source Anything does not edit, transcode, caption, storyboard or publish. It finds candidates, downloads chosen media, and writes `sources.json`/`CREDITS.md`.
- **Manifest writes need write access** to the output folder; writes are atomic (temp file + replace). A non-conforming existing `sources.json` is backed up to `sources.json.bak` and replaced; top-level custom fields on a conforming manifest are preserved.
- **Timeouts and size.** yt-dlp downloads time out after 900 seconds; direct and API fetches use short socket timeouts (20–30 seconds); embedded page fetches are capped at 5 MB of HTML. Playlists are not expanded (`--no-playlist` is passed to yt-dlp; each URL yields at most one file). `find --download` applies `--max-duration` only to YouTube candidates and only when downloading.
- **Direct URLs can still fail.** Some hosts reject `urllib` requests (hotlink protection, missing Referer, expired signatures) or return HTML error pages with a 200; `sa.py` validates content type and body and can fall back to yt-dlp for some 4xx hotlink cases, but not all. When a direct URL fails, use `sa.py inspect` or the page itself.
- **Language and coverage.** Documentation, playbooks and outputs are in English; the sport playbooks cover the listed codes and 14+ additional sports with official/archive/community routes, but coverage of leagues, women's competitions and non-English-language sources is uneven and grows through [CONTRIBUTING.md](../CONTRIBUTING.md) additions.
- **Docs drift.** Source directories and references are checked as of 2026-12-21; APIs and sites change. When a source changes, fix the reference and bump the checked date.

If a limit here is blocking real work, open an issue with the command you ran and what happened — honest gaps are easier to fix than silent ones.

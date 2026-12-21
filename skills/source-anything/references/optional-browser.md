# Optional browser render (`--render`)

`sa.py` extracts media from static HTML with no browser and no third-party packages. Some public pages only build their player in JavaScript, or feed the video element through `blob:` / MediaSource (MSE), so the static HTML never contains a usable media URL. For those pages only, `sa.py inspect` and `sa.py download` accept `--render`, which opts into an **optional** headless-browser render using either Playwright or Obscura.

**Responsibility:** Source Anything records licence signals and provenance; it grants no licence and does not decide permissions. The user is responsible for clearance and compliance, and for following each site's terms. `--render` is for public pages only and does not bypass access controls. See [DISCLAIMER.md](../DISCLAIMER.md).

## Why it is optional

- Default `sa.py` stays Python 3.9+ standard-library only, with no browser process, no API keys, no Playwright import and nothing extra to install. Static extraction already covers Open Graph/Twitter video meta, JSON-LD `VideoObject`, `<video>`/`<video-js>`/`<source>` tags, lazy `data-*` sources, JWPlayer and video.js configs, Brightcove metadata, nested JSON configs and player iframes.
- A browser engine plus its runtime is a large extra dependency. Bundling it would burden every normal install and break on headless servers, CI containers and locked-down machines where static extraction works fine.
- Rendering is requested explicitly (`--render`), never silently. Without `--render`, behavior is unchanged even when Playwright or Obscura happens to be installed.
- Source Anything does not ship or invoke stealth/anti-detection features. Rendering is a plain page load so JavaScript can run, not a way around bot challenges, logins, paywalls or DRM.

## When to use `--render`

Use it when a **public** page visibly plays the media you want, but static inspection comes up empty or incomplete:

- `sa.py inspect URL` reports `Player uses blob:/MediaSource (JavaScript-only)` or returns a candidate with `"kind": "render"`.
- The page's `<video>` element is empty, its player is assembled by JavaScript, or the real URLs only appear in network traffic.
- `sa.py inspect URL --json` shows player metadata (for example an iframe or a limited config) but not the main media file.

Do **not** reach for it first on ordinary pages, direct `.mp4`/`.m3u8` URLs, or yt-dlp-supported sites: static extraction and yt-dlp are faster and need no browser. Do not use it on pages behind a login, paywall, CAPTCHA/bot challenge, geo-block or DRM — stop and use another source instead.

```bash
# Static inspection first (no browser, no extra install)
python3 skills/source-anything/scripts/sa.py inspect "https://example.com/press-kit"

# Render only when the static page is JavaScript-only
python3 skills/source-anything/scripts/sa.py inspect "https://example.com/js-player" --render --json

# Download rendered candidates through the normal download/provenance flow
python3 skills/source-anything/scripts/sa.py download "https://example.com/js-player" \
  --render --limit 2 --out footage/launch

# Pick a specific optional backend
python3 skills/source-anything/scripts/sa.py inspect "https://example.com/js-player" \
  --render --render-backend obscura
```

With `--render`, `sa.py` renders the page, collects candidates, and then reuses the same candidate ordering, download paths (`urllib` for direct files, `yt-dlp` for streams/iframes), `--limit`/`--section`/`--max-mb`/`--max-height` handling, licence-link detection and `sources.json`/`CREDITS.md` provenance as static extraction. Rendered downloads carry `"rendered": true` in their manifest entry. Direct media and stream URLs passed to `download` do not need rendering and take the normal path.

## Backends and install (both optional)

`--render-backend NAME` selects `auto`, `playwright` or `obscura`. The default comes from `SOURCE_ANYTHING_RENDER_BACKEND`, else `auto`. `auto` uses Playwright if its Python package is installed, otherwise Obscura if a local binary is found. `--render-backend` only matters together with `--render`.

| Backend | How it is found | One-time install | Notes |
|---|---|---|---|
| **Playwright** | Python package `playwright` (imported lazily only when rendering) | `pip install playwright && playwright install chromium` | Headless Chromium. Point at an existing browser binary with `SOURCE_ANYTHING_BROWSER_PATH=/path/to/chrome`. |
| **Obscura** | `obscura` on `PATH`, or `OBSCURA_BIN=/path/to/obscura` (also `SOURCE_ANYTHING_OBSCURA_PATH`) | Download a **normal (non-stealth)** release from [github.com/h4ckf0r0day/obscura](https://github.com/h4ckf0r0day/obscura) and put the binary on `PATH` | Optional alternative engine. `sa.py` invokes `obscura fetch URL --eval ... --quiet` and never passes `--stealth`. |

Nothing is auto-installed or auto-downloaded: Source Anything never runs `pip`, `playwright install`, or fetches a browser/Obscura binary. If the requested backend is missing, `--render` fails cleanly with the install guidance above; static `sa.py` commands keep working. If you run `auto` with neither backend installed, the error lists both options.

- **Playwright path:** starts headless Chromium in a fresh context, waits for `domcontentloaded` plus bounded `load`/media-element waits and a short settle window, then reads the rendered DOM and network response metadata. Default timeout is 25 seconds. Browser and context are always closed in a `finally` block, including on timeout or launch failure.
- **Obscura path:** runs the non-stealth CLI with a bounded timeout; a process timeout kills the command. It evaluates a read-only DOM collector (title, URL, `video.currentSrc`/`src`, `<source>`, iframes, meta tags, JSON-LD, licence links, inline scripts) plus `performance` resource URLs. It does not receive network response headers or sizes (see limits below).

## What `--render` does

1. Opens the public URL in a fresh headless session with a bounded timeout. No login, account, cookies, storage state or user profile is loaded.
2. Waits a bounded time for the DOM/media elements to appear so JavaScript players can initialize.
3. Collects candidate media URLs from the rendered DOM: `video.currentSrc`, `<video>`/`<source>`, iframes, Open Graph/Twitter/video meta tags, JSON-LD, player configs, lazy attributes, and `blob:`/MediaSource signals.
4. With Playwright, also records response **metadata only** (URL, status, Content-Type, Content-Length/Content-Range, resource type; never the response body) for video responses: `video/*`, HLS `.m3u8`, DASH `.mpd`, `.mp4`, `.webm` and extensionless video endpoints. It skips tiny progressive files (under 8 KB), tracking/analytics/ad URLs, thumbnails, audio-only and image responses, HLS/DASH segments (`.ts`, `.m4s`), non-media content types and error statuses. Small HLS/DASH manifests are kept. With Obscura, resource-timing URLs with media extensions are merged with the DOM data.
5. Deduplicates and ranks candidates with the same heuristic and candidate shape as static extraction, then returns `title`, `final_url`, `license_url`, `candidates`, and rendered markers. If the page still exposes only `blob:`/MediaSource playback after rendering, it reports `needs_render` and a `"kind": "render"` candidate instead of pretending a URL was found.
6. Hands direct candidates to the normal `urllib` downloader and stream/iframe candidates to `yt-dlp`, with the rendered page URL as `Referer`, and records provenance as usual.

## What it does NOT do

- **No automatic installation.** It never installs Playwright, runs `playwright install`, downloads Chromium or fetches Obscura. Installing a backend is a deliberate user action.
- **No login, paywall or account access.** No cookie import/export, storage state, saved profiles, credentials, session reuse or subscription handling.
- **No DRM bypass.** Widevine/PlayReady/FairPlay/EME or persistent blob/MSE playback remains unsupported: if rendering still leaves only `blob:`/MediaSource candidates, Source Anything reports the limit and stops. It does not attempt decryption, key extraction or stream ripping around protection.
- **No stealth, anti-detection or challenge bypass.** No Obscura `--stealth`, no fingerprint spoofing, CAPTCHA solving, bot-challenge workarounds, modified clients, proxy rotation or geo-block circumvention. If a page blocks automated browsers or demands a login/consent wall, stop and use another source.
- **No bulk crawling or scraping.** One public page per call, no recursive site crawl, no link-following queue, no background browsing.
- **No licence grant.** Rendering a page and downloading a file does not give permission to use it. Record the licence signal, verify terms, and let the user decide.

## Limits and troubleshooting

- **Still no candidates after `--render`:** the player may require a click before loading media, live inside a cross-origin iframe that itself blocks automation, use DRM, or stream through opaque endpoints that do not look like media. Check `sa.py inspect URL --render --json` for candidates, iframes and `render_reasons`; try another source rather than working around a block.
- **Network capture window:** Playwright only sees responses during the bounded load/settle window. A player that starts loading much later, or only after user interaction, may be missed. HLS/DASH URLs are often short-lived or signed; download soon after inspecting.
- **Segments are skipped by design:** `.ts`/`.m4s` segment requests and tiny progressive fragments are ignored; a manifest (`.m3u8`/`.mpd`) or full `.mp4`/`.webm` is what gets captured. If a site serves only segment URLs with no manifest, rendering may not yield a downloadable candidate.
- **Playwright browser missing:** `pip install playwright` alone is not enough; run `playwright install chromium` or set `SOURCE_ANYTHING_BROWSER_PATH` to an existing Chromium/Chrome binary. Headless Linux may still need system libraries. Those errors include the install hint rather than downloading anything.
- **Obscura differences:** Obscura is an independent engine; media/Web APIs and long-tail CSS may behave differently from Chromium. Its eval-based capture has DOM data plus resource-timing URLs, without response Content-Type/size, so tiny-file filtering there relies on URL/path heuristics and non-media URLs without media extensions are not captured. Its default private-network blocking applies. Only the normal non-stealth build is supported.
- **Cost:** an optional backend can be a large download and rendering uses CPU, memory and bandwidth (the page itself loads as in a browser; `sa.py` does not fetch response bodies twice). Use `--render` only for pages where static extraction misses, not as a default.
- **Tests:** the unit suite mocks both adapters and never requires Playwright, Obscura, or network access. A live render smoke test is optional and only practical where a backend is already installed.

Source Anything records licence signals and provenance; it is not legal advice and grants no licence. You are responsible for verifying rights and complying with site terms and applicable law when using anything it finds. Full statement: [DISCLAIMER.md](../DISCLAIMER.md).

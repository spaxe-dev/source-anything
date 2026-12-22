# Download reliability and editor-ready output

How `sa.py download` and `sa.py find --download` fetch files without leaving broken `.part` files, surprise oversized downloads or codecs an editor cannot use. Examples run from the repository root.

**Responsibility:** This page describes download mechanics only. Source Anything records licence signals and grants no licence; the user is responsible for rights, permissions, platform terms and compliance (see [DISCLAIMER.md](../DISCLAIMER.md)). Reliability features are not access controls and do not bypass DRM, paywalls, logins, rate limits or bot challenges — stop at those and use another source.

## 1. Flags

| Flag | `download` default | `find` default | What it does |
|---|---|---|---|
| `--max-height N` | `1080` | `1080` | Cap for yt-dlp video selection (clamped to 144–4320). Same default on both commands. |
| `--max-mb N` | `0` (off) | `0` (off) | Reject files larger than N MB on every path (direct and yt-dlp); remove output and partials. Same default on both commands; `0` = unlimited. |
| `--max-duration SECONDS` | `0` (off) | `1800` | Reject videos longer than this; remove output and partials. `0` disables the limit. The defaults differ on purpose (see below). |
| `--total-mb N` | — | `500` | `find` auto-download total budget across YouTube/open/research picks (projected before fetch, actual bytes counted afterwards); `0` = unlimited. Explicit `download` has no total cap and stays unlimited unless `--max-mb`/`--max-duration` is set. |
| `--min-height P\|auto` | — | `auto` | `find` auto-selection source-height gate (auto = 1080px modern, 480px archive/historical or archive sources); applies to `--download` and `--download-open`; explicit `P` overrides and `0` disables. Explicit `download` is not gated. |
| `--dry-run` | — | off | `find` plans auto-download selections with projected sizes, pick reasons and skip reasons without downloading media, writing files/manifests, or cleaning stale partials. JSON adds `dry_run`, `plan`, `projected_total_bytes`/`projected_total_mb`, `budget`. |
| `--archive` | — | off | Treat the query as archive/historical for `find` defaults (auto `--min-height` 480px; open ranking original-source preference). |
| `--section START-END` | off | off | Fetch only a time range. Native partial engines cover progressive MP4/MOV, HLS VOD and static DASH SegmentTemplate; other formats use yt-dlp + ffmpeg. `--max-duration` checks the clip length. |
| `--source-page URL` | off | — | Provenance page URL for an explicit direct asset: records `origin_page`/`page_title`, fetches page title/licence evidence (Commons File pages use the MediaWiki extmetadata API; other pages use bounded static HTML extraction), and merges page-level signals as secondary evidence without overwriting platform/media primary signals. Exclusive to explicit downloads; it never refuses a download over its licence signal. |
| `--transcode h264` | off | off | Re-encode a downloaded video to H.264/AAC MP4 when it is not already editor-ready; needs ffmpeg and ffprobe. |
| `--no-contact-sheet` | off | off | Skip automatic post-download real-frame extraction/contact sheets and mechanical pixel checks (on by default when ffmpeg + ffprobe are on PATH). Evidence can be generated later with `sa.py preview`. |
| `--embedded` | off | — | Parse page HTML for embedded/direct media instead of letting yt-dlp handle the page first. |
| `--limit N` | `1` | — | With `--embedded`, download up to N candidates. |
| `--angle TEXT` / `--shot TEXT` | — | — | Optional labels stored as `angle` / `shot` on each downloaded entry (manual/research downloads); shown in `CREDITS.md`. |
| `--project-name TEXT` | — / first item's title | subject | Top-level `project` in `sources.json`. An existing manifest `project` is kept unless this flag is passed. |
| `--no-install` | off | off | Never auto-install yt-dlp. |

**Why the duration defaults differ.** `find` downloads a batch automatically, so it defaults to an 1800 s guardrail to avoid pulling multi-hour streams unattended. `download` takes an explicit URL, so its duration limit is off (`0`) by default: changing that default would download-then-delete, or reject before download, normal full-length files that a user explicitly asked for. Both commands accept `--max-duration 0` (unlimited) or any explicit value, so you can align them per run: `find ... --max-duration 0` or `download ... --max-duration 1800`. `--max-height` (1080) and `--max-mb` (0 = unlimited) are identical on both commands.

`find` skips YouTube/open/research candidates whose listed duration is already over `--max-duration` and falls through to the next candidate; skipped candidates are reported (see section 11), never silently dropped. `download` takes an explicit URL, so its duration limit is off unless you set it. `find` keeps the 1800 s default for all intents rather than applying intent-sensitive duration defaults: the total byte budget (`--total-mb`, default 500 MB) and per-file projection now guard against multi-hour picks, while `--max-duration 600` (or another explicit value) remains the predictable override for news/event or b-roll batches.

```bash
# Editor-ready 1080p YouTube download with a 10 minute guardrail
python3 skills/source-anything/scripts/sa.py download "URL" --out footage/clip --max-height 1080 --max-duration 600 --max-mb 250

# Convert a WebM/VP9 source to H.264/AAC MP4 during download
python3 skills/source-anything/scripts/sa.py download "https://example.org/b-roll.webm" --out footage/b-roll --transcode h264
```

## 2. Editor-ready format selection (yt-dlp)

When `ffmpeg` is on `PATH`, `sa.py` merges adaptive streams with `--merge-output-format mp4` and tries these format selectors in order (with `H` = `--max-height`):

1. `bv*[height<=H][vcodec^=avc1][ext=mp4]+ba[acodec^=mp4a][ext=m4a]` — H.264 video + AAC audio, both in MP4/M4A.
2. `bv*[height<=H][vcodec^=avc1]+ba[acodec^=mp4a]` — H.264 + AAC in whatever containers the site offers (merged into MP4).
3. `bv*[height<=H][vcodec^=avc1]+ba` — H.264 video + best available audio.
4. `bv*[height<=H][ext=mp4]+ba[ext=m4a]` — the previous v0.2.1 MP4/M4A selector (may be VP9/AV1 in MP4).
5. `bv*[height<=H]+ba` — best video + best audio.
6. `b[height<=H]` — best single file under the height cap.
7. `b` — best single file, ignoring the height cap as a last resort.

The chain is a safe fallback: if a site has no H.264/AAC formats, yt-dlp moves to the next selector after `/` and downloads what exists. The file is never silently mislabelled — see section 3.

**Trade-off:** H.264 is preferred over resolution. A site that only offers H.264 at 360p while VP9/AV1 goes to 2160p will yield the H.264 format up to `--max-height`, because that is what most editors can cut without a proxy. If you need the higher-resolution source instead, convert it afterwards with `--transcode h264` or re-encode it in your editor.

**Without `ffmpeg`:** the selector is unchanged from v0.2.1: `b[height<=H][ext=mp4]/b[height<=H]/b`. yt-dlp picks one progressive file up to the height cap; it cannot merge separate video and audio, cannot prefer H.264, cannot use `--section` on the yt-dlp path and cannot transcode. Native partial MP4/MOV and HLS engines still work with keyframe/segment-aligned output (see section 6). Many sites only offer 720p as a single MP4; higher resolutions are often adaptive-only.

## 3. Codec reporting and the manifest

When `ffprobe` is available, every downloaded audio/video file is probed after it lands (and again after `--transcode`). Manifest entries gain these fields when available:

| Field | Meaning |
|---|---|
| `video_codec` | First video stream `codec_name`, e.g. `h264`, `vp9`, `av1`, `hevc`. |
| `audio_codec` | First audio stream `codec_name`, e.g. `aac`, `opus`, `mp3`. |
| `container` | Normalised format: `mp4`, `mov`, `webm`, `matroska`, `ogg`, `mpegts`, etc. |
| `editor_ready` | `true` when the file is an MP4 with H.264 video and AAC audio (or MP4/AAC for audio-only files). |
| `codec_note` | Present only when `editor_ready` is `false`; e.g. `not editor-ready H.264/AAC MP4 (video=vp9, audio=opus, container=webm)`. |
| `resumed_from_bytes` | Direct downloads only: byte offset resumed from an existing `.part`. |
| `transcode` / `transcode_source` / `transcode_failed` | Set when `--transcode h264` was requested; see section 4. |
| `angle` / `shot` | Optional labels (`find` sets `angle`; `download --angle/--shot` sets both) kept on every entry shape (null when unset). |
| `origin_page` / `page_title` | Origin page context for direct/CDN/research media, `--source-page`, and Wikimedia Commons extmetadata (derived `File:` page URL and page title); human-readable title and origin host are used for `title`/`publisher` when the media URL itself only has a filename or CDN host. |
| `source_page_error` | Present when `--source-page` or automatic Commons page-metadata fetch failed; the explicit download is kept and its primary signal recorded. |
| `visual` / `contact_sheet` / `needs_visual_review` | Real-frame evidence produced after download when ffmpeg + ffprobe are available: `visual.evidence_type` (`video_frames`/`image`/`unavailable`), `contact_sheet` (relative `previews/<slug>-<hash>/contact-sheet.jpg`), frame timestamps, sheet hash, decoded `media`, `mechanical` pixel checks, warnings and `review` verdict. Pending until `sa.py review`. |

`duration` is also read from `ffprobe` (falling back to yt-dlp metadata for yt-dlp downloads). Images (`.jpg`, `.png`, `.webp`, `.gif`, `.tif`, `.svg`, etc.) are not treated as video and get no codec fields.

When `editor_ready` is `false`, `sa.py` prints a warning to stderr, the markdown report shows `codecs: … — warning: …`, and the manifest keeps the actual values so the edit can decide whether to transcode, proxy or re-source. `CREDITS.md` also lists the visual contact sheet and pending/reviewed status. The fields are recorded even if the file came from a direct URL or an open archive, so a VP9 WebM from Wikimedia or an AV1 MP4 from YouTube is visible before import.

### Automatic visual evidence after downloads

After each successful file lands (direct, yt-dlp, embedded, open-source or partial), `find` and `download` invoke `visual.build_visual_evidence` when both `ffmpeg` and `ffprobe` are on `PATH`. With defaults this samples six frames (3×2 grid) into `<out>/previews/<slug>-<hash>/frame-01.jpg…` plus `contact-sheet.jpg`, probes decoded resolution/duration/codecs, runs mechanical pixel checks (black frames, low detail, near-static sequence, letterbox/pillarbox bars) and measures each frame's detail/entropy/Laplacian/signature. Near-duplicate (signature distance <=10.0) and severe blank frames are dropped from the sheet (recorded in `visual.dropped_frames`, with warnings), low-information kept frames are warned, and similar kept pairs are reported in `visual.same_shot_pairs` (distance <=18.0) with a warning; at least one frame remains. The manifest entry gets a `visual` object and top-level `contact_sheet`; `needs_visual_review` stays `true` until an agent/person opens the sheet and records `sa.py review ... --verdict pass|reject|uncertain`. Images get one still frame with `evidence_type: "image"`. If ffmpeg/ffprobe are missing, extraction fails, or the file is unreadable, the entry records `visual.evidence_type: "unavailable"` with the error and the download still succeeds. Use `--no-contact-sheet` to skip this step; `sa.py preview FILE --out <out>` regenerates/attaches evidence later. See [verification.md](verification.md) for the schema, preview flags and `review` behavior.

### Incremental, atomic provenance

`find` and `download` write provenance after **each successful download**, not once at the end:

- `write_manifest` reads the existing `<out>/sources.json`, appends the new entry or updates the existing entry for the same `file` (so retries, re-writes and re-downloads never duplicate a file entry, and hand-added fields such as `shot`/`beat`/`attribution` survive), then writes `sources.json` and regenerates `CREDITS.md` atomically (temp file + `os.replace`).
- A killed, timed-out or failed later URL therefore leaves valid `sources.json`/`CREDITS.md` covering every file that already completed; no 0-byte/partial manifest is left and `CREDITS.md` is regenerated each time.
- Manifest updates are keyed by `file`. Re-downloading something that maps to the same filename updates that entry in place (hand-added fields survive). A collision-suffixed file is a **new asset**: for example, re-running `download URL --section START-END` when the clip name already exists writes `name (2).mp4` and appends a second manifest asset instead of overwriting or merging with the first section clip. Remove or rename the earlier file if you want the next run to reuse that filename.
- Existing top-level fields are preserved. `project` defaults to the subject for `find` (or `--project-name`) and to the first downloaded item's readable title for `download`; the output folder basename is only a last-resort fallback. Explicit `--project-name` overrides; otherwise an existing manifest `project` is kept.

### Filenames

Generated yt-dlp filenames are normalized after download: fullwidth lookalike punctuation (`：`, `｜`, `？`, `＊`, `＂`, etc.) and awkward Unicode punctuation fold to readable ASCII (`Dune： Part Three ｜ Official Trailer [id].mp4` → `Dune - Part Three - Official Trailer [id].mp4`), while non-Latin letters stay intact. Extensions are preserved. If the normalized name already exists, ` (2)`, ` (3)`, … is added instead of overwriting. Direct-download names remain the deterministic `<slug>-<sha1(url)[:10]><ext>` form (section 5).

Example manifest entry (YouTube, merged H.264/AAC MP4):

```json
{
  "file": "Clip title [ID].mp4",
  "method": "yt-dlp",
  "bytes": 500865,
  "duration": 17.694,
  "video_codec": "h264",
  "audio_codec": "aac",
  "container": "mp4",
  "editor_ready": true
}
```

## 4. `--transcode h264` (optional, off by default)

`--transcode h264` runs after a successful download (yt-dlp, embedded, open-source or direct) when `ffprobe` says the file has a video stream and is not editor-ready:

- Requires **both** `ffmpeg` and `ffprobe`; otherwise the command fails before downloading.
- ffmpeg maps the first video stream and optional first audio stream and encodes `libx264` (`-preset fast -crf 18 -pix_fmt yuv420p`) plus `aac` at 192 kbit/s, with `-movflags +faststart`.
- Output is written to a temporary `.h264.tmp.mp4` next to the original, probed with `ffprobe`, and only then replaces the original (`clip.webm` becomes `clip.mp4`; an `.mp4` source is replaced in place). The original is deleted only after verification.
- The manifest records the new codecs, `"transcode": "h264"`, and `"transcode_source"` with the original `video_codec` / `audio_codec` / `container`.
- If ffmpeg is missing an encoder, times out or the output fails verification, the download is kept as-is, the warning is still printed, and the manifest records `"transcode_failed"`. The command does not treat the file as H.264.
- A silent video still has no audio stream after transcoding; it is reported with `audio=none` rather than hidden.
- Images and audio-only files are not transcoded (audio-only MP4/AAC is already flagged `editor_ready`).

Transcoding is a lossy re-encode and can take minutes on long footage. It changes the container/codecs, not ownership: licence signals and the user's responsibility are unchanged.

## 5. Direct downloads: resume, retries, caps and cleanup

### Interrupts, partial cleanup and incremental state

`sa.py` installs SIGINT/SIGTERM handlers for CLI commands (converting signals to `SourceAnythingInterrupted`, a `KeyboardInterrupt` subclass). Active partials are removed on interrupt: direct downloads delete their `<file>.part`, yt-dlp removes files created during the interrupted attempt, and native partial engines remove their temp files in `finally` blocks. Removed active partial filenames (relative to the output directory, e.g. `clip.mp4.part`) are recorded by the downloader and merged into `partial_files_cleaned`, alongside any remaining stale partial artifacts cleaned by the recursive bounded sweep (depth 4, 5000 files); previously reported names are preserved across state updates. `find` writes `<out>/find-state.json` atomically before each download attempt and after each completed/failed download (state, subject, active download, completed `downloads`, errors/skips/notes, projected/actual budget, manifest/credits path, `partial_files_cleaned`); on interrupt it drains the active-partial records, cleans remaining recursive `.part`/fragment artifacts, updates the state to `state: "interrupted"` with `signal`/`signal_name`, and prints the partial JSON to stdout (so a redirected `find.json` is valid JSON, not empty) before exiting with 128+signal. `download` writes `<out>/download-state.json` the same way after each completed file and on interrupt, with the same active-partial names in `partial_files_cleaned`. `find --dry-run` does not remove or clean stale partials and does not report them as cleaned. Completed files remain in `sources.json`/`CREDITS.md`; `run_find` itself still propagates `KeyboardInterrupt` to callers/tests.

### Deterministic filenames and `.part` files

Direct media is saved as `<slug>-<sha1(requested_url)[:10]><extension>` where the slug comes from `title` (embedded/open results) or the requested URL's path stem, and the extension comes from the response `Content-Type` (falling back to the URL suffix, then `.mp4`). The digest uses the URL you passed, not the redirect target, so rotating/signed CDN redirects still map to the same `.part` file. Active downloads live in `<final-name>.part`.

### Range resume

Before each request, `sa.py` looks for a non-empty `.part` matching that deterministic name:

- **Existing partial + server supports ranges → HTTP 206:** the request sends `Range: bytes=<part-size>-`. The 206 response is accepted only if `Content-Range` starts at the same offset; `sa.py` also checks the existing `.part` starts with valid media (not an HTML error page), checks `Content-Range` total and `Content-Length` against `--max-mb`, then appends.
- **Server ignores Range → HTTP 200:** the response is treated as a full file from byte 0. The `.part` is overwritten, never appended, so the result is not doubled or corrupted.
- **HTTP 416 Range Not Satisfiable:** if `Content-Range: bytes */TOTAL` matches the `.part` size exactly, the partial is already complete: its first bytes are validated, the size cap is checked, and it is moved into place without refetching the body. Any other 416 (stale, larger, smaller or unknown total) discards the partial and restarts once without a Range header.
- A corrupt or zero-byte `.part` is discarded and the download restarts fresh. For explicit `sa.py download`, a `.part` left by a killed process or earlier interrupted run is picked up the same way (resume). `find` auto-download runs (any `--download`/`--download-open`/`--download-research` count > 0) clean stale `.part`/`.ytdl`/fragment files **recursively** at the start (bounded to depth 4 and 5000 scanned files; symlinks skipped), including nested paths such as `frag/chunk.part`, so an interrupted find does not resume a half-clip; `--dry-run` and download-less planning runs (`find` with all download counts 0) do not clean anything. SIGINT/SIGTERM handlers also delete active partials for direct, yt-dlp, embedded and native partial paths before re-raising/exiting, and report the removed relative names in `partial_files_cleaned`.

### Direct upload provenance and `--source-page`

Direct `upload.wikimedia.org` downloads derive their Commons `File:` page URL from the upload path (`/wikipedia/commons/a/ab/Name.webm` or `/wikipedia/commons/thumb/...`, with percent-encoding decoded), fetch `action=query&titles=File:...&prop=imageinfo&iiprop=extmetadata` from the public MediaWiki API (policy-compliant User-Agent, bounded timeout/retries/size; no keys/cookies), and record `publisher: "Wikimedia Commons"`, creator from `Artist`/`Credit` (HTML stripped), `origin_page`, `page_title`, `license_url` when present, and page-level/underlying-work rights evidence (`license_source: wikimedia:extmetadata`, parsing `LicenseShortName`, `UsageTerms`, `Copyrighted`, `Artist`, `Credit`, `LicenseUrl`). If the asset already has a media/platform primary signal, the Commons page signal is kept secondary; if not, the page-level signal is the best available primary — always with page-level scope and a not-clearance caution. API failure records `source_page_error` and never discards the downloaded file.

For any other direct asset (or a page supported by yt-dlp/partial downloads), pass `sa.py download URL --source-page PAGE_URL`. The flag validates an http(s) URL, fetches the page title and page-level licence evidence once, threads `origin_page`/`page_title` through direct, native-partial, yt-dlp and embedded paths, and merges page-level signals as secondary to any existing platform/media primary. Explicit downloads remain allowed for every licence signal; the page evidence is recorded for the user to verify.

### Policy-compliant User-Agent and Wikimedia reliability

Direct media requests and Wikimedia Commons metadata API calls use a descriptive, policy-compliant User-Agent, never a spoofed browser string: `source-anything/<version> (media sourcing CLI; +https://github.com/spaxe-dev/source-anything)`. Set `SOURCE_ANYTHING_CONTACT="you@example.org"` to include a contact (recommended for Wikimedia or heavier archive use), or override completely with `SOURCE_ANYTHING_WEB_UA` (media requests) / `SOURCE_ANYTHING_UA` (generic requests). Wikimedia metadata requests are bounded (short timeout, at most 2 retries, response size cap) and use no keys or cookies. The agent still stops at real rate limits: no identity rotation, cookie tricks, stealth or browser impersonation.

### Bounded retries with backoff and Retry-After

Transient failures are retried up to **3 times** (4 attempts total) with exponential backoff `0.5s, 1s, 2s`, capped at 8s between waits (`DIRECT_RETRIES`, `DIRECT_BACKOFF`, `DIRECT_MAX_BACKOFF`; library callers can pass `retries=` / `backoff=` to `download_direct`, and `backoff=0` disables exponential backoff/jitter in tests). Transient means:

- connection, DNS, timeout or socket errors before or during the body;
- a response body that ends before its declared `Content-Length` or `Content-Range` total (the partial bytes written so far are kept for the retry, which resumes with Range if the server allows it);
- HTTP `408`, `425`, `429` and `5xx` statuses.

Rate-limit handling:

- HTTP `429`/retryable responses with a numeric or HTTP-date `Retry-After` honour that wait (bounded by `DIRECT_MAX_RETRY_AFTER = 30s`) plus small random jitter (up to 20% of the wait, capped at 1s) so retries do not stampede.
- If the server asks for a wait longer than 30s, the download **stops immediately** without sleeping or retrying and raises a clean `DirectDownloadError` (`HTTP 429 … rate limited; Retry-After Ns — server asked to wait Ns, above the 30s retry cap; not retrying to respect rate limits…`). Partial files are removed.
- `429` without `Retry-After` uses bounded exponential backoff with jitter. If retries are exhausted the error says the URL is still rate limited and suggests waiting rather than retrying aggressively.
- Wikimedia direct media (`upload.wikimedia.org`) therefore no longer fails with a spoofed Chrome User-Agent; combine the descriptive UA with `SOURCE_ANYTHING_CONTACT` and wait between runs if Wikimedia throttles. The tool never works around a 429.

Non-retryable client errors (`404`, `410`, `400`, `401`, `403`, `406`, `451`, other `4xx`) fail immediately. When a direct URL is handled in auto mode, only `400`, `401`, `403`, `406` and `451` may fall back to yt-dlp (for hotlink-protected media); size, duration and rate-limit limit errors never fall back.

### Cleanup on every failure

A failed direct download removes its `.part` file for non-retryable HTTP errors, HTML/text error bodies, empty files, `--max-mb` violations, `--max-duration` violations, finalize errors and exhausted retries. Partials are kept only *between* retries of the same call so resume can work; if the call ultimately fails, nothing half-written is left in the output folder. A `--max-duration` rejection on a finalized direct file removes that file as well.

### Size and duration caps on direct paths

- `--max-mb` is checked against `Content-Length` before writing, against `Content-Range` total and `existing-part-size + Content-Length` when resuming, and against bytes actually written for chunked responses with no length. The cap always counts the whole file, including already-resumed bytes. Any violation raises `DirectDownloadError` and cleans partials.
- `--max-duration` on a direct URL is enforced with `ffprobe` after the file is assembled: if the media duration exceeds the limit, the file is removed and `DurationLimitError` is raised. Without `ffprobe`, direct duration cannot be measured before or after download, so the direct limit is not enforced (the download still succeeds and the manifest has no codec/duration fields).

## 6. Native partial section downloads (`--section`)

`sa.py download URL --section START-END` first tries the native time-range engines in `scripts/partial.py` for direct media URLs and HLS/DASH manifests. They fetch only the bytes/segments needed for the interval instead of downloading the full source first; yt-dlp + ffmpeg remain the fallback for other formats and for profiles the native engines do not support. No cookies, logins, DRM keys or access-control bypasses are used.

| Input | Native engine | What is fetched | Output |
|---|---|---|---|
| Progressive MP4/MOV (`.mp4`, `.m4v`, `.mov`), HTTP Range supported | `native-mp4` | HTTP Range preflight, top-level box scan, `ftyp` + `moov` (at start or end), and only the selected video/audio sample byte ranges. Sample tables (`stts`, `ctts`, `stss`, `stsc`, `stsz`, `stco`/`co64`) drive time-to-byte mapping; simple one-entry edit lists are mapped, complex edit lists fall back. | Rebuilt valid MP4 containing only selected samples (`--transcode h264` / exact trim can re-encode with ffmpeg). |
| HLS VOD playlist (`.m3u8`) | `native-hls` | Playlist (master variant selection honours `--max-height`), one `EXT-X-MAP` init segment when present, and only segments overlapping the section (including `BYTERANGE` slices). | Concatenated fMP4/TS; with ffmpeg, remuxed/exactly trimmed MP4. Without ffmpeg, segment-aligned raw `.ts`/`.mp4`. |
| Static single-Period DASH MPD (`.mpd`) | `native-dash` | MPD, selected video/audio `SegmentTemplate` init and only overlapping segments (SegmentTimeline or `@duration` templates; `$Number$`, `$Time$`, `$RepresentationID$`, `$Bandwidth$`, optional `%0Nd`). | ffmpeg muxes/trims selected tracks into MP4 (ffmpeg required for DASH). |
| Other direct containers (WebM, MKV, `.ts`, …), fragmented progressive MP4, no HTTP Range, HLS live/encrypted playlists, DASH dynamic/SegmentBase/SegmentList/DRM, complex edit lists | legacy yt-dlp + ffmpeg fallback (or clear error) | Falls back to the existing yt-dlp path, which may transfer more data. | yt-dlp output as before. |

**Keyframe/segment alignment vs exact cuts.** Native MP4 selection starts at the video sync sample at or before the requested start (audio is trimmed to that timeline); native HLS selection includes whole overlapping segments; native DASH includes whole overlapping segment boundaries. With `ffmpeg` available, an exact re-encode (`libx264`/`AAC`, fast preset) trims the already-fetched partial clip to the requested start/end when boundaries differ by more than 0.01 s (MP4/start or end; HLS/DASH segment alignment); when the boundaries already align, the clip is kept/remuxed without re-encoding. Without `ffmpeg`, MP4/HLS clips are keyframe/segment-aligned with pre-roll recorded and a `section_warning`. HLS fMP4/TS output without ffmpeg is raw segment concatenation and may retain original timestamps; install ffmpeg for a normalized MP4.

**Manifest fields added for partial downloads:**

| Field | Meaning |
|---|---|
| `section_engine` | `native-mp4`, `native-hls` or `native-dash`. yt-dlp fallback entries keep `method: "yt-dlp"` and do not set this field. |
| `method` | `partial-mp4`, `partial-hls` or `partial-dash` for native downloads. |
| `section_bytes_transferred` / `section_requests` | Actual payload bytes received and HTTP requests made by the native engine (includes manifests, init segments, moov and selected ranges). |
| `section_aligned_start` / `section_aligned_end` | Actual source-time boundaries of the delivered clip (requested boundaries when exact). |
| `section_exact` | `true` when the clip matches the requested interval within tolerance or was exactly trimmed; `false` for keyframe/segment-aligned output. |
| `section_keyframe_aligned` / `section_pre_roll` | `true` / seconds of included pre-roll when a clip is aligned to a keyframe or segment boundary. |
| `section_warning` | Present when ffmpeg was unavailable for a non-aligned request or exact trimming/remuxing failed and the aligned clip was kept. |
| `hls_variant`, `hls_segments_selected`, `hls_segments_total` / `dash_representations`, `dash_segments_selected`, `dash_segments_total` | Engine-specific selection details. |

**Safety/limits:** DRM/encrypted media (`encv`/`enca`/`sinf`/`pssh`, HLS `EXT-X-KEY`/`SESSION-KEY` with `METHOD != NONE`, DASH `ContentProtection`) raises a clear error and is never bypassed or passed to a key/cookie path. Server Rate limits use bounded retries with short `Retry-After`; long waits stop. `--max-mb` acts as a transfer cap while partial fetching and is re-checked on the output; `--max-duration` checks the final clip (probed duration or engine estimate). A failed native attempt cleans its temporary files; `--section` still rejects HTML/text/JSON error bodies and never fetches HLS/DASH manifests through the direct downloader.

## 7. yt-dlp guardrails: `--max-duration` and `--max-mb`

**`--max-duration`**:

- Without `--section`, `sa.py` passes `--match-filter "duration <=? N"` so yt-dlp rejects over-long videos from metadata before downloading (the `?` also lets videos with unknown duration through to the post-check). `--no-quiet` is passed so the skip notice is visible even though `--print` normally implies quiet mode.
- If yt-dlp skips the video or metadata reports a duration over the limit, no output is kept and `DurationLimitError` is raised with a clear message (`… longer than --max-duration Ns …`) that also says to raise `--max-duration` (with an example value based on the actual duration) or download a clip with `--section START-END` on the chosen URL. `find` records the rejection in `download_errors` and moves to the next candidate; `download` reports the error for that URL and exits non-zero when nothing was saved.
- If duration metadata was missing, `ffprobe` on the downloaded file (or the `info.json` duration when `ffprobe` is unavailable) is checked afterwards. Over-limit output, partial fragments and `.info.json` files are removed.
- With `--section START-END`, the source video may be hours long while the clip is short, so the source-duration filter is **not** applied to the source. The resulting clip's duration is checked with `ffprobe` instead; if it exceeds the limit, the clip is removed and the error raised. Without `ffprobe`, `--max-duration` cannot be verified on a section clip (use a section no longer than the limit or install `ffprobe`).

**`--max-mb`**:

- Passed to yt-dlp as `--max-filesize` (for example `250M`) for an early rejection, and always re-checked on the final output. This catches merges whose combined video+audio size is over the cap, formats with unknown size metadata, and fake/custom downloaders.
- On violation the final file and any newly created fragments are removed and `DownloadLimitError` is raised with guidance to raise `--max-mb` (or use `0` for unlimited) or download a shorter clip with `--section START-END` on the chosen URL. If the output name already existed before the call and yt-dlp overwrote it, the oversized output is still removed rather than left in place.

**Codecs:** yt-dlp downloads are probed with `ffprobe` after completion; see section 3. If the chosen fallback file is not H.264/AAC MP4, it is kept (the user asked for the download) with a warning and accurate manifest fields.

## 8. What still works without ffmpeg or ffprobe

| Tool state | Behaviour |
|---|---|
| `ffmpeg` absent, `ffprobe` present | Single-file yt-dlp selector only (no merge, no H.264 preference, no yt-dlp `--section`, no `--transcode`, no real-frame contact sheets; downloads record `visual.evidence_type: "unavailable"`). Native `--section` MP4/MOV and HLS still work with keyframe/segment-aligned output; native DASH and exact re-encode need ffmpeg. Direct resume/retries/caps work. Codec fields and the not-H.264/AAC warning still work; direct `--max-duration` and yt-dlp post-check still work. |
| `ffprobe` absent, `ffmpeg` present | Merged H.264/AAC preference still runs; no codec fields or codec warnings; direct `--max-duration` and `--transcode h264` unavailable; yt-dlp `--max-duration` still works from metadata/filter (not for `--section` clips). Native `--section` engines use estimated clip duration for `--max-duration`. No automatic contact sheets (`visual.evidence_type: "unavailable"`); `sa.py preview` on URLs falls back to uploader thumbnail with a warning. |
| Both absent | Direct downloads, resume, retries, `--max-mb`, yt-dlp single-file downloads and native `--section` MP4/MOV/HLS aligned clips work. No yt-dlp `--section`, no exact re-encode/DASH mux, no H.264 preference, no codec manifest fields, no direct duration check, no visual frame evidence/contact sheets (`visual.evidence_type: "unavailable"`); preview on URLs can only fetch uploader thumbnail if yt-dlp metadata is available; yt-dlp `--max-duration` uses metadata/filter only. |

`ffmpeg` and `ffprobe` are never auto-installed. Check what is available with `sa.py doctor --json`.

### `find` total budget and `--dry-run`

`find` auto-downloads (YouTube `--download`, open `--download-open`, research `--download-research`) share a default **500 MB** total budget (`--total-mb N`; `0` disables). Before fetching each selected candidate, `sa.py` projects its size in bytes: declared `size_bytes`/`filesize_bytes` metadata first, then bitrate metadata × duration, then a height-based bitrate estimate × duration (declared 480p ≈ 1000 kbps, 720p ≈ 2500 kbps, 1080p ≈ 4500 kbps, 1440p ≈ 8000 kbps, 2160p ≈ 16000 kbps). If the projection would exceed the remaining budget, the candidate is skipped with `reason: total_budget`, `limit_type: total_mb`, `projected_bytes`, `budget_used_bytes`, `budget_remaining_bytes` and a message in `budget.skips` and `download_skips` (also marked `download_skipped` on the candidate/result). Unknown durations/dimensions are not guessed: they pass with a `download_notes` entry saying the budget could not be projected. After each successful download the actual file bytes are counted so later picks see the real remaining budget. `sa.py download` (explicit URLs) has no total-budget cap and stays unlimited unless you pass `--max-mb`/`--max-duration`.

`find --dry-run` runs the same search, verification, gates, min-height checks, budget projection and pick ordering, but calls no downloader, writes no files, manifest or `CREDITS.md`, and does not remove stale partials. JSON carries `dry_run: true`, `plan[]` (source, angle, url, title, `projected_bytes`, `estimated_size_source`, pick reason/notes, height/duration), `projected_total_bytes`, `projected_total_mb` and `budget`; Markdown shows `### Dry run — projected downloads (N)` with each projected size and the budget total. Explicit `download --dry-run` is not defined; use `find --dry-run` to plan batches and inspect URLs before fetching explicitly.

## 9. Safety caps and limits

- `--max-mb` and `--max-duration` are guardrails against huge or runaway downloads, not a substitute for judgement; they apply to direct, embedded, open-source and yt-dlp paths, including limits checked after download and on the final merged file.
- Limit errors are hard stops: partial files and oversized outputs are cleaned up, and auto mode does not fall through to yt-dlp or embedded extraction to fetch the same oversized media by another route.
- If a download fails on a DRM-protected, login-gated or challenged item, stop there and use another source. `sa.py` has no cookie extraction, client spoofing or challenge solving.
- None of these mechanics grant reuse rights. Record licence signals in `sources.json`, verify them at the source, and let the user decide on clearance and intended use.

## 10. Quick verification

```bash
# Codec and container check after a download
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height:format=format_name,duration -of default=nw=1 footage/clip/*.mp4

# Decode check (silence means the file decodes)
ffmpeg -v error -i footage/clip/*.mp4 -f null -

# Manifest codec fields
python3 -c 'import json; print({k: v for k, v in json.load(open("footage/clip/sources.json"))["assets"][0].items() if "codec" in k or k in ("container", "editor_ready", "resumed_from_bytes", "transcode")})'

# Real-frame contact sheet + pixel checks, then record your visual verdict after viewing the JPEG
python3 skills/source-anything/scripts/sa.py preview footage/clip --out footage/clip --json
python3 skills/source-anything/scripts/sa.py review footage/clip --file clip.mp4 --verdict pass --matches "checked 6 frames, right subject" --notes "no watermark or bars"

# Manifest visual evidence and review status
python3 -c 'import json; a=json.load(open("footage/clip/sources.json"))["assets"][0]; print(a.get("contact_sheet"), a.get("visual", {}).get("evidence_type"), a.get("visual", {}).get("review"))'

# Offline test suite (local HTTP servers and fake yt-dlp/ffmpeg scripts)
python3 -m unittest discover -s tests -v
```

## 11. Retries, error summaries, limit reporting and login URLs

### yt-dlp transient retry

`download_via_ytdlp` (used by `find`, `download` and embedded/iframe candidates) gives a failing yt-dlp run **one bounded automatic retry** (`YTDLP_TRANSIENT_RETRIES = 1`) after a short backoff (`YTDLP_RETRY_BACKOFF = 1.0` s) when the failure looks transient:

- HTTP `403`, `408`, `425`, `429` or `5xx` errors (for example `unable to download video data: HTTP Error 403: Forbidden`);
- connection/timeout/reset/DNS/incomplete-read network errors.

The retry is logged (`[sa] yt-dlp transient failure (...); retry 1 in ...s ...`), partial files from the failed attempt are cleaned before retrying, and `find` then falls through to the next candidate if it still fails. Login/bot-challenge ("Sign in to confirm…"), unsupported-URL, unavailable/private/DRM, format-unavailable and similar permanent errors are not retried. The final exception keeps the concise last yt-dlp error.

### Concise errors and verbose diagnostics

- Errors reported by `find`/`download`/`inspect` (including `download_errors` and markdown "Notes and errors") are single-line summaries by default; yt-dlp tracebacks, `File "…"` frames and multi-line chains are stripped and the final `ERROR:` line is kept.
- Set `SOURCE_ANYTHING_VERBOSE=1` (or `true`/`yes`/`on`) to print the raw yt-dlp stderr, underlying error detail and tracebacks to stderr for debugging. Default output stays concise; CLI JSON error messages stay one line either way.
- Repeated research-page errors (for example `no direct media … --render (… pip install playwright …)` on nine inspected pages) are grouped in `find` output/JSON into one entry with the full install guidance once, a `count`, and the affected `urls`; the `research.errors` list keeps the individual per-page entries.

### Limit reporting in `find`

When a candidate is skipped or rejected by a cap, `find` reports it clearly instead of dropping it silently:

- `payload["limit_skips"]` lists every skipped/rejected candidate with `source`, `angle`, `url`, `title`, `duration`, `limit`, `limit_type` (`max_duration` / `max_mb`), `reason` (`duration_limit` / `size_limit`), `message` and (for pre-download duration skips) `suggested_max_duration`.
- The same entries appear in `payload["download_errors"]` and in the "Notes and errors" section, and the candidate object in `angles` carries `download_skipped` with the reason so markdown candidate listings show `download skipped: …`.
- Every skip/limit error suggests raising the relevant cap (`--max-duration`, with an example value above the actual duration, or `0` for no limit; `--max-mb` or `0` for unlimited) or downloading a clip with `--section START-END` on the chosen URL.

### Login, sign-in, account and challenge URLs

Candidate URLs that look like login/sign-in/account/challenge pages (for example `accounts.google.com/ServiceLogin`, `/v3/signin`, `/login`, `/oauth2/authorize`, `challenges.cloudflare.com`) are **skipped and reported**, never followed:

- `inspect` filters them out of `candidates`, lists them in `skipped_candidates`, and notes when only login URLs were found; markdown reports `Skipped login/challenge candidate(s)`.
- `download_embedded_page` skips them in embedded/iframe candidates (logging which URLs were skipped), raises with a clear login/challenge message when nothing else is left, and `download_any` rejects a login/challenge URL directly before trying yt-dlp or fallbacks.
- This is a skip, not a bypass: Source Anything has no cookies, client spoofing, stealth, challenge solving or login automation.

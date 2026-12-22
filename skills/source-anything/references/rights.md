# Licence signals and provenance

Not legal advice. Source Anything records licence signals and ownership facts so nothing gets mislabelled and every file has a receipt. It does not gatekeep, refuse or enforce: the tool fetches what the user asks for, writes down what the source page says, and the user decides whether to use, credit, license, embed or replace an asset. The user is solely responsible for clearance and compliance. Full statement: [DISCLAIMER.md](../DISCLAIMER.md).

Licence signals can be incomplete, stale or wrong, and **scope matters**: a Creative Commons link in a page footer is not proof that the YouTube video embedded on that page is CC-licensed. Source Anything therefore records structured signals — normalized identifier, scope, confidence, source, reason, URL and raw text — instead of a bare string. These remain recorded signals, never legal clearance or permission.

## 1. Three signal tiers

| Signal | Meaning | Typical licences | What to record and tell the user |
|---|---|---|---|
| **A — Open** | Can be used and modified, including commercially, with at most a credit line | CC0, Public Domain Mark, public domain, Pexels/Pixabay/Unsplash licences, Mixkit Free, Coverr Free, NASA/US-government works (with exclusions) | Source, licence name/URL and any credit line. |
| **B — Conditional** | Usable only if conditions match the output | CC BY (credit), CC BY-SA (share-alike), editorial-use-only, official press-kit terms, platform embeds, stock with no-endorsement/no-resale rules | Credit line, licence URL and the condition that may affect the user's intended use. |
| **C — Flagged** | No usable licence found, or explicitly restricted; clearance likely needed | © all rights reserved, league/broadcaster match footage, film/TV/game clips, music, fan scene packs, "no copyright" claims without proof, standard YouTube licence, unknown licence | Owner/publisher, source URL, why it is flagged, and the likely licensed route if the user wants a cleared copy. |

**Unknown licence = flagged as C.** "Found on Google", "free download site", "credit to owner" and "no copyright" are not licences. Being flagged as C is information for the user, not a prohibition: the toolkit still finds, downloads and credits the asset, and the user makes the final call. Tiers are hand-off shorthand; the structured fields below are the receipt.

### Quick decisions

| Term you see | Commercial edit? | Modify/crop? | Credit? | Signal and note for the user |
|---|---|---|---|---|
| CC0 / Public Domain Mark | Yes | Yes | Not required | A |
| Public domain (author dead 70+ years, US federal work) | Usually | Usually | Not required | A, after checking edge cases. A bare "public domain" claim is not the Public Domain Mark identifier. |
| CC BY 4.0 | Yes | Yes | Required, plus link and indication of changes | B |
| CC BY-SA 4.0 | Yes, but derivatives must be shared under the same licence | Yes, with share-alike | Required | B — share-alike can attach to the edit; flag for client work |
| CC BY-NC / NC variants | **No** (non-commercial only) | Yes | Required | Flagged for ads, sponsored or monetised promotional work; fine for non-commercial use |
| CC BY-ND / ND variants | Yes under the licence | **No derivatives** (trimming/cropping/overlaying can count) | Required | Flagged for video editing unless the rights holder gives permission |
| CC BY-NC-ND | No | No | Required | Flagged for any edited or commercial output |
| Editorial use only | News/commentary/education only | Sometimes | Required | B for editorial output; not a fit for ads or brand films |
| "Free for personal use" | No | Varies | Varies | Flagged for client or brand work |
| Standard YouTube licence / no licence field | Platform terms only; not a reuse licence | Platform terms | Not a reuse licence | C — record as `standard YouTube licence / not detected`; embed/link or clear it |
| No licence statement | Unknown | Unknown | Unknown | Flagged as C until the user verifies with the rights holder |

## 2. Structured licence signals

`skills/source-anything/scripts/licensing.py` builds the signal layer used by `embed.py` and `sa.py`. It reads five kinds of evidence:

- **HTML** (embedded pages and `sa.py inspect`):
  - explicit `<link rel="license">`, `<a rel="license">` and `<meta name="license">` (also `property="license"` / `itemprop="license"`);
  - JSON-LD `license` — `media-level` when attached to a `VideoObject`/`MediaObject` node, `page-level` on `WebPage`/`CreativeWork` and other page nodes;
  - **source-page rights evidence**: Wikimedia Commons licence/PD templates (`class="licensetpl"` templates, licence/PD statements on Commons pages), Library of Congress rights statements (`No known restrictions on publication`, `No known U.S. copyright restrictions`, etc., including the Rights & Access section), and visible page-level licence/rights statements (Creative Commons licence names or public-domain/no-known-restrictions statements). These are recorded as `page-level` evidence for the underlying work, with `high` confidence for explicit Commons templates and LOC rights statements;
  - a low-confidence fallback for Creative Commons URLs in visible page text or plain `<a href>` links without `rel="license"` (flagged as footer text when it sits in `<footer>` or `role="contentinfo"`).
  - Scripts, styles, `<noscript>`, `<template>`, comments, image/iframe/tracker URLs and Open Graph image attributes are ignored by the fallback. JSON-LD is parsed structurally only from `application/ld+json` scripts. Page `<meta name="description">` / `og:description` metadata is scanned only for explicit rights statements (never for generic tracker/link URLs).
- **yt-dlp metadata**: the extractor's `license` and `license_url` fields, plus explicit rights statements in the uploader `description` (recorded separately as `yt-dlp:description` page-level evidence, never as the platform licence).
- **Open-source metadata**: Wikimedia Commons, Openverse, Internet Archive and NASA fields returned by `scout.py`.
- **Wikimedia Commons file-page metadata (extmetadata)**: for direct `upload.wikimedia.org` downloads, `sa.py inspect` of Commons `File:` pages (including when yt-dlp/platform metadata exists) and `download --source-page` on a Commons page, `sa.py` calls the public MediaWiki API `action=query&titles=File:...&prop=imageinfo&iiprop=extmetadata` (policy-compliant User-Agent, bounded timeout/retries/response size; no keys or cookies). It parses `LicenseShortName`, `UsageTerms`, `Copyrighted`, `Artist`, `Credit` and `LicenseUrl` (HTML stripped safely) into `page-level` signals for the underlying work with `source: wikimedia:extmetadata`, `rights_basis: underlying-work`, `license_url` when present, and `high` confidence for recognized CC/PD metadata (`medium` for free-form or `Copyrighted=False`-only metadata). `Artist`/`Credit` set the manifest `creator`; if `Artist` is only a URL, a readable name is parsed from `Credit` (e.g. `This file is from the Prelinger Archives, ...` → `Prelinger Archives`). Titles drop a leading `File:` prefix; `publisher` is `Wikimedia Commons`; `origin_page` is the derived `https://commons.wikimedia.org/wiki/File:...` page (upload paths such as `/wikipedia/commons/a/ab/Name.webm` and thumbnail paths are mapped, with URL encoding decoded). These are recorded signals, never clearance. They never overwrite a player/platform primary signal; when `find --download-open` starts from a low-confidence `open-source:wikimedia` media-level signal and Commons extmetadata provides high-confidence page-level/underlying-work evidence, the stronger page-level signal is promoted to primary and the media-level signal is kept as secondary.

### Uploader/platform licence versus underlying-work rights

A platform licence is not the copyright status of the work inside the video. A Library of Congress YouTube upload can carry YouTube's default `standard YouTube licence / not detected` (uploader/platform metadata) while the underlying 1906 film is public domain according to the Library of Congress item page or Wikimedia Commons license template. Both facts are recorded separately:

| `rights_basis` | Meaning | Examples |
|---|---|---|
| `uploader-platform` | The uploader's platform selection or platform default | yt-dlp `license`, `standard YouTube licence / not detected` |
| `underlying-work` | Source-page rights evidence about the work itself | Wikimedia Commons license/PD templates, Library of Congress rights statements, page `Public domain` statements, uploader-description rights statements, open-source item licences |
| `page` | Page-level markup/link that may describe the page rather than the media | `<link rel="license">`, `<meta name="license">`, page JSON-LD, plain CC links/footer text |
| `unknown` | Scope unclear | caller-supplied legacy values, untyped JSON-LD |

Rules:

- **Page-level signals remain secondary when player/platform metadata exists.** `_enrich_page_license`, `--source-page` enrichment, Commons extmetadata enrichment and `inspect` keep a yt-dlp platform signal or a strong open-source media-level signal as primary and add source-page rights signals to `license_signals`. Exception: a low-confidence `open-source:*` media-level primary is promoted when Commons extmetadata (or equivalent source-page context) supplies a higher-confidence page-level/underlying-work signal; the old media-level signal remains in `license_signals` and the legacy `license` string notes it as secondary. For a direct upload/download or page-hosted stream with no other signal, the page-level source-page/Commons signal may be the best available primary, always marked `scope: page-level` and `rights_basis: underlying-work` (or `page` for generic page markup).
- **Explicit downloads are always allowed regardless of licence signal.** A missing, unknown or incomplete signal is recorded for the user; Source Anything does not withhold an explicit download or gatekeep on licence. `--source-page` enriches provenance and evidence; it never blocks the download and failures fetching the source page are recorded as `source_page_error` while the file is kept.
- **Inspect and manifests surface both.** `sa.py inspect` sets the top-level `license` from the yt-dlp probe when the page has no signal (not `null`), and when both exist it shows the primary plus `Also recorded:` entries with scope, confidence, source, basis, URL and evidence. Manifest entries record `license_rights_basis` for the primary and keep every secondary signal in `license_signals`; `CREDITS.md` and download output label secondary rights as source-page/underlying-work rights rather than the uploader/platform licence.
- **Never cleared.** A page-level public-domain or LOC `No known restrictions` statement is a recorded signal, not legal clearance or permission; `license_spdx` stays `null` unless the evidence maps to Creative Commons/CC0/PDM. The user still decides and is responsible for verification.

### Scope — what the signal actually covers

| `license_scope` | Meaning | Typical evidence | What it says about the downloaded file |
|---|---|---|---|
| `media-level` | Licence metadata attached to the item/work itself | JSON-LD `license` on a `VideoObject`/`MediaObject`; Wikimedia/Openverse item licence metadata | Best available signal, but still only item metadata. Verify at the source. |
| `page-level` | Signal belongs to the source page, its template/footer, a plain link or a rights statement | Wikimedia Commons license/PD templates and page rights, Library of Congress rights statements, `<link rel="license">`, `<a rel="license">`, `<meta name="license">`, page JSON-LD, footer text, plain CC link, page description rights statements | Describes the page/underlying work, **not proof** that media embedded or streamed on it carries that licence or is cleared. Kept secondary when player/platform metadata exists. |
| `platform-metadata` | Platform/extractor metadata or generic provider guidance | yt-dlp `license` field, standard YouTube licence, NASA usage guidelines | Describes a platform record or usage page, not verified ownership or a reuse licence. Primary for a player page's uploader/platform selection; it does not tell you the underlying work's copyright status. |
| `unknown` | No licence signal, or evidence with unclear scope | no signal detected; JSON-LD `license` on an untyped node | Nothing established. |

Rules that follow from scope:

- **Page-level and footer signals stay page-level.** They are recorded with the caution in `license_reason` and are never upgraded to `media-level`.
- **Embedded players never inherit the page's licence.** On a page with an external player iframe (YouTube, Vimeo and other known players), the page-level signal is kept as a secondary entry in `license_signals`; it does not replace or outweigh the embedded player's own yt-dlp/platform metadata or "not detected". A CC BY 4.0 link on a page that embeds a YouTube video does **not** make that YouTube video CC BY 4.0. The same rule applies when `sa.py` enriches a yt-dlp download from the page HTML.
- **Standard YouTube text is not a reuse licence.** `Standard YouTube License` — and YouTube items whose yt-dlp metadata has no licence field, which means the platform default — are recorded as `standard YouTube licence / not detected` with `license_spdx: null`.
- **Unambiguous identifiers only.** `license_spdx` is set only when the evidence maps to a known Creative Commons / public-domain identifier. Unknown, custom or conflicting terms keep `license_spdx: null`, preserve the raw text/URL and stay low confidence.

### Confidence — strength of the evidence, not permission

| `license_confidence` | Meaning |
|---|---|
| `high` | Explicit structured metadata attached to the item itself or to its source item page: JSON-LD `license` on a `VideoObject`/`MediaObject`, a recognized item-level licence from Wikimedia/Openverse API metadata, a Wikimedia Commons license/PD template, or a Library of Congress rights statement. Still a recorded signal, not clearance. |
| `medium` | Explicit page-level markup (`link`/`a` `rel="license"`, `meta name="license"`, page JSON-LD); yt-dlp platform metadata (uploader-declared or platform default); generic page public-domain/rights statements; explicit rights statements in uploader/page descriptions; item-level free-text rights fields such as Internet Archive metadata; explicit non-CC licence links. |
| `low` | Page-text or plain-link footer fallback; untyped JSON-LD; unrecognized, conflicting or custom licence text; bare public-domain claims in platform/archive metadata; generic usage guidelines; footer rights statements; no signal detected. |

Confidence describes how direct and structured the evidence is — **not** whether the asset is safe or permitted to use. A `high` confidence CC BY-SA signal still carries conditions, and a media-level label can still be wrong (for example a reuploader mislabels footage). Read scope and confidence together, then verify at the source.

### Normalization mapping

| Evidence found | `license_spdx` | `license_display` | `license_scope` | `license_confidence` | `license_source` |
|---|---|---|---|---|---|
| JSON-LD `license` on `VideoObject`/`MediaObject` pointing to `creativecommons.org/licenses/by-sa/4.0/` | `CC-BY-SA-4.0` | `CC-BY-SA-4.0` | `media-level` | `high` | `json-ld:video` |
| `<link rel="license" href=".../licenses/by/4.0/">` | `CC-BY-4.0` | `CC-BY-4.0` | `page-level` | `medium` | `link:rel=license` |
| `<a rel="license" href=".../licenses/by/4.0/">CC BY 4.0</a>` | `CC-BY-4.0` | `CC-BY-4.0` | `page-level` | `medium` | `a:rel=license` |
| `<meta name="license" content="CC BY 4.0">` | `CC-BY-4.0` | `CC-BY-4.0` | `page-level` | `medium` | `meta:name=license` |
| JSON-LD `license` on `WebPage` / `CreativeWork` | `CC-BY-4.0` (if recognized) | `CC-BY-4.0` | `page-level` | `medium` | `json-ld:page` |
| Visible footer/page text or plain `<a href>` to `creativecommons.org/licenses/by/4.0/` (no `rel="license"`) | `CC-BY-4.0` | `CC-BY-4.0` | `page-level` | `low` | `page-text` / `page-link` |
| Mention only in `<script>`, `<style>`, `<noscript>`, `<template>`, comment or non-link attribute | `null` (ignored) | — | `unknown` | `low` | `none` |
| Embedded YouTube/Vimeo iframe on a CC BY 4.0 page | `null` for standard YouTube; yt-dlp CC string if declared | `standard YouTube licence / not detected` | `platform-metadata` | `medium` | `yt-dlp` (page CC BY 4.0 kept as secondary `page-level` signal) |
| yt-dlp `Creative Commons Attribution license (reuse allowed)` | `CC-BY` | `CC-BY (version unspecified)` | `platform-metadata` | `medium` | `yt-dlp` |
| yt-dlp / text `Creative Commons Attribution-NonCommercial-ShareAlike 4.0` or `CC BY-NC-SA 4.0` | `CC-BY-NC-SA-4.0` | `CC-BY-NC-SA-4.0` | as context | as context | `yt-dlp` / `page-text` / etc. |
| yt-dlp `Standard YouTube License` or YouTube with no licence field | `null` | `standard YouTube licence / not detected` | `platform-metadata` | `medium` | `yt-dlp` |
| CC URL/text without a version, e.g. `creativecommons.org/licenses/by/` or `CC BY` | `CC-BY` | `CC-BY (version unspecified)` | as context | as context | as context |
| `creativecommons.org/publicdomain/zero/1.0/` / `CC0 1.0` | `CC0-1.0` | `CC0-1.0` | as context | as context | as context |
| `creativecommons.org/publicdomain/mark/1.0/` / `Public Domain Mark 1.0` | `PDM-1.0` | `PDM-1.0` | as context | as context | as context |
| Wikimedia/Openverse item licence `CC BY-SA 4.0` | `CC-BY-SA-4.0` | `CC-BY-SA-4.0` | `media-level` | `high` | `open-source:wikimedia` / `open-source:openverse` |
| Wikimedia Commons license template (`class="licensetpl"` or Commons file page) | normalized CC/PDM id, else `null` | identifier, or `Public domain (declared on Wikimedia Commons page; verify)` | `page-level` | `high` | `wikimedia:license-template` / `wikimedia:page-rights` |
| Wikimedia Commons API extmetadata (`LicenseShortName`/`UsageTerms`/`LicenseUrl`, `Copyrighted`, `Artist`/`Credit`) | normalized CC/PDM id when unambiguous, else `null` | identifier, or `Public domain (declared on Wikimedia Commons page; verify)` / free-form label | `page-level` | `high` for recognized CC/PD, `medium` for free-form or `Copyrighted=False` only | `wikimedia:extmetadata` |
| Library of Congress rights statement (e.g. `No known restrictions on publication`) | `null` (declared rights statement, not a CC identifier) | `No known restrictions on publication (Library of Congress rights statement; verify)` | `page-level` | `high` | `loc:rights-statement` |
| Page visible body says `This film is in the public domain` | `null` (declared claim, not PDM-1.0) | `Public domain (declared on source page; verify)` | `page-level` | `medium` | `page-rights` |
| Explicit rights statement in yt-dlp uploader description (e.g. `No known restrictions on publication`) | `null` | label ending `(declared in uploader description; verify)` | `page-level` (secondary) | `medium` | `yt-dlp:description` |
| YouTube upload with standard platform licence + LOC rights page / Commons PD template | `null` for platform primary | `standard YouTube licence / not detected` | `platform-metadata` (primary), `page-level` (secondary in `license_signals`) | `medium` primary, `high` secondary | `yt-dlp` + `loc:rights-statement` / `wikimedia:license-template` |
| Internet Archive `rights` / `licenseurl` | normalized if unambiguous, else `null` | identifier or raw label | `media-level` | `medium` | `open-source:archive` |
| Internet Archive or other source says only "Public domain" | `null` (declared claim, not PDM-1.0) | `Public domain (declared in source metadata; verify)` | `media-level` | `low` | `open-source:archive` |
| NASA usage guidelines | `null` | `NASA media usage guidelines` | `platform-metadata` | `low` | `open-source:nasa` |
| `All rights reserved`, custom terms, unrecognized yt-dlp string | `null` | raw text (or `null` when no text) | as context | `low` | `yt-dlp` / page source |
| Nothing found | `null` | `null` | `unknown` | `low` | `none` |

Currently only Creative Commons licences, CC0 and the Public Domain Mark (plus standard YouTube / NASA labels as non-reuse signals) are normalized to identifiers. Stock, editorial, press-kit and custom licences stay as raw text plus URL; read the linked terms and let the user decide. Supported CC variants are `by`, `by-sa`, `by-nc`, `by-nd`, `by-nc-sa` and `by-nc-nd`; known versions are 1.0, 2.0, 2.1, 2.5, 3.0 and 4.0. An unrecognized version keeps the base identifier, is marked version unspecified and gets a note in the reason. Whenever `license_spdx` is set, the original evidence remains in `raw` on the signal, in `license_signals`, and in the legacy `license` string.

### No gatekeeping

Recording a low-confidence, page-level, unknown or "not detected" signal never blocks a search or download. `sa.py` fetches what the user asked for, records every signal it saw (primary and secondary), and leaves the decision to the user. Signals are receipts, not permissions.

## 3. Category notes

### Creative Commons

- Identify the **version** too; older CC licences lack some protections and wording varies by port. "CC BY" without a version is recorded as `CC-BY` / `CC-BY (version unspecified)`, not assumed to be 4.0.
- CC BY requires: title (if supplied), author, source link, licence name/link, and an indication that changes were made (e.g. "clipped, cropped to 9:16, colour graded").
- NC is judged by the use, not the user. A brand-sponsored video or a monetised ad is commercial even if a creator personally edits it.
- ND forbids sharing adaptations. Overlaying text, dubbing, cutting to music or remixing can create an adaptation. Using ND clips in an edited video needs permission.
- SA can require the whole derivative work to carry the same licence. Record it so the user can decide whether that fits their project.
- "CC" in a YouTube description or thumbnail is not proof; find the licence link and check the creator actually owns the footage (official channels sometimes mark reuploaded broadcast clips CC by mistake). A CC link on the page that embeds a video is a page-level signal, not a licence for the embedded video.

### Stock and public-domain libraries

- Each stock site has its own licence, not a universal "free stock" rule. Read the item page: Pexels, Pixabay, Unsplash, Mixkit and Coverr all have exclusions (no reselling unmodified copies, no competing library, no implied endorsement, editorial-only items).
- People, logos, trademarks and private property in a photo or clip are not automatically licensed by the copyright licence. Commercial use can need a model or property release.
- Government works are usually public domain in their home country, but: NASA excludes its insignia and third-party material; other agencies may host contractor or donated footage; other countries' governments often assert copyright. Check the item. NASA's generic usage guidelines are recorded as `platform-metadata` with `low` confidence and `license_spdx: null`, not as a per-item CC/PD licence.
- Museums and archives: "open access" usually means the image of a public-domain work is CC0, but the object's underlying rights or cultural sensitivities can add restrictions (especially living artists, indigenous cultural material and some national collections). A bare "Public domain" statement in archive metadata is a declared claim, not the Public Domain Mark 1.0 identifier.

### Official press kits and brand assets

- Press rooms usually grant use for **editorial coverage of the brand/product**, not for implying endorsement or for reselling assets.
- Terms may require: no modification of logos, no use in a way that suggests partnership, no use after a campaign ends, or a link back. Read the media usage terms or FAQ.
- Product renders, trailers and keynote clips remain the brand's copyright. "Official" means high quality and clear ownership, not automatically tier A.

### Sport

- Match footage, highlights, onboards, team radio, coaching footage and even press-conference B-roll are usually owned by the league, tournament, club, federation or broadcaster. Official channels post it for promotion under their own terms.
- For **editorial/commentary** (news explainers, reviews, criticism), short, transformed excerpts with credit may be defensible in some jurisdictions under fair use/fair dealing. That is a legal judgement for the user, not a default, and it does not protect a commercial ad or a clip dump.
- For **commercial, brand, sponsored or broadcast** work, a licence is usually needed: rights holder directly, or a sports wire/archive (SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform). Record this as the licensed route for the user.
- Embedding/linking the official upload is often more defensible than reuploading, but embedding does not cure trademark, privacy or endorsement issues.
- Check the footage is the exact match: wrong season, wrong kit, pre-season friendly or a different code (rugby union vs league; American football vs association football).

### Film, TV, games, anime and scene packs

- Fan-uploaded "scene packs" are reuploads of copyrighted work. A "no copyright" title is not a licence; record the signal as flagged (C) and trace the original rights holder.
- Official trailers and publisher clips are promotional assets with terms; game capture rules differ by publisher (some allow monetised videos, some restrict pre-release or music).
- For commentary/essay content, short transformed clips with credit may be defensible in some jurisdictions; for ads, brand films or thumbnails that suggest endorsement, the user should clear them.
- Cleaner routes when the user needs one: official press assets, the user's own game capture where permitted, or recreating the look with cleared footage.

### Platform terms

- YouTube, Vimeo, TikTok, Instagram and X grant their own platform licences and ban unauthorized downloading under their terms. A download tool does not grant copyright permission or override platform terms.
- yt-dlp's `license` field is platform metadata. YouTube's `Creative Commons Attribution license (reuse allowed)` becomes `CC-BY` / `CC-BY (version unspecified)` at `platform-metadata` scope and `medium` confidence (uploader-declared, not verified ownership). `Standard YouTube License`, or a YouTube item with no licence field, becomes `standard YouTube licence / not detected` with `license_spdx: null` — not a reuse licence.
- Source Anything downloads what the user asks for through `sa.py`; the user is responsible for complying with platform terms and applicable law when using the downloaded file.
- Stop at login walls, paywalls, geo-blocks and DRM. Do not use cookie extraction, modified clients or third-party downloaders to bypass access controls.

### AI-generated fill

- Label generated footage or images in the edit and in `sources.json` (`license: "AI-generated; [tool]"`, signal A or B depending on tool terms).
- Never present generated footage as real footage of a real event or person, and do not generate a real person's likeness or voice for an ad without permission.
- Generated fill is for concepts, textures and missing transitions — not for factual claims, historical events or sport moments.

### Editorial versus commercial use

| Output | Usually | Signal to record |
|---|---|---|
| News segment, explainer, review, commentary, classroom | Editorial | B/C signals may fit; note credit, keep clips short and transformed; avoid defaming people or implying endorsement. |
| Brand film, product launch, ad, sponsored post, sales deck, pitch video | Commercial | Commercial licences, releases and trademark clearance are usually needed; editorial-only and NC assets are not a fit. |
| Monetised YouTube channel | Mixed | Ads/sponsorships around the video lean commercial; editorial commentary may still be defensible, but stock/CC/owned assets are the safe base. |
| Internal moodboard or draft | Reference | Unpublished reference use; flag anything the user plans to publish or export to clients. |

## 4. Provenance record

`sa.py` writes provenance automatically. Every successful `sa.py find ... --download` or `sa.py download` writes an asset entry to `<out>/sources.json` and regenerates `<out>/CREDITS.md` immediately after that download completes (atomic temp-file replace), updating the existing entry for the same `file` rather than duplicating it. An interrupted run therefore keeps provenance for completed files. The top-level `project` is set from `--project-name`, the `find` subject or the first downloaded item's readable title (existing projects are preserved unless `--project-name` overrides them; the output folder basename is only a last-resort fallback). Never reconstruct sources from memory at the end; keep the generated files with the footage and add the project fields the tool cannot know.

For direct CDN/archive files, pass `sa.py download URL --source-page PAGE_URL` to record the page where the asset was found, fetch its title and page-level licence evidence, and merge those signals as secondary evidence beside any platform/media primary signal (or as the primary page-level signal when no other signal exists). Direct `upload.wikimedia.org` URLs automatically derive and fetch their Commons `File:` page metadata, and Commons `File:` pages inspected or downloaded with yt-dlp use the same public MediaWiki API evidence; page-level signals remain evidence about the page/underlying work, never clearance.

### Automatic `sources.json` schema

`sources.json` has a top-level `assets` array. Entries written by `sa.py` include:

| Field | Meaning |
|---|---|
| `file` | Downloaded file path, relative to the output folder. |
| `source_url` | Page or URL the asset came from. |
| `direct_url` | Direct media URL when the file itself was fetched with urllib; null for yt-dlp / embedded-ytdlp downloads (see `embedded_url`). |
| `title` | Page or media title. |
| `publisher` | Site, channel or archive that published it. |
| `creator` | Uploader, author or creator when known. |
| `license` | Legacy human-readable record: normalized signal plus raw text and caution where available, e.g. `Creative Commons Attribution license (reuse allowed) → CC-BY (version unspecified) (yt-dlp metadata; verify on source page)`, `standard YouTube licence / not detected (...)`, or `"Not detected — verify on source page; user responsible for clearance"` for no signal. |
| `license_url` | Licence or terms URL when detected. Page-level/footer URLs are only set when they are the primary signal; a page-level link never replaces an embedded player's own signal. |
| `license_spdx` | SPDX-like normalized identifier when unambiguous (`CC-BY-4.0`, `CC-BY-SA-4.0`, `CC-BY-NC-4.0`, `CC-BY-ND-4.0`, `CC-BY-NC-SA-4.0`, `CC-BY-NC-ND-4.0`, versionless `CC-BY`, `CC0-1.0`, `PDM-1.0`), else `null`. |
| `license_label` | Human-readable normalized name, or raw/standard label when not normalized (for example `standard YouTube licence / not detected`, `Public domain (declared in source metadata; verify)`), or `null`. |
| `license_display` | Normalized display form, for example `CC-BY-4.0` or `CC-BY (version unspecified)`. |
| `license_scope` | `media-level`, `page-level`, `platform-metadata` or `unknown`. |
| `license_confidence` | `high`, `medium` or `low` — evidence quality, not permission. |
| `license_source` | Where the evidence came from: `json-ld:video`, `json-ld:page`, `wikimedia:license-template`, `wikimedia:page-rights`, `wikimedia:extmetadata`, `loc:rights-statement`, `link:rel=license`, `a:rel=license`, `meta:name=license`, `page-rights`, `page-link`, `page-text`, `yt-dlp`, `yt-dlp:description`, `open-source:wikimedia`/`openverse`/`archive`/`nasa`, `caller`, or `none`. |
| `license_rights_basis` | What the primary signal describes: `uploader-platform` (platform/uploader licence), `underlying-work` (source-page rights for the work), `page`, or `unknown`. Secondary signals carry their own `rights_basis`. |
| `license_reason` | Short explanation and caution (page-level not proof for embedded media, unverified platform metadata, unrecognized text, etc.). |
| `license_signals` | All recorded signals for the asset, primary first, then secondary ones such as a page-level Wikimedia/LOC rights statement beside an embedded player's platform metadata. Each signal has `spdx`, `label`, `version`, `display`, `scope`, `confidence`, `source`, `reason`, `url`, `raw` and `rights_basis`. Empty list when nothing was detected. |
| `rights_note` | Records the signal, not clearance; states that the user is responsible. |
| `section` | Clipped range when `--section` was used. |
| `angle` | Shot type or source lane (`find` angle, `open:<source>`, `research`) or the value passed to `download --angle`; present as `null` on plain downloads. |
| `shot` | Optional free-form shot label passed to `download --shot`, or added by hand; present as `null` when unset. |
| `origin_page` | Page where a direct/CDN/research asset was discovered or supplied via `download --source-page URL` when it differs from the asset URL; for direct `upload.wikimedia.org` media this is the derived Commons `https://commons.wikimedia.org/wiki/File:...` page. `research.found_on` is also recorded. |
| `page_title` | Readable HTML/API page title captured for embedded/research media, `--source-page`, or a Commons File page (used as a fallback for `title`). |
| `source_page_error` | Present when fetching `--source-page`/Commons page metadata failed; the download itself is still kept and its licence signal recorded separately. |
| `method` | How it was fetched: `yt-dlp`, `embedded-direct`, `embedded-ytdlp`, `open-direct`, or `direct` for a plain direct-URL download. |
| `downloaded_at` | Download timestamp. |
| `bytes` | File size. |
| `duration` | Real duration of the downloaded file when `ffprobe` is available, else the extractor's value. |
| `id` | Extractor or source identifier when available. |

`sa.py` may also add context fields: `angle` / `shot` labels; `origin_page` / `page_title` for research, `--source-page`, Wikimedia Commons and direct/CDN media (with a human-readable page/asset title and origin-site `publisher` instead of a CDN host or filename where possible); `extractor`, `webpage_url` and `source_duration` for yt-dlp downloads; `embedded_source`, `embedded_on`, `embedded_url` (the iframe/stream player URL), and `page_title` for embedded pages; `license_checked_on` when the source page was scanned for licence/rights evidence after yt-dlp handled a page directly, for `--source-page`, or for Commons extmetadata; `source_page_error` when source-page metadata could not be fetched; `research` (including `found_on`, `origin_page`, `subject`/`entity`, `kind`, `reason`, `confidence`, `official`) for research downloads; and `open_source` and `open_kind` for open-source results. When secondary signals exist, the legacy top-level `license` string also includes an `Also recorded (secondary): ...` summary so source-page rights are visible next to the primary platform signal. Download, transcoding, visual-evidence and rendering fields (`video_codec`, `audio_codec`, `container`, `editor_ready`, `codec_note`, `resumed_from_bytes`, `transcode*`, `visual`, `contact_sheet`, `needs_visual_review`, `rendered`, nested `research`) are documented in [download-reliability.md](download-reliability.md), [verification.md](verification.md) and [research-playbook.md](research-playbook.md). `CREDITS.md` shows the contact-sheet path and whether a visual review is pending or recorded; a visual review is an inspection record, never a licence or clearance.

Every entry produced by `sa.py` carries the structured licence fields (`license_spdx`, `license_scope`, `license_confidence`, `license_source`, `license_reason`, `license_signals`), including entries with no detected licence (`license_spdx: null`, `license_scope: "unknown"`, `license_confidence: "low"`, `license_source: "none"`). Older entries that only have `license` and `license_url` still load and render; `write_manifest` does not rewrite them.

You can add project-level fields and extra per-asset fields yourself. A fuller entry for an embedded YouTube clip on a page that carries a CC BY 4.0 footer link might look like this — note that the page link is **secondary** and does not make the video CC BY:

```json
{
  "assets": [
    {
      "id": "abc123",
      "file": "03_launch_clip.mp4",
      "source_url": "https://www.youtube.com/watch?v=VIDEO_ID",
      "direct_url": null,
      "title": "Product keynote clip",
      "publisher": "Example Channel",
      "creator": "Example Channel",
      "license": "standard YouTube licence / not detected (yt-dlp metadata: 'Standard YouTube License'; platform default is not a reuse licence; verify on source page)",
      "license_url": null,
      "license_spdx": null,
      "license_label": "standard YouTube licence / not detected",
      "license_display": "standard YouTube licence / not detected",
      "license_scope": "platform-metadata",
      "license_confidence": "medium",
      "license_source": "yt-dlp",
      "license_rights_basis": "uploader-platform",
      "license_reason": "yt-dlp reports a Standard YouTube licence — the platform default, not a reuse licence. No Creative Commons or other reuse licence was detected; the user is responsible for verifying permitted use.",
      "license_signals": [
        {
          "spdx": null,
          "label": "standard YouTube licence / not detected",
          "version": null,
          "display": "standard YouTube licence / not detected",
          "scope": "platform-metadata",
          "confidence": "medium",
          "source": "yt-dlp",
          "reason": "yt-dlp reports a Standard YouTube licence — the platform default, not a reuse licence. No Creative Commons or other reuse licence was detected; the user is responsible for verifying permitted use.",
          "url": null,
          "raw": "Standard YouTube License",
          "rights_basis": "uploader-platform"
        },
        {
          "spdx": "CC-BY-4.0",
          "label": "CC BY 4.0",
          "version": "4.0",
          "display": "CC-BY-4.0",
          "scope": "page-level",
          "confidence": "medium",
          "source": "link:rel=license",
          "reason": "Explicit <link rel=\"license\"> markup on the page. Normalized to CC-BY-4.0 from the licence URL. Page-level signal only: it describes the page and is not proof that media embedded in it carries that licence. This page embeds an external player (e.g. YouTube/Vimeo); do not treat the page signal as the embedded video's licence.",
          "url": "https://creativecommons.org/licenses/by/4.0/",
          "raw": "https://creativecommons.org/licenses/by/4.0/",
          "rights_basis": "page"
        }
      ],
      "rights_note": "Licence signal recorded only; Source Anything grants no licence. The user is responsible for verifying rights, obtaining any needed permissions, and complying with applicable terms and law.",
      "section": "00:04:25-00:04:43",
      "method": "embedded-ytdlp",
      "embedded_on": "https://example.com/launch",
      "embedded_url": "https://www.youtube.com/embed/abc123",
      "downloaded_at": "2026-12-21T10:15:00Z",
      "bytes": 18432112,
      "duration": 18.0,
      "shot": "03",
      "beat": "Keynote reveal",
      "attribution": "Example Channel, product keynote clip, 00:04:25–00:04:43",
      "changes": "trimmed, cropped to 9:16, graded",
      "notes": "Page footer carries CC BY 4.0 for the page; the embedded YouTube video is standard YouTube licence, not CC BY. User makes the licensing call."
    }
  ]
}
```

Suggested fields to add by hand before delivery: `shot`, `beat`, intended use if the user stated one, `attribution`/credit line, `changes`, and `notes` with any evidence you checked (e.g. "description + channel owner checked 2026-12-21"). For proposals you have not downloaded, use `"proposed": true` with `checked` in place of `downloaded_at`.

### Automatic `CREDITS.md`

`CREDITS.md` is regenerated from `sources.json` after each download. Its header states that it records licence signals, not legal clearance or permission, and that the user is responsible for verification. For entries with structured fields it shows the normalized signal, scope, confidence, evidence and source, URL, raw recorded text where it adds detail, and any secondary signals. It also surfaces provenance context: **Found on page** (`origin_page` or `research.found_on`), **Research provenance** (subject/entity, kind, official-site flag, confidence, discovery reason), **Page title**, **Source-page metadata error** (when `--source-page`/Commons metadata could not be fetched), **Shot type** (`angle`) and **Shot label** (`shot`). For Wikimedia Commons direct downloads this includes the derived Commons `File:` page, `Wikimedia Commons` publisher and the stripped `Artist`/`Credit` creator (readable credit fallback when `Artist` is a URL) plus the `wikimedia:extmetadata` licence evidence (e.g. `LicenseShortName`, `Copyrighted`). Title and publisher render humanized fallbacks for older entries that stored a raw filename or CDN host:

```markdown
## 1. `launch-clip.mp4`

- **Title:** Product keynote clip
- **Publisher / creator:** Example Channel
- **Licence signal:** standard YouTube licence / not detected — scope: platform-metadata; confidence: medium
- **Licence evidence:** yt-dlp reports a Standard YouTube licence — the platform default, not a reuse licence. ... (source: yt-dlp)
- **Recorded licence text:** standard YouTube licence / not detected (yt-dlp metadata: 'Standard YouTube License'; platform default is not a reuse licence; verify on source page)
- **Also recorded (secondary signal):** CC-BY-4.0 (CC BY 4.0) — scope: page-level; confidence: medium; source: link:rel=license; https://creativecommons.org/licenses/by/4.0/; Explicit <link rel="license"> markup on the page. ... page-level only ... not proof ... embedded player ...
- **Source:** https://www.youtube.com/watch?v=VIDEO_ID
```

For an embedded page with a direct video file and an explicit CC link, the primary line reads like `CC-BY-4.0 (CC BY 4.0) — scope: page-level; confidence: medium`, with the evidence explaining that the page-level link is not proof for embedded media. A footer-text fallback reads `scope: page-level; confidence: low`. An entry with no signal reads `not detected — scope: unknown; confidence: low`. Entries that predate the structured fields (or are written by hand with only `license` and `license_url`) render in the earlier one-line form: `- **Licence signal:** CC BY 4.0 — https://creativecommons.org/licenses/by/4.0/`.

A fuller hand-written version for a project can follow this shape:

```markdown
# Credits and licence signals

> This file records licence signals and provenance, not legal clearance. Scope and confidence describe the evidence, not permission. Verify each licence at the source. The user is responsible for permissions and compliance.

## Open / licensed assets
- Shot 01 — "Factory floor, 1962" — Author Name — CC BY 4.0 (`CC-BY-4.0`, media-level, high) — Source URL — clipped and colour graded.
  Licence: https://creativecommons.org/licenses/by/4.0/

## Third-party editorial footage (signal: flagged, clearance likely needed)
- Shot 03 — "2021 Abu Dhabi Grand Prix race highlights" — © Formula 1 — Source URL — 00:04:25–00:04:43.
  Recorded as flagged (C); standard YouTube licence / not detected (`platform-metadata`, medium), not a reuse licence. Embed/link or obtain a licence before paid or commercial use.

## Generated or recreated elements
- Shot 07 — animated lap-time chart built from official timing data (recreated, not broadcast footage).

## Music and sound
- Track — Artist — Licence — Source URL.
```

## 5. Final checks before delivery

These check the record, not the user's permissions:

- [ ] Every downloaded or used file has a `sources.json` entry and a matching credit line (or a recorded "credit not required" licence note).
- [ ] No flagged asset is described as "free", "licensed", "CC" or "public domain" unless the evidence says so.
- [ ] `license_scope` is respected: a page-level, footer, plain-link or source-page rights signal is never presented as the licence of an embedded/iframe video; secondary signals in `license_signals` are reported as secondary.
- [ ] Uploader/platform metadata (`standard YouTube licence / not detected`, yt-dlp CC declaration) is kept distinct from source-page/underlying-work rights (Wikimedia Commons template, Library of Congress rights statement, page public-domain statement); neither is described as clearance.
- [ ] `license_confidence` is read as evidence quality, not permission; `low`/`medium` signals and any `high` signal that matters to the user are verified at the source before being relied on.
- [ ] `standard YouTube licence / not detected` and `license_spdx: null` are not described as reuse licences.
- [ ] NC/ND/SA conditions and editorial-only terms are recorded so the user can judge them against their intended use.
- [ ] People, logos, trademarks and locations in the frame are noted where relevant so the user can check endorsement, publicity or privacy issues.
- [ ] Official/press assets have their stated purpose recorded (usually editorial coverage, not advertising).
- [ ] Generated or recreated shots are labelled and were not used for factual claims about real events.
- [ ] Unfilled beats are listed with what was tried and the suggested licensed or recreated fallback.
- [ ] The hand-off says plainly that licence signals are not clearance, that Source Anything grants no licence, and that the user is responsible for verifying and complying.

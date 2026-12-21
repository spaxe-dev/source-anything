# Licence signals and provenance

Not legal advice. Source Anything records licence signals and ownership facts so nothing gets mislabelled and every file has a receipt. It does not gatekeep, refuse or enforce: the tool fetches what the user asks for, writes down what the source page says, and the user decides whether to use, credit, license, embed or replace an asset. The user is solely responsible for clearance and compliance. Full statement: [DISCLAIMER.md](../DISCLAIMER.md).

## 1. Three signal tiers

| Signal | Meaning | Typical licences | What to record and tell the user |
|---|---|---|---|
| **A — Open** | Can be used and modified, including commercially, with at most a credit line | CC0, Public Domain Mark, public domain, Pexels/Pixabay/Unsplash licences, Mixkit Free, Coverr Free, NASA/US-government works (with exclusions) | Source, licence name/URL and any credit line. |
| **B — Conditional** | Usable only if conditions match the output | CC BY (credit), CC BY-SA (share-alike), editorial-use-only, official press-kit terms, platform embeds, stock with no-endorsement/no-resale rules | Credit line, licence URL and the condition that may affect the user's intended use. |
| **C — Flagged** | No usable licence found, or explicitly restricted; clearance likely needed | © all rights reserved, league/broadcaster match footage, film/TV/game clips, music, fan scene packs, "no copyright" claims without proof, unknown licence | Owner/publisher, source URL, why it is flagged, and the likely licensed route if the user wants a cleared copy. |

**Unknown licence = flagged as C.** "Found on Google", "free download site" and "credit to owner" are not licences. Being flagged as C is information for the user, not a prohibition: the toolkit still finds, downloads and credits the asset, and the user makes the final call.

### Quick decisions

| Term you see | Commercial edit? | Modify/crop? | Credit? | Signal and note for the user |
|---|---|---|---|---|
| CC0 / Public Domain Mark | Yes | Yes | Not required | A |
| Public domain (author dead 70+ years, US federal work) | Usually | Usually | Not required | A, after checking edge cases |
| CC BY 4.0 | Yes | Yes | Required, plus link and indication of changes | B |
| CC BY-SA 4.0 | Yes, but derivatives must be shared under the same licence | Yes, with share-alike | Required | B — share-alike can attach to the edit; flag for client work |
| CC BY-NC / NC variants | **No** (non-commercial only) | Yes | Required | Flagged for ads, sponsored or monetised promotional work; fine for non-commercial use |
| CC BY-ND / ND variants | Yes under the licence | **No derivatives** (trimming/cropping/overlaying can count) | Required | Flagged for video editing unless the rights holder gives permission |
| CC BY-NC-ND | No | No | Required | Flagged for any edited or commercial output |
| Editorial use only | News/commentary/education only | Sometimes | Required | B for editorial output; not a fit for ads or brand films |
| "Free for personal use" | No | Varies | Varies | Flagged for client or brand work |
| No licence statement | Unknown | Unknown | Unknown | Flagged as C until the user verifies with the rights holder |

## 2. Category notes

### Creative Commons

- Identify the **version** too; older CC licences lack some protections and wording varies by port.
- CC BY requires: title (if supplied), author, source link, licence name/link, and an indication that changes were made (e.g. "clipped, cropped to 9:16, colour graded").
- NC is judged by the use, not the user. A brand-sponsored video or a monetised ad is commercial even if a creator personally edits it.
- ND forbids sharing adaptations. Overlaying text, dubbing, cutting to music or remixing can create an adaptation. Using ND clips in an edited video needs permission.
- SA can require the whole derivative work to carry the same licence. Record it so the user can decide whether that fits their project.
- "CC" in a YouTube description or thumbnail is not proof; find the licence link and check the creator actually owns the footage (official channels sometimes mark reuploaded broadcast clips CC by mistake).

### Stock and public-domain libraries

- Each stock site has its own licence, not a universal "free stock" rule. Read the item page: Pexels, Pixabay, Unsplash, Mixkit and Coverr all have exclusions (no reselling unmodified copies, no competing library, no implied endorsement, editorial-only items).
- People, logos, trademarks and private property in a photo or clip are not automatically licensed by the copyright licence. Commercial use can need a model or property release.
- Government works are usually public domain in their home country, but: NASA excludes its insignia and third-party material; other agencies may host contractor or donated footage; other countries' governments often assert copyright. Check the item.
- Museums and archives: "open access" usually means the image of a public-domain work is CC0, but the object's underlying rights or cultural sensitivities can add restrictions (especially living artists, indigenous cultural material and some national collections).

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

## 3. Provenance record

`sa.py` writes provenance automatically. Every successful `sa.py find ... --download` or `sa.py download` appends an asset entry to `<out>/sources.json` and regenerates `<out>/CREDITS.md`. Never reconstruct sources from memory at the end; keep the generated files with the footage and add the project fields the tool cannot know.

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
| `license` | Recorded licence signal, e.g. the yt-dlp/CC signal or `"Not detected — verify on source page; user responsible for clearance"`. |
| `license_url` | Licence or terms URL when detected. |
| `rights_note` | Records the signal, not clearance; states that the user is responsible. |
| `section` | Clipped range when `--section` was used. |
| `method` | How it was fetched: `yt-dlp`, `embedded-direct`, `embedded-yt-dlp`, `open-direct`, or `direct` for a plain direct-URL download. |
| `downloaded_at` | Download timestamp. |
| `bytes` | File size. |
| `duration` | Real duration of the downloaded file when `ffprobe` is available, else the extractor's value. |
| `id` | Extractor or source identifier when available. |

`sa.py` may also add context fields: `angle` for `find` downloads; `extractor`, `webpage_url` and `source_duration` for yt-dlp downloads; `embedded_source`, `embedded_on`, `embedded_url` (the iframe/stream player URL), and `page_title` for embedded pages; `license_checked_on` when the source page was scanned for a licence link after yt-dlp handled a page; and `open_source` and `open_kind` for open-source results.

You can add project-level fields and extra per-asset fields yourself. A fuller entry might look like this:

```json
{
  "assets": [
    {
      "id": "7QJ-N-AQJYc",
      "file": "03_hamilton_onboard.mp4",
      "source_url": "https://www.youtube.com/watch?v=VIDEO_ID",
      "direct_url": null,
      "title": "Race Highlights | 2021 Abu Dhabi Grand Prix",
      "publisher": "Formula 1",
      "creator": "Formula 1",
      "license": "Standard YouTube licence (© Formula 1)",
      "license_url": "https://www.youtube.com/static?template=terms",
      "rights_note": "Recorded signal, not clearance; user responsible for verifying licence and permitted use.",
      "section": "00:04:25-00:04:43",
      "method": "yt-dlp",
      "downloaded_at": "2026-12-21T10:15:00Z",
      "bytes": 18432112,
      "duration": 18.0,
      "shot": "03",
      "beat": "Final-lap overtake",
      "attribution": "Formula 1, 2021 Abu Dhabi Grand Prix race highlights, 00:04:25–00:04:43",
      "changes": "trimmed, cropped to 9:16, graded",
      "notes": "Official F1 channel; no reuse licence found; user makes the licensing call."
    }
  ]
}
```

Suggested fields to add by hand before delivery: `shot`, `beat`, intended use if the user stated one, `attribution`/credit line, `changes`, and `notes` with any evidence you checked (e.g. "description + channel owner checked 2026-12-21"). For proposals you have not downloaded, use `"proposed": true` with `checked` in place of `downloaded_at`.

### Automatic `CREDITS.md`

`CREDITS.md` is regenerated from `sources.json` after each download. Its header states that it records licence signals, not legal clearance, and that the user is responsible for verification. A fuller hand-written version for a project can follow this shape:

```markdown
# Credits and licence signals

> This file records licence signals and provenance, not legal clearance. Verify each licence at the source. The user is responsible for permissions and compliance.

## Open / licensed assets
- Shot 01 — "Factory floor, 1962" — Author Name — CC BY 4.0 — Source URL — clipped and colour graded.
  Licence: https://creativecommons.org/licenses/by/4.0/

## Third-party editorial footage (signal: flagged, clearance likely needed)
- Shot 03 — "2021 Abu Dhabi Grand Prix race highlights" — © Formula 1 — Source URL — 00:04:25–00:04:43.
  Recorded as flagged (C). Not licensed for reuse; embed/link or obtain a licence before paid or commercial use.

## Generated or recreated elements
- Shot 07 — animated lap-time chart built from official timing data (recreated, not broadcast footage).

## Music and sound
- Track — Artist — Licence — Source URL.
```

## 4. Final checks before delivery

These check the record, not the user's permissions:

- [ ] Every downloaded or used file has a `sources.json` entry and a matching credit line (or a recorded "credit not required" licence note).
- [ ] No flagged asset is described as "free", "licensed", "CC" or "public domain" unless the evidence says so.
- [ ] NC/ND/SA conditions and editorial-only terms are recorded so the user can judge them against their intended use.
- [ ] People, logos, trademarks and locations in the frame are noted where relevant so the user can check endorsement, publicity or privacy issues.
- [ ] Official/press assets have their stated purpose recorded (usually editorial coverage, not advertising).
- [ ] Generated or recreated shots are labelled and were not used for factual claims about real events.
- [ ] Unfilled beats are listed with what was tried and the suggested licensed or recreated fallback.
- [ ] The hand-off says plainly that licence signals are not clearance, that Source Anything grants no licence, and that the user is responsible for verifying and complying.

# Rights and provenance

Not legal advice. This is a practical gate so an agent does not put the wrong clip in an edit or describe an uncleared asset as "free". When money, a brand, a broadcaster or a real person's reputation is on the line, a human with jurisdiction knowledge makes the final call.

## 1. Three tiers

| Tier | Meaning | Typical licences | Action |
|---|---|---|---|
| **A — Open** | Can be used and modified, including commercially, with at most a credit line | CC0, Public Domain Mark, public domain, Pexels/Pixabay/Unsplash licences, Mixkit Free, Coverr Free, NASA/US-government works (with exclusions) | Use. Record source, licence and any credit. |
| **B — Conditional** | Usable only if conditions match the output | CC BY (credit), CC BY-SA (share-alike), editorial-use-only, official press-kit terms, platform embeds, stock with no-endorsement/no-resale rules | Check the exact condition against the output. Record the credit line and limits. |
| **C — Clearance required** | No usable licence found, or explicitly restricted | © all rights reserved, league/broadcaster match footage, film/TV/game clips, music, fan scene packs, "no copyright" claims without proof, unknown licence | Do not present as cleared. Link/embed where appropriate, ask the user to license it, or pick a clearable alternative. |

**Default to C when the licence is unknown.** "Found on Google", "free download site" and "credit to owner" are not licences.

### Quick decisions

| Term you see | Commercial edit? | Modify/crop? | Credit? | Verdict |
|---|---|---|---|---|
| CC0 / Public Domain Mark | Yes | Yes | Not required | A |
| Public domain (author dead 70+ years, US federal work) | Usually | Usually | Not required | A, after checking edge cases |
| CC BY 4.0 | Yes | Yes | Required, plus link and indication of changes | B |
| CC BY-SA 4.0 | Yes, but derivatives must be shared under the same licence | Yes, with share-alike | Required | B — avoid in client work unless share-alike is acceptable |
| CC BY-NC / NC variants | **No** (non-commercial only) | Yes | Required | Not usable for ads, sponsored or monetised promotional work; treat as C for commercial |
| CC BY-ND / ND variants | Yes under the licence | **No derivatives** (trimming/cropping/overlaying can count) | Required | C for video editing unless cleared |
| CC BY-NC-ND | No | No | Required | C for any edited/commercial output |
| Editorial use only | News/commentary/education only | Sometimes | Required | B only for editorial output; never for ads or brand films |
| "Free for personal use" | No | Varies | Varies | C for client/brand work |
| No licence statement | Unknown | Unknown | Unknown | C until verified with the rights holder |

## 2. Category notes

### Creative Commons

- Identify the **version** too; older CC licences lack some protections and wording varies by port.
- CC BY requires: title (if supplied), author, source link, licence name/link, and an indication that changes were made (e.g. "clipped, cropped to 9:16, colour graded").
- NC is judged by the use, not the user. A brand-sponsored video or a monetised ad is commercial even if a creator personally edits it.
- ND forbids sharing adaptations. Overlaying text, dubbing, cutting to music or remixing can create an adaptation. Do not put ND clips in an edited video without permission.
- SA can require the whole derivative work to carry the same licence. Avoid in client work unless the user accepts it.
- "CC" in a YouTube description or thumbnail is not proof; find the licence link and check the creator actually owns the footage (official channels sometimes mark reuploaded broadcast clips CC by mistake).

### Stock and public-domain libraries

- Each stock site has its own licence, not a universal "free stock" rule. Read the item page: Pexels, Pixabay, Unsplash, Mixkit and Coverr all have exclusions (no reselling unmodified copies, no competing library, no implied endorsement, editorial-only items).
- People, logos, trademarks and private property in a photo or clip are not automatically licensed by the copyright licence. Commercial use can need a model or property release.
- Government works are usually public domain in their home country, but: NASA excludes its insignia and third-party material; other agencies may host contractor or donated footage; other countries' governments often assert copyright. Check the item.
- Museums and archives: "open access" usually means the image of a public-domain work is CC0, but the object's underlying rights or cultural sensitivities can add restrictions (especially living artists, indigenous cultural material, and some national collections).

### Official press kits and brand assets

- Press rooms usually grant use for **editorial coverage of the brand/product**, not for implying endorsement or for reselling assets.
- Terms may require: no modification of logos, no use in a way that suggests partnership, no use after a campaign ends, or a link back. Read the media usage terms or FAQ.
- Product renders, trailers and keynote clips remain the brand's copyright. "Official" means high quality and clear ownership, not automatically tier A.

### Sport

- Match footage, highlights, onboards, team radio, coaching footage and even press-conference B-roll are usually owned by the league, tournament, club, federation or broadcaster. Official channels post it for promotion under their own terms.
- For **editorial/commentary** (news explainers, reviews, criticism), short, transformed excerpts with credit may be defensible in some jurisdictions under fair use/fair dealing. That is a legal judgement, not a default, and it does not protect a commercial ad or a clip dump.
- For **commercial, brand, sponsored or broadcast** work, get a licence: rights holder directly, or a sports wire/archive (SNTV, Reuters, AP, Getty, IMG Replay, Stats Perform). Budget and timeline decide whether to pursue this or change the creative.
- Embedding/linking the official upload is safer than reuploading, but embedding does not cure trademark, privacy or endorsement issues.
- Check the footage is the exact match: wrong season, wrong kit, pre-season friendly or a different code (rugby union vs league; American football vs association football).

### Film, TV, games, anime and scene packs

- Fan-uploaded "scene packs" are reuploads of copyrighted work. A "no copyright" title is not a licence.
- Official trailers and publisher clips are promotional assets with terms; game capture rules differ by publisher (some allow monetised videos, some restrict pre-release or music).
- For commentary/essay content, short transformed clips with credit may be defensible in some jurisdictions; for ads, brand films or thumbnails that suggest endorsement, clear them.
- When in doubt: use official press assets, capture the game yourself where permitted, or recreate the look with cleared footage.

### Platform terms

- YouTube, Vimeo, TikTok, Instagram and X grant their own platform licences and ban unauthorized downloading under their terms. A download tool does not grant copyright permission.
- Stop at login walls, paywalls, geo-blocks and DRM. Do not use cookie extraction, modified clients or third-party downloaders to bypass access controls.

### AI-generated fill

- Label generated footage or images in the edit and in `sources.json` (`license: "AI-generated; [tool]"`, tier A/B depending on tool terms).
- Never present generated footage as real footage of a real event or person, and do not generate a real person's likeness or voice for an ad without permission.
- Generated fill is for concepts, textures and missing transitions — not for factual claims, historical events or sport moments.

### Editorial versus commercial use

| Output | Usually | Watch |
|---|---|---|
| News segment, explainer, review, commentary, classroom | Editorial | Still fact-check, credit, keep clips short and transformed, avoid defaming people or implying endorsement |
| Brand film, product launch, ad, sponsored post, sales deck, pitch video | Commercial | Needs commercial licences, releases and trademark clearance; editorial-only assets are not allowed |
| Monetised YouTube channel | Mixed | Ads/sponsorships around the video lean commercial; editorial commentary may still be defensible, but stock/CC/owned assets are the safe base |
| Internal moodboard or draft | Reference | Do not publish or export to clients as final without clearing |

## 3. Provenance record

Keep one `sources.json` per project. Write entries when you select or even shortlist an asset; update when you download, trim or render. Never reconstruct sources from memory at the end.

```json
{
  "project": "f1-2021-title-edit",
  "updated": "2026-12-21",
  "assets": [
    {
      "shot": "03",
      "beat": "Final-lap overtake",
      "file": "assets/03_f1_final_lap.mp4",
      "source_url": "https://www.youtube.com/watch?v=VIDEO_ID",
      "direct_url": null,
      "publisher": "Formula 1",
      "creator": "Formula 1",
      "title": "Race Highlights | 2021 Abu Dhabi Grand Prix",
      "license": "Standard YouTube licence (© Formula 1)",
      "license_url": "https://www.youtube.com/static?template=terms",
      "rights_tier": "C",
      "use_basis": "editorial commentary; embed/link or license before commercial use",
      "attribution": "Formula 1, 2021 Abu Dhabi Grand Prix race highlights, 00:04:25–00:04:43",
      "in_timecode": "00:04:25-00:04:43",
      "downloaded": "2026-12-21",
      "changes": "trimmed, cropped to 9:16, graded",
      "evidence": "description + channel owner checked 2026-12-21",
      "notes": "Official F1 channel; not CC; no reuse licence granted."
    }
  ]
}
```

Minimum fields for every asset: `shot`, `file` (or `proposed: true`), `source_url`, `publisher`/`creator`, `license`, `license_url` (if any), `rights_tier`, `use_basis`, `attribution`, `downloaded` (or `checked`), `changes`.

Tier C assets that are embedded or linked rather than downloaded should be marked `"use": "link|embed"` and included in the credits with their copyright notice.

### `CREDITS.md` template

```markdown
# Credits and rights

## Open / licensed assets
- Shot 01 — "Factory floor, 1962" — Author Name — CC BY 4.0 — Source URL — clipped and colour graded.
  Licence: https://creativecommons.org/licenses/by/4.0/

## Third-party editorial footage (not licensed for reuse)
- Shot 03 — "2021 Abu Dhabi Grand Prix race highlights" — © Formula 1 — Source URL — 00:04:25–00:04:43.
  Used for commentary; not licensed for commercial use. Embed/link or obtain a licence before paid use.

## Generated or recreated elements
- Shot 07 — animated lap-time chart built from official timing data (recreated, not broadcast footage).

## Music and sound
- Track — Artist — Licence — Source URL.
```

## 4. Final checks before delivery

- [ ] Every used file has a `sources.json` entry and a matching credit line (or a recorded "credit not required" with the licence).
- [ ] No tier C asset is described as "free", "licensed", "CC" or "public domain" unless the evidence says so.
- [ ] NC/ND/SA restrictions were checked against the actual use; commercial work has no NC or ND assets.
- [ ] People, logos, trademarks and locations in the frame do not imply endorsement; sensitive uses were escalated.
- [ ] Official/press assets are within their stated purpose (usually editorial coverage, not advertising).
- [ ] Generated or recreated shots are labelled and were not used for factual claims about real events.
- [ ] Unfilled beats are listed with what was tried and the suggested licensed or recreated fallback.

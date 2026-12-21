# Source directory

Checked 2026-12-21. Access rules and licences change; the item page always beats this table. "No key" means an agent can search without an account, not that plain `curl` will always get through: many sites challenge bots. When a site blocks you, use its API, open it in a browser, or move to the next source. Do not bypass challenges.

Licence notes below are factual signals, not clearance: the user decides whether to use an asset and is responsible for permissions and compliance. See [DISCLAIMER.md](../DISCLAIMER.md). For one-pass searching and downloading, use `python3 skills/source-anything/scripts/sa.py find "<subject>" [--pack NAME] [--download N]` and `sa.py download URL`; `scout.py` remains available standalone.

## Route by need

| Need | First stop | Then | If nothing fits |
|---|---|---|---|
| Generic B-roll | Pexels, Mixkit, Coverr | Pixabay, Wikimedia Commons | Design a motion graphic or generate and label it |
| A named person, team, brand, product or place | Their own site, newsroom, press kit or official channel | Wikimedia Commons, Openverse, news wires | Licensed agency or recreate |
| A launch, keynote or event | Official event page, newsroom and YouTube channel | Trade press and attendee footage | Press assets from the exhibitor or organiser |
| Sport highlights or moments | Official league, team, federation or broadcaster channels | Wikimedia Commons, Internet Archive, fan communities | Licensed sport wires (match footage is usually flagged tier C) |
| History or archive | Internet Archive, Library of Congress, national archives, Wikimedia Commons | BFI, NFB, museums, Europeana | Licensed archive house |
| Science, space, nature | NASA, ESA/Hubble/Webb, NOAA, USGS, Smithsonian | Wikimedia Commons, Openverse | Licensed agency or recreate with data |
| Photos or illustrations | Wikimedia Commons, Openverse, Unsplash, Pexels | Museum open access, Flickr Commons | Official press image or generate |
| Music or sound effects | Freesound (CC0 filter), Mixkit, Pixabay | Incompetech, Free Music Archive, Jamendo, ccMixter | Licensed library or generate |
| Reference or pacing | film-grab, ShotDeck, Mobbin, Refs | Are.na, Vimeo Staff Picks | Reference only — do not ship frames as footage |

## 1. Stock footage and photos (generic)

| Source | Best for | Access | Licence check |
|---|---|---|---|
| [Pexels](https://www.pexels.com/videos/) | Generic lifestyle, city, nature, business, people, vertical video | Site search; official API with free key at [pexels.com/api](https://www.pexels.com/api/). CLI optional source `pexels` when `PEXELS_API_KEY` is set | [Pexels License](https://www.pexels.com/license/): commercial use allowed, attribution appreciated; no reselling unmodified clips, no implying endorsement. Check identifiable people. |
| [Pixabay](https://pixabay.com/videos/) | Broad stock video and photos, second opinion to Pexels | Site search; official API with free key via [API docs](https://pixabay.com/api/docs/). CLI optional source `pixabay` when `PIXABAY_API_KEY` is set | [Pixabay Content License](https://pixabay.com/service/license-summary/): commercial use allowed, no attribution; no standalone redistribution, no mass automated downloads. Check each item. |
| [Mixkit](https://mixkit.co/free-stock-video/) | No-key stock video, music and SFX | Site search; direct files. No public search API: use the CLI stock prompt/site search | [Mixkit Licences](https://mixkit.co/license/): Free items are commercial-safe; some items sit under a Restricted licence. Check the item. |
| [Coverr](https://coverr.co/) | Quick no-key B-roll, vertical clips | Site search; direct files. No public search API: use the CLI stock prompt/site search | [Coverr licence](https://coverr.co/license): free items are commercial-safe; premium and `user-ai-*` items are mixed into search. Filter them out and check the item. |
| [Unsplash](https://unsplash.com/) | High-quality photos, not a video library | Site search; official API with free key. CLI optional image source `unsplash` when `UNSPLASH_ACCESS_KEY` is set | [Unsplash License](https://unsplash.com/license): free use; no selling unmodified copies or building a competing library. Photos, not clearance for people or brands inside them. |
| [Openverse](https://openverse.org/) | One search across CC/PD images from Flickr, museums and more | API with no key: `api.openverse.org/v1/images/?q=...`; anonymous rate limits | Mixed: CC0/PD to CC BY-NC-ND. Filter for commercial use and modification, then confirm at the source. |
| [Wikimedia Commons](https://commons.wikimedia.org/) | Real places, events, people, clubs, landmarks, historical and local footage | API and category pages; no key. Send a descriptive User-Agent with contact (`SOURCE_ANYTHING_CONTACT`) and pace requests | Per file. Many are CC BY / CC BY-SA and need credit; some are PD or CC0. Read the file page. Videos are often WebM/OGV and need transcoding. |

## 2. Open, archival and public-domain media

| Source | Best for | Access and licence check |
|---|---|---|
| [Internet Archive](https://archive.org/) | Films, TV, radio, ephemera, old sport, industrial and educational film | Advanced search API, no key. Licence is often missing even when a film looks public domain: open the item and check `licenseurl`, `rights` and collection notes. Prefer clear collections such as [Prelinger](https://archive.org/details/prelinger), but still check each item. |
| [Wikimedia Commons](https://commons.wikimedia.org/) | Historic and current footage with readable per-file licences; sports categories; government films | API, no key. Search with `filetype:video` or `filetype:bitmap`. Check author, source and licence on each file page. |
| [Library of Congress](https://www.loc.gov/free-to-use/) | US history, photos, prints, early film, maps, music | Free-to-use sets are a shortcut, not a blanket licence; read the rights advisory on each item. Bulk download can be blocked by bot protection. |
| [NASA Image and Video Library](https://images.nasa.gov/) | Spaceflight, Earth science, launches, astronauts, mission footage | API, no key. NASA material is generally not copyrighted, but logos, mission patches, third-party footage and identifiable people carry limits. Follow [NASA media guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/); no implied endorsement. |
| [ESA/Hubble](https://esahubble.org/) and [ESA/Webb](https://esawebb.org/) | Space imagery and some video | Mostly CC BY 4.0 unless noted; credit ESA/Hubble/Webb and the named contributors. Check each caption. |
| [NOAA](https://www.noaa.gov/) and [USGS](https://www.usgs.gov/) | Weather, ocean, earthquakes, landscapes, wildlife | US-government works are generally public domain; check for third-party and contractor material. |
| [US National Archives Catalog](https://catalog.archives.gov/) | US federal records, military, civil rights, government film | Generally public domain as federal records; donor and third-party restrictions exist. Check the item scope note. |
| [Smithsonian Open Access](https://www.si.edu/openaccess) | Museum objects, portraits, specimens, art, photography | CC0 for items marked open access; not everything in the collection is open. |
| [The Met Collection](https://www.metmuseum.org/art/collection) | Art, artefacts, historical images | Open Access images of public-domain works are CC0; check the object's Open Access flag and API terms. |
| [Art Institute of Chicago](https://www.artic.edu/collection) | Art and photography | Public-domain images are open access/CC0; check the object. |
| [Rijksmuseum data services](https://data.rijksmuseum.nl/) | Dutch Golden Age and museum objects | Public-domain images; APIs and bulk data are documented separately. Check object rights. |
| [Europeana](https://www.europeana.eu/en) and [DPLA](https://dp.la/) | Aggregated European and US library/museum material | Aggregators: every item carries its own rights statement. Confirm at the holding institution. |
| [BFI Player free collection](https://player.bfi.org.uk/free) | British archive film, early sport, documentary | Free to watch is not free to reuse. Archive clips are licensed separately by the BFI or the rights holder. |
| [National Film Board of Canada](https://www.nfb.ca/) | Canadian documentary and animation | Free streaming; embedding and reuse are governed by NFB terms. Do not assume downloads are licensed. |
| [NFSA](https://www.nfsa.gov.au/), [Archives New Zealand](https://www.archives.govt.nz/), [IWM](https://www.iwm.org.uk/collections), [The National Archives (UK)](https://www.nationalarchives.gov.uk/) | National and conflict archives | Per-item licences; many allow personal/research use only. Check the item and contact the archive for reuse. |

## 3. Video platforms and communities

| Source | Best for | How to use it |
|---|---|---|
| YouTube | Official channels, keynotes, highlights, interviews, press conferences, scene packs | Official channels and playlists first. For search, use the Filters panel, `sa.py find` and `yt-dlp` metadata-only discovery (see `search-playbooks.md`). Downloading is governed by YouTube's terms and the rights holder's licence; downloading is not a reuse licence. |
| Vimeo | Brand films, shorts, animation, CC-licensed uploads | Search filters include licence; still verify on the page. API exists but is optional. |
| Dailymotion | News and entertainment clips, especially in Europe and South Asia | Useful for discovery; check the uploader and original rights holder. |
| Reddit | Fastest index of "which moment exists" and mirror links | Search `site:reddit.com/r/<sub> "<subject>"`; treat clips as leads to the original broadcaster, not as a licence. |
| X, Instagram, TikTok | Live, locker-room, fan and brand clips | Many are phone-only, watermarked or not downloadable. Find the original uploader, request permission, or use the official channel version. |
| [Liquipedia](https://liquipedia.net/) and [HLTV](https://www.hltv.org/) | Esports schedules, results and match context | Use for finding the event, teams and date; then find the official broadcast or publisher channel. |

`sa.py find` searches YouTube and the open sources together and can download the top candidates per shot angle. Open ranking and `--download-open` prefer known open licences (Wikimedia PD/CC, known CC/stock terms) and better resolution/duration over unknown-licence Archive reuploads, surface the pick reason in Markdown/JSON, and skip candidates without usable media; explicit `download` calls remain allowed regardless of licence tier. The optional stock lane (`--sources stock`, `pexels`, `pixabay`, `unsplash`; keys `PEXELS_API_KEY`, `PIXABAY_API_KEY`, `UNSPLASH_ACCESS_KEY`) uses official APIs only when keys are set; keyless runs print a lane-3 stock-search prompt with citation/licence caveats. `sa.py download URL` handles a direct media URL, a yt-dlp-supported site or a page with an embedded player (`--embedded` parses the page HTML; `sa.py inspect URL` lists candidates first). A download is an action, not a licence: record the signal and let the user decide on clearance.

## 4. Images, logos, GIFs and screenshots

| Need | First stops | Notes |
|---|---|---|
| Photos of real people, places, events | Wikimedia Commons, Openverse, Flickr Commons, official press kits | Check who is in the frame and whether the licence covers people or trademarks; a CC photo does not grant personality rights. |
| Open-access art and artefacts | Smithsonian Open Access, The Met, Art Institute of Chicago, Rijksmuseum | Prefer the institution's own download and credit line. |
| Brand logos and product renders | Official brand/newsroom media kit, then Wikimedia logo files | [Simple Icons](https://simpleicons.org/) and [SVGL](https://svgl.app/) have clean SVG marks, but the trademark is not licensed by the icon set. Do not imply endorsement. |
| Icons | [Lucide](https://lucide.dev/), [Iconify](https://iconify.design/) | Lucide is ISC. Iconify mixes sets: check the set licence (CC BY, GPL, NC, etc.) before shipping. |
| GIFs and memes | [GIPHY](https://giphy.com/) (API key), [Klipy](https://klipy.com/) (API key), [Know Your Meme](https://www.knowyourmeme.com/) for origin | GIPHY/Klipy API terms and underlying rights vary; Know Your Meme is context, not a licence. Safer: make your own GIF from cleared footage. |
| UI screenshots and web history | Official press kit, own browser capture, [Wayback Machine](https://web.archive.org/) | A screenshot of a public page is still a copy of that page. Use for commentary/editorial; ask permission for ads. |
| Maps, charts, textures | Official data portals, [Natural Earth](https://www.naturalearthdata.com/), [OpenStreetMap](https://www.openstreetmap.org/copyright) | Natural Earth is public domain; OSM needs attribution (ODbL). Check each data portal's licence. |

## 5. Launch videos, keynotes and press assets

Almost every major launch has an official replay, a launch film, and a press kit with logos, product renders and often B-roll. Start there before searching stock or YouTube reuploads.

| Owner | Official rooms | What is usually there |
|---|---|---|
| Apple | [Apple Events](https://www.apple.com/apple-events/) · [Newsroom](https://www.apple.com/newsroom/) | Keynotes, product films, press images; WWDC session videos on Apple's developer site. |
| Google | [Google I/O](https://io.google/) · [The Keyword](https://blog.google/) | I/O keynotes and sessions, Pixel/Android launches, product trailers; Google Developers YouTube channels. |
| Microsoft | [Build](https://build.microsoft.com/) · [Microsoft News](https://news.microsoft.com/) | Build/Ignite keynotes, Windows/Surface announcements, press assets. |
| Samsung | [Samsung Global Newsroom](https://news.samsung.com/global/) | Unpacked keynotes, Galaxy press kits, product images and specs. |
| OpenAI | [OpenAI News](https://openai.com/news/) | Launch posts, DevDay demos, product films; check the official YouTube channel. |
| Meta | [Meta Newsroom](https://about.fb.com/news/) | Connect keynotes, product demos, press materials. |
| NVIDIA | [NVIDIA Newsroom](https://nvidianews.nvidia.com/) | GTC keynotes, chip/software demos, press releases. |
| Tesla | [Tesla Investor Relations](https://ir.tesla.com/) | Deliveries, earnings, launch events and filings; reusable press assets are limited. |
| SpaceX | [SpaceX Updates](https://www.spacex.com/updates) | Launch and Starship webcasts, mission recaps; pair with NASA footage for crewed missions. |
| Amazon devices | [About Amazon — Devices](https://www.aboutamazon.com/news/devices) | Device launch events, product news, press materials. |
| Event stages | [CES](https://www.ces.tech/) · [MWC Barcelona](https://www.mwcbarcelona.com/) · [IFA](https://www.ifa-berlin.com/) | Keynotes and exhibitor showcases; reusable assets usually live on the exhibitor's own newsroom. |
| Trade press | [The Verge](https://www.theverge.com/) · [TechCrunch](https://techcrunch.com/) | Hands-ons, event recaps, launch coverage. Copyrighted editorial — embed, credit or clear; it is not stock. |

**Finder patterns for launches**

- `<brand> newsroom <product> press kit`, `<product> press assets`, `<brand> media kit`, `<brand> brand guidelines`
- `<event> <year> keynote full`, `<product> launch film`, `<product> official trailer`, `<product> hands-on`
- `site:youtube.com "<product>" keynote`; then open the official channel's Videos or Playlists tab.
- To pull media embedded on a press or launch page, run `sa.py inspect URL` to list candidates and `sa.py download URL --embedded` to fetch them; the extractor records CC/licence links when present.
- Press rooms live under paths such as `/newsroom`, `/news`, `/press`, `/media`, `/brand` or `/investors`; find them by search instead of guessing deep links.

## 6. Anything else: entity cheat sheet

| Subject | First-party | Open / archive | Platform or licensed |
|---|---|---|---|
| Athlete, founder, celebrity, official | Personal site, club/team/employer newsroom, official social channels | Wikimedia Commons photos, Openverse, archive interviews | Broadcaster interviews, press conferences, wires (AP/Reuters/Getty) |
| Company or startup | Newsroom, press kit, official YouTube, investor relations, docs/blog | Wikimedia Commons offices/logos, Wayback screenshots | Tech press B-roll, conference talks, stock |
| City, landmark, stadium, venue | Tourism board, film office, venue press kit, official channel | Wikimedia Commons (photos/video), stock libraries, national archives | Drone/walking tours on YouTube/Vimeo (check licence), licensed aerial libraries |
| Product or device | Brand press kit, launch event, official product film and renders | Wikimedia Commons product photos, Openverse | Reviewer footage (The Verge, MKBHD, etc.) — embed/ask; stock lookalikes are not the product |
| History, politics, conflict | Government and institutional archives | Internet Archive, Library of Congress, NARA, IWM, national archives, Wikimedia Commons, BFI | Getty, Reuters, AP, CriticalPast and other licensed archives |
| Science, health, nature | NASA, ESA, NOAA, USGS, universities, journals' press offices | Wikimedia Commons, Openverse, museum open access | Licensed science libraries; recreate diagrams/charts from data |
| Film, TV, game or anime | Studio/publisher press site, official trailer and channel, game press kit | Wikimedia Commons stills/logos (limited), Internet Archive for old/public-domain works | Fan scene packs (usually flagged tier C), official clips; game capture from publisher or your own capture |
| Music artist or tour | Label/artist press site, official channels, festival press office | Wikimedia Commons photos, archive concert footage | Broadcaster/festival clips, wires (usually flagged tier C; licensed routes for clearance) |

## 7. Audio quick picks (adjacent, not the main job)

| Need | First stops | Check |
|---|---|---|
| Sound effects | [Freesound](https://freesound.org/) API with a CC0 filter; [Mixkit SFX](https://mixkit.co/free-sound-effects/); [Kenney audio](https://kenney.nl/assets/category:Audio) | Freesound mixes CC0 with NC/Sampling+; filter first. Kenney packs are CC0. Check Mixkit items. |
| Music beds | [Mixkit Music](https://mixkit.co/free-stock-music/), [Incompetech](https://incompetech.com/music/royalty-free/music.html), [Free Music Archive](https://freemusicarchive.org/), [Jamendo](https://www.jamendo.com/), [ccMixter](https://ccmixter.org/) | Per-track licence. Incompetech asks for credit unless you buy a licence. |
| One-search CC audio | [Openverse audio](https://openverse.org/) API | Can be slow; licence varies per track. |
| Non-commercial only | [BBC Sound Effects](https://sound-effects.bbcrewind.co.uk/) | RemArc licence bars commercial use; do not ship in paid or sponsored work. |

## 8. Reference and taste (research only)

Use these to decide pacing, framing, colour or UI — they are research references, not footage to ship as your own.

- [film-grab](https://film-grab.com/) — film frames by title
- [ShotDeck](https://shotdeck.com/) — searchable film stills (paid account)
- [Mobbin](https://mobbin.com/) — real app and web UI flows
- [Refs](https://refs.video/) — launch-film pacing and stats
- [Are.na](https://www.are.na/) — moodboards and visual research
- Vimeo Staff Picks — short-form craft

Next: `sports.md` for league, team, federation and archive routes by sport; `search-playbooks.md` for commands; `rights.md` for licence signals and provenance records.

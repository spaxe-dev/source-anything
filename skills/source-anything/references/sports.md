# Sports playbooks

Sports footage is the most tightly owned footage on the internet. Leagues, teams, tournaments and broadcasters claim match action, highlights, onboards, radio, interviews and often press-conference B-roll. **Treat every clip as flagged clearance-required (tier C) unless a licence says otherwise.** An official upload proves the clip exists and tells you who owns it; it is not a reuse licence.

Those are licence signals, not a block: `sa.py find` and `sa.py download` fetch candidates and record the signals, and the user makes the final call (see [DISCLAIMER.md](../DISCLAIMER.md)).

Every sport uses the same four layers:

1. **Official / rights-holder** — best quality and the fastest way to find the exact moment. Use for finding and downloading candidates, linking/embedding, and as the starting point for a licence.
2. **Open / archive** — Wikimedia Commons, Internet Archive, national archives. Good for history, lower-tier and amateur sport, and occasional CC-licensed uploads; thin for recent top-flight action.
3. **Community / reference** — subreddits, fan channels, stats sites. Fastest for "does this moment exist?" Trace every clip back to the original rights holder.
4. **Licensed** — league/broadcaster/team media office or a sports wire (see the bottom of this file). The route to offer when the user needs a cleared copy for ads, brand films, broadcast or anything needing certainty.

For one-pass searching and downloading, run `python3 skills/source-anything/scripts/sa.py find "<subject>" --pack <sport> --download N` (add `--download-open N` for open archives, `--out DIR` to choose the folder). Available packs: `motorsport`, `cricket`, `football`, `american-football`, `rugby`, `basketball`; see `search-playbooks.md` for the shot angles and flags.

Handles below are official YouTube channels verified on 2026-12-21 unless marked otherwise. Always confirm from the official site, since handles change.

---

## Formula 1 and motorsport

**Official first**

- [Formula1.com](https://www.formula1.com/) — race highlights, onboards, team radio, features, press conferences.
- [@Formula1 on YouTube](https://www.youtube.com/@Formula1) — the same packages plus live-event extras.
- [F1 TV](https://f1tv.formula1.com/) — paid full-race replays, onboards and archive; subscription terms apply.
- [FIA](https://www.fia.com/) — governing body: decisions, documents, press releases.
- Teams' own sites and channels — launch films, factory B-roll, race recaps, driver features.
- Other series: [Formula E](https://www.fiaformulae.com/), [MotoGP](https://www.motogp.com/), [WRC](https://www.wrc.com/), [IndyCar](https://www.indycar.com/), [NASCAR](https://www.nascar.com/), [FIA WEC](https://www.fiawec.com/). Each has its own rights holder and YouTube channel.

**Open and archive**

- Wikimedia Commons: search `filetype:video Formula One`, driver names, team names or circuit names. Limited and mostly older or CC-licensed uploads.
- Internet Archive: historic season reviews and recorded broadcasts exist, but most items carry no licence. Open the item and check before using.

**Community and reference**

- [r/formula1](https://www.reddit.com/r/formula1/) for clip discovery and context; posts are usually reuploads of broadcast footage.
- Autosport, Motorsport.com and official F1 timing/stats for facts and context.

**Search like a fan**

- `<race> <year> race highlights`, `F1 <race> <year> extended highlights`
- `<driver> onboard pole lap <track> <year>`, `<driver> team radio <race> <year>`
- `<team> car launch <year>`, `<team> factory tour`, `<race> podium celebration`

`sa.py find` pack: `--pack motorsport` (onboard, overtakes, pole lap, podium celebration, helmet, race start, interview, title win).

**Watch for:** F1.com and YouTube clips are region-blocked in some countries; F1 TV is paid; sponsor boards, broadcast graphics and team radio overlays are part of the frame. Official race highlights are edited packages, not clean isolated action.

---

## Cricket

**Official first**

- [ICC](https://www.icc-cricket.com/) and [@ICC](https://www.youtube.com/@ICC) — World Cups, global tournaments, men's and women's internationals, highlights and features. ICC also runs its own streaming/DTC offering via its site.
- [BCCI](https://www.bcci.tv/) — India home internationals; [IPL](https://www.iplt20.com/) for the Indian Premier League.
- [ECB](https://www.ecb.co.uk/) — England and Wales; [Cricket Australia](https://www.cricket.com.au/) and [@cricketcomau](https://www.youtube.com/@cricketcomau); [NZC](https://nzc.nz/); [Cricket South Africa](https://cricket.co.za/); [PCB](https://www.pcb.com.pk/); [Cricket West Indies](https://www.cricketwestindies.org/); [Afghanistan Cricket Board](https://cricket.af/); Sri Lanka Cricket at `srilankacricket.lk`.
- Franchise leagues: IPL, WPL, BBL, SA20, ILT20, CPL, The Hundred, PSL — each has its own site and channel, and its own rights.
- Broadcasters with highlight packages include JioHotstar (India), Sky Sports (UK), Willow TV (US), Fox Cricket (Australia) and SuperSport (Africa); availability and rights vary by territory.

**Open and archive**

- Wikimedia Commons: `filetype:video cricket`, plus `filetype:video` with player, club or stadium names. Strongest for club, associate, women's and domestic cricket uploaded by creators.
- Internet Archive: old tours, documentaries and recorded broadcasts; verify licence on every item.
- BFI and other national archives for very early cricket film (licensed reuse, not free).

**Community and reference**

- [r/Cricket](https://www.reddit.com/r/Cricket/) and national cricket subreddits for clip discovery.
- [ESPNcricinfo](https://www.espncricinfo.com/) for scorecards, reports and ball-by-ball context; it is a reference, not a footage licence.

**Search like a fan**

- `<team> vs <team> <format> highlights <year>`, `<series> <year> final highlights`
- `<player> batting highlights`, `<player> bowling spell`, `<player> century <opponent>`
- `Women's <event> <year> final highlights`, `IPL <year> final highlights`, `<team> press conference`

`sa.py find` pack: `--pack cricket` (batting, bowling, wicket, six, century celebration, crowd, interview, training).

**Watch for:** rights are split by territory, format and broadcaster; the host board's channel, the visiting board's channel and the broadcaster may each post different clips. Highlights are geo-blocked in many markets.

---

## Football (association football / "soccer")

If the user says "football, not soccer", this is the code they mean. Search with both "football" and "soccer", because US platforms label it soccer.

**Official first**

- [FIFA](https://www.fifa.com/) and [FIFA+](https://www.plus.fifa.com/) — World Cup content, archive matches and documentaries; free availability varies by region.
- Confederations: [UEFA](https://www.uefa.com/) and [UEFA.tv](https://www.uefa.tv/), [CONMEBOL](https://www.conmebol.com/), [AFC](https://www.the-afc.com/), [CAF](https://www.cafonline.org/), [CONCACAF](https://www.concacaf.com/).
- Leagues: [Premier League](https://www.premierleague.com/), [LaLiga](https://www.laliga.com/en-GB), [Bundesliga](https://www.bundesliga.com/en/bundesliga), [Serie A](https://en.legaseriea.it/), [Ligue 1](https://www.ligue1.com/), [MLS](https://www.mlssoccer.com/), plus women's leagues.
- National associations and clubs: [England Football](https://www.englandfootball.com/), [US Soccer](https://www.ussoccer.com/), and every club's own site and channel (launch films, training, interviews, goal recaps).
- Verified YouTube channels: [@FIFA](https://www.youtube.com/@FIFA), [@UEFA](https://www.youtube.com/@UEFA), [@premierleague](https://www.youtube.com/@premierleague), [@EnglandFootball](https://www.youtube.com/@EnglandFootball), [@USMNT](https://www.youtube.com/@USMNT), [@SkySportsFootball](https://www.youtube.com/@SkySportsFootball) (broadcaster).

**Open and archive**

- Wikimedia Commons: search `filetype:video football`, `filetype:video soccer`, plus club, stadium and national-team names. Good for women's football, lower leagues, fan culture and historic clubs.
- Internet Archive: old finals, documentaries and fan uploads — licence varies, often absent.
- BFI and national film archives for early football film (licensed).

**Community and reference**

- [r/soccer](https://www.reddit.com/r/soccer/), r/football, r/WomensSoccer and club subreddits.
- Broadcasters and studios: Sky Sports Football, CBS Sports Golazo, ESPN FC, TNT Sports, beIN Sports, 433 — clips and analysis, all rights-holder content.
- BBC Sport, The Guardian and official league sites for facts.

**Search like a fan**

- `<team> vs <team> highlights <date>`, `<match> extended highlights`
- `<player> all goals <season>`, `<final> <year> trophy lift`
- `<club> <player> unveiling`, `<player> interview <club>`, `<team> training <date>`
- `<stadium> atmosphere`, `<player> skills`

`sa.py find` pack: `--pack football` (goals, skills, celebration, crowd, interview, training, press conference).

**Watch for:** goal clips are claimed within minutes; fan uploads disappear fast. League highlights packages are official but broadcaster-licensed. The Premier League archive is represented by IMG Replay; clubs and leagues have their own licensing desks.

---

## American football (gridiron)

Use this section when "football" means the US game or the context is NFL, college or Super Bowl.

**Official first**

- [NFL Videos](https://www.nfl.com/videos/) and [@NFL](https://www.youtube.com/@NFL) — game highlights, mic'd up, top-10 features, press conferences.
- [NFL Communications](https://nflcommunications.com/) — releases, transcripts and media information.
- [College Football Playoff](https://collegefootballplayoff.com/), [NCAA football](https://www.ncaa.com/sports/football), conference networks and school athletics sites.
- [CFL](https://www.cfl.ca/) and [UFL](https://www.theufl.com/).

**Open and archive**

- Wikimedia Commons: mostly college, high-school, arena and international football; very little NFL.
- Internet Archive: historic college games, coaches' films and some pro recordings — verify rights per item.
- NFL Films is a rights-managed archive, not an open source.

**Community and reference**

- [r/nfl](https://www.reddit.com/r/nfl/), r/CFB and team subreddits.
- ESPN, CBS Sports, NFL Network and Pro Football Reference for context and stats.

**Search like a fan**

- `<team> vs <team> highlights <week> <year>`, `Super Bowl <number> highlights`
- `NFL top 10 <topic>`, `NFL mic'd up <year>`, `<player> highlights`
- `CFB <team> highlights <year>`, `NFL draft <player> college highlights`

`sa.py find` pack: `--pack american-football` (touchdowns, catches, celebration, interview, draft highlights, mic'd up).

**Watch for:** the NFL and college conferences enforce clip rights tightly; "mic'd up" and top-10 segments are produced features, not clean game B-roll.

---

## Rugby (union and league)

Rugby union and rugby league are different sports with different rights holders. Ask which one if the context does not make it obvious, or cover both and label each.

**Rugby union — official first**

- [World Rugby](https://www.world.rugby/) and [@WorldRugby](https://www.youtube.com/@WorldRugby) — World Cup, internationals, highlights, features.
- [Six Nations](https://www.sixnationsrugby.com/) and [@SixNationsRugby](https://www.youtube.com/@SixNationsRugby).
- [United Rugby Championship](https://www.unitedrugby.com/), [Premiership Rugby](https://www.premiershiprugby.com/), [Top 14 / LNR](https://www.lnr.fr/), [Investec Champions Cup](https://epcrugby.com/champions-cup/video), [Super Rugby Pacific](https://www.super.rugby/).
- National unions: [All Blacks](https://www.allblacks.com/), [Springboks](https://www.springboks.rugby/), [Rugby Australia](https://www.rugby.com.au/), [England Rugby](https://www.englandrugby.com/), [Irish Rugby](https://www.irishrugby.ie/), [Scottish Rugby](https://www.scottishrugby.org/), [Welsh Rugby Union](https://www.wru.wales/), [British & Irish Lions](https://www.lionsrugby.com/).

**Rugby league — official first**

- [NRL](https://www.nrl.com/) and [@NRL](https://www.youtube.com/@NRL) — premiership, State of Origin, NRLW.
- [RFL](https://www.rugby-league.com/) and Super League for the UK game; national federations for internationals.

**Open and archive**

- Wikimedia Commons: `filetype:video rugby` (check whether the file is union or league), plus club and national-team names.
- Internet Archive for historic tours and documentaries — check licence.
- [BFI Player free collection](https://player.bfi.org.uk/free) has Edwardian rugby and football film; free to watch, licensed separately for reuse.

**Community and reference**

- [r/rugbyunion](https://www.reddit.com/r/rugbyunion/), [r/nrl](https://www.reddit.com/r/nrl/), r/superleague, r/rugbyleague.
- Planet Rugby, RugbyPass and broadcaster channels for clips and context.

**Search like a fan**

- `<team> vs <team> highlights <year>`, `Six Nations <year> highlights`
- `Rugby World Cup <year> final highlights`, `State of Origin <year> highlights`
- `<player> big hits`, `<player> try`, `Premiership <team> highlights`

`sa.py find` pack: `--pack rugby` (tries, big hits, celebration, interview, scrum, crowd).

**Watch for:** Six Nations, World Cup and State of Origin clips are heavily claimed. Do not label league footage as union or vice versa; competition branding differs by hemisphere.

---

## Basketball

**Official first**

- [NBA](https://www.nba.com/) and [NBA Video](https://www.nba.com/video); [@NBA](https://www.youtube.com/@NBA). NBA Media Central serves accredited media.
- [WNBA](https://www.wnba.com/) and [@WNBA](https://www.youtube.com/@WNBA); NBA G League.
- [FIBA](https://www.fiba.basketball/en) and [@FIBA](https://www.youtube.com/@FIBA) — World Cup, EuroBasket, Olympics qualifiers and more.
- [EuroLeague](https://www.euroleaguebasketball.net/euroleague/) and [@EuroLeague](https://www.youtube.com/@EuroLeague); domestic leagues such as [NBL](https://www.nbl.com.au/) and their teams.
- [NCAA basketball](https://www.ncaa.com/sports/basketball-men) and [women's NCAA](https://www.ncaa.com/sports/basketball-women) — March Madness and conference channels.

**Open and archive**

- Wikimedia Commons: `filetype:video basketball` — amateur, college, European and Asian league clips, some CC BY/SA.
- Internet Archive: historic games, clinics and documentaries; check licence.
- Olympics channel for Games basketball.

**Community and reference**

- [r/nba](https://www.reddit.com/r/nba/), [r/CollegeBasketball](https://www.reddit.com/r/CollegeBasketball/), [r/Euroleague](https://www.reddit.com/r/Euroleague/), r/wnba.
- Highlight channels: House of Highlights, Bleacher Report, NBA on TNT, ESPN, CBS Sports — all rights-holder content.
- Basketball-Reference for stats.

**Search like a fan**

- `<player> highlights <date>`, `<player> career high`, `<team> vs <team> highlights`
- `<player> top 10 plays`, `NBA draft <year> highlights`, `<player> college highlights`
- `EuroLeague <team> highlights`, `FIBA <event> <year> highlights`, `WNBA <player> highlights`, `March Madness <year> highlights`

`sa.py find` pack: `--pack basketball` (dunks, three pointers, celebration, crossover, interview, crowd).

**Watch for:** NBA highlight rights are aggressively enforced; college rights sit with schools, conferences and broadcasters; international rights sit with FIBA and the host broadcaster. WNBA and women's college clips are easier to find on official channels than in open libraries.

---

## Everything else: quick plays

| Sport | Official starts | Community / reference | Query hints |
|---|---|---|---|
| Olympics and multi-sport | [Olympics.com](https://www.olympics.com/), [@Olympics](https://www.youtube.com/@Olympics); international federations | r/olympics, r/sports | `<event> <year> final highlights`, `<athlete> <event> Olympics` |
| Tennis | [ATP Tour](https://www.atptour.com/en/video), [WTA](https://www.wtatennis.com/videos), [Wimbledon](https://www.wimbledon.com/), [US Open](https://www.usopen.org/), [Australian Open](https://ausopen.com/), [Roland-Garros](https://www.rolandgarros.com/en-us/); [@ATPTour](https://www.youtube.com/@ATPTour), [@WTA](https://www.youtube.com/@WTA), [@Wimbledon](https://www.youtube.com/@Wimbledon), [@usopen](https://www.youtube.com/@usopen), [@AustralianOpen](https://www.youtube.com/@AustralianOpen), [@rolandgarros](https://www.youtube.com/@rolandgarros) | r/tennis | `<player> vs <player> highlights`, `<tournament> <year> final highlights`, `<player> best points` |
| Golf | [PGA Tour](https://www.pgatour.com/video), [DP World Tour](https://www.europeantour.com/), [LPGA](https://www.lpga.com/videos), [Masters](https://www.masters.com/), [The R&A](https://www.randa.org/), [USGA](https://www.usga.org/); [@PGATour](https://www.youtube.com/@PGATour), [@DPWorldTour](https://www.youtube.com/@DPWorldTour), [@LPGA](https://www.youtube.com/@LPGA) | r/golf | `<player> final round highlights`, `<tournament> <year> highlights`, `<player> shot` |
| Athletics | [World Athletics](https://worldathletics.org/), [@WorldAthletics](https://www.youtube.com/@WorldAthletics), [Diamond League](https://www.diamondleague.com/) | r/trackandfield | `<event> <year> final`, `<athlete> <event>` |
| Cycling | [UCI](https://www.uci.org/), [@UCI](https://www.youtube.com/@UCI), [Tour de France](https://www.letour.fr/en/), [Giro](https://www.giroditalia.it/en/), [Vuelta](https://www.lavuelta.es/en/) | r/peloton | `<race> <year> final km`, `<stage> highlights`, `<rider> attack` |
| Combat sports | [UFC](https://www.ufc.com/video), [Matchroom Boxing](https://www.matchroomboxing.com/), [Top Rank](https://www.toprank.com/), [ONE](https://www.onefc.com/), [PFL](https://www.pflmma.com/); [@UFC](https://www.youtube.com/@UFC), [@MatchroomBoxing](https://www.youtube.com/@MatchroomBoxing), [@TopRank](https://www.youtube.com/@TopRank), [@ONEChampionship](https://www.youtube.com/@ONEChampionship) | r/MMA, r/Boxing | `<fighter> knockout`, `<event> highlights`, `<fighter> highlights` |
| Ice and field hockey | [NHL](https://www.nhl.com/), [IIHF](https://www.iihf.com/), [PWHL](https://www.thepwhl.com/); [@NHL](https://www.youtube.com/@NHL), [@IIHF](https://www.youtube.com/@IIHF) | r/hockey, r/fieldhockey | `<team> vs <team> highlights`, `<player> goals`, `IIHF <event> <year> highlights` |
| Baseball | [MLB](https://www.mlb.com/video), [MiLB](https://www.milb.com/), [WBSC](https://www.wbsc.org/); [@MLB](https://www.youtube.com/@MLB), [@MLBNetwork](https://www.youtube.com/@MLBNetwork) | r/baseball | `<team> vs <team> highlights`, `<player> home runs`, `World Baseball Classic <year> highlights` |
| Esports | [Liquipedia](https://liquipedia.net/), [lolesports](https://lolesports.com/), [HLTV](https://www.hltv.org/), publisher and tournament channels | r/leagueoflegends, r/GlobalOffensive, r/DotA2, r/ValorantCompetitive | `<team> vs <team> highlights`, `<event> <year> grand final`, `<player> highlights` |
| Kabaddi | [Pro Kabaddi](https://www.prokabaddi.com/), [@ProKabaddi](https://www.youtube.com/@ProKabaddi) | r/Kabaddi, Indian sports subreddits | `<team> highlights`, `<player> raid`, `Pro Kabaddi final highlights <season>` |
| Volleyball | [Volleyball World](https://en.volleyballworld.com/), [@volleyballworld](https://www.youtube.com/@volleyballworld) | r/volleyball | `<team> vs <team> highlights`, `Nations League <year> final` |
| Table tennis | [World Table Tennis](https://worldtabletennis.com/), ITTF channels | r/tabletennis | `<player> highlights`, `WTT <event> final highlights` |
| Snooker and darts | [WST](https://www.wst.tv/), [PDC](https://www.pdc.tv/) | r/snooker, r/Darts | `<player> 147`, `<match> final highlights`, `<player> nine darter` |
| Surfing and winter sports | [World Surf League](https://www.worldsurfleague.com/), [FIS](https://www.fis-ski.com/) | r/surfing, r/skiing, r/snowboarding | `<event> <year> final highlights`, `<athlete> run` |

For a sport not in this table: find the international federation, the main domestic league and the host broadcaster, then apply the same official → archive → community → licensed layers. The pattern scales to any sport or region.

---

## Licensed routes for sport

Use these when the use is commercial, broadcast, sponsored or otherwise needs certainty. Most require an account, contract or fee; never bypass their gates.

- **Rights holders directly** — the league, tournament, club or federation media office. Start with the press/media link on the official site.
- **[SNTV](https://sntv.com/)** — sports video news, highlights, press conferences and features for media.
- **[Reuters](https://www.reutersagency.com/en/topics/sports/)** and AP — global sports news video and pictures, including major league highlights.
- **[Getty Images](https://www.gettyimages.com/)** — editorial and creative sport photo/video.
- **IMG Replay** (`imgreplay.com`) — large sports archive; represents the Premier League, ATP Media, World Rugby, The Open, DP World Tour, UFC, Bundesliga and others.
- **[Stats Perform](https://www.statsperform.com/products/sports-news-video/)** — highlights, press conferences and training footage for media and broadcasters.

Research datasets such as SportsMOT, Sports2 or SVHighlights are built for computer-vision research. Their licences are not editorial or commercial footage licences; they are research datasets, not stock.

Back to `sources.md` for general sources, or `rights.md` for licence signals and provenance records.

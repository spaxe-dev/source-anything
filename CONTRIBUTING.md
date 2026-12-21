# Contributing

Thanks for helping make Source Anything better. The goal is a small, trustworthy map of where real footage lives and a lean toolkit that finds it, downloads it and records the licence signals and provenance — leaving licensing decisions to the user.

## What is most useful

- **Missing sources.** A league, club, federation, archive, press room, museum, launch event or niche library that belongs in the directory. Especially under-covered regions, women's competitions and non-English-language sport.
- **Tested recipes.** A query pattern, API call, `sa.py` or `yt-dlp` command that reliably finds or fetches something hard, with one line on what it returns.
- **Corrections.** Dead links, changed domains, changed licences, changed platform filters, or a claim that was too generous.
- **Tool improvements.** Better search, embedded extraction, downloads or provenance in `skills/source-anything/scripts/sa.py`, `embed.py` and `scout.py`, with no new runtime dependencies (stdlib only; `yt-dlp` optional and auto-provisioned, `ffmpeg` optional and never auto-installed).
- **Tests and evals.** Coverage for `sa.py`, `embed.py` and `scout.py` under `tests/`, or realistic cases and fixtures under `evals/` (no copyrighted media or real downloads in the repo).

## What does not fit

- Links to pirated streams, DRM/paywall bypasses, cookie-extraction tricks or instructions for scraping around bot challenges. `sa.py` downloads what the user asks for through documented paths and stops at access controls.
- Licence gatekeeping in docs or code. Source Anything records licence signals and ownership facts; the user decides and is responsible for clearance. Do not add rules that refuse to search, inspect or download because a licence signal is unclear, and do not reintroduce "tier C = do not use" as a blocking policy.
- Bulk "thousands of links" dumps without notes on access and licensing.
- Claims that an official upload, press kit or "no copyright" pack is free to reuse when its terms do not say so.
- A second MCP server, Playwright/browser automation, hosted API or heavy CLI framework. `sa.py` and `scout.py` stay stdlib-only. Open an issue first if you think something larger is needed.

## Adding a source

Use a one-line table row or bullet in the relevant reference:

```markdown
| [Name](https://example.com/press) | What it is best for | Route (no key / free key / login / API) | Licence signal — what the item page says |
```

Before opening a PR, check:

- [ ] The URL loads (or returns a normal bot challenge in a browser — say so in the PR).
- [ ] You opened one real item and checked its licence/terms line.
- [ ] You did not describe a "free key" as "no key", or "official" as "free to reuse".
- [ ] The entry is in the right file: `sources.md` for general sources, `sports.md` for sport, `search-playbooks.md` for methods, `rights.md` for licence signals and provenance.
- [ ] Any doc change keeps the user-responsibility framing and links [DISCLAIMER.md](DISCLAIMER.md) where relevant.
- [ ] `DISCLAIMER.md` exists twice — at the repo root and inside `skills/source-anything/` so installed skills carry it — and the two copies are identical.
- [ ] `SKILL.md` stays lean; details go in a reference.
- [ ] You updated the "checked" date if you re-verified a section.

For a sport that is not covered, use the same four layers as the existing playbooks — official/rights-holder, open/archive, community/reference, licensed route — plus search phrases, at least one licence-signal caveat, and (if useful) a matching `sa.py find` pack.

## Testing the toolkit

The scripts use only the Python standard library (Python 3.9+). Run the unit tests, syntax checks, docs checks, offline evals and at least one live smoke check before a PR that touches them:

```bash
# Unit tests (offline, no network; add coverage under tests/ for new behaviour)
python3 -m unittest discover -s tests -v

# Syntax check: bundled scripts plus repo tooling
python3 -m py_compile skills/source-anything/scripts/sa.py skills/source-anything/scripts/embed.py skills/source-anything/scripts/scout.py scripts/run_evals.py scripts/check_docs.py

# Docs consistency: relative links, identical DISCLAIMER copies, versions,
# SKILL frontmatter, CLI --help flag coverage, no gatekeeping policy phrases
python3 scripts/check_docs.py

# Offline evals (deterministic fixtures, no network) -> evals/report.md + evals/report.json
python3 scripts/run_evals.py

# Offline evals plus local loopback CLI fixture checks (inspect, embedded/direct/
# section download, graceful failure); CI runs this with thresholds
python3 scripts/run_evals.py --check-fixtures --out /tmp/eval-report.md --json-out /tmp/eval-report.json

# Tooling check: Python, yt-dlp, ffmpeg/ffprobe, cache dir
python3 skills/source-anything/scripts/sa.py doctor --json

# Live finder smoke check (grouped search + JSON stays clean on stdout)
python3 skills/source-anything/scripts/sa.py find "cricket" --angles "batting,bowling" --per-angle 1 --open-limit 1 --json > /tmp/sa-find.json
python3 -m json.tool /tmp/sa-find.json > /dev/null
```

`scout.py` smoke checks:

```bash
python3 skills/source-anything/scripts/scout.py "cricket" --kind image --limit 2 --source wikimedia,openverse
python3 skills/source-anything/scripts/scout.py "apollo 11" --kind video --limit 2 --json > /tmp/scout.json
python3 -m json.tool /tmp/scout.json > /dev/null
```

`scout.py` accepts `--kind` (`video`, `image` or `all`), `--source`/`--sources` (comma list or `all`), `--limit` (1–25, default 6), `--timeout` (per-request seconds, default 20) and `--json`.

Offline evals and local fixture checks never touch the internet (only `sa.py inspect`/`download` against a loopback `127.0.0.1` test server). A bounded live eval is opt-in and metadata-only — it runs `sa.py find` with `--no-install`, never downloads media, and needs `yt-dlp` on `PATH`, via `YT_DLP`, or via `--yt-dlp`:

```bash
python3 scripts/run_evals.py --mode live --limit 3 --timeout 90 --rate-limit 2 --out /tmp/live-report.md --json-out /tmp/live-report.json
```

See [evals/README.md](evals/README.md) for the case schema, metrics, how to add cases, and the labelled baselines.

Keep unit tests deterministic and stdlib-only (`unittest`); put network or live-download checks in manual smoke runs rather than the unit suite. Fake `yt-dlp` scripts use a POSIX shebang and are skipped on Windows; the local section-download fixture check also skips on Windows (and when `ffmpeg` is absent), while all other tests and offline evals still run.

### CI and guardrails

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on pushes to `main`, pull requests and manual dispatch across Ubuntu, macOS and Windows with Python 3.9, 3.12 and 3.14: offline unit tests, `py_compile` on all scripts, `scripts/check_docs.py`, and offline evals with `--check-fixtures` and regression thresholds.
- [`.github/workflows/live-evals.yml`](.github/workflows/live-evals.yml) is manual or weekly (cron), uses no secrets, runs the bounded live eval and uploads `evals/live-report.md`/`.json` as artifacts. Live numbers are a dated weather report, not a guarantee.
- `evals/report.md` + `evals/report.json` and `evals/live-report.md` + `evals/live-report.json` are labelled baselines generated by `scripts/run_evals.py`; never hand-edit numbers or present fixture numbers as live results.

Network APIs and platforms change. If a source fails because of an upstream API change, open an issue with the command and the error message.

## Commits and PRs

- Keep a PR to one topic and describe what you verified.
- Quote the actual licence text or link when adding a licence claim, and call it a signal, not clearance.
- Be respectful in reviews and issues. This is a volunteer project.

By contributing, you agree your contributions are licensed under the Apache License 2.0.

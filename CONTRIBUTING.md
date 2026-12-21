# Contributing

Thanks for helping make Source Anything better. The goal is a small, trustworthy map of where real footage lives — and how to use it without getting anyone into trouble.

## What is most useful

- **Missing sources.** A league, club, federation, archive, press room, museum, launch event or niche library that belongs in the directory. Especially under-covered regions, women's competitions and non-English-language sport.
- **Tested recipes.** A query pattern, API call or `yt-dlp` command that reliably finds something hard, with one line on what it returns.
- **Corrections.** Dead links, changed domains, changed licences, changed platform filters, or a claim that was too generous.
- **Scout improvements.** New keyless sources or better query handling in `scripts/scout.py`, with no new dependencies.

## What does not fit

- Links to pirated streams, DRM/paywall bypasses, cookie-extraction tricks or instructions for scraping around bot challenges.
- Bulk "thousands of links" dumps without notes on access and licensing.
- Claims that an official upload, press kit or "no copyright" pack is free to reuse when its terms do not say so.
- A second MCP server, CLI framework or hosted API before the lean skill has a proven gap. Open an issue first if you think tooling is needed.

## Adding a source

Use a one-line table row or bullet in the relevant reference:

```markdown
| [Name](https://example.com/press) | What it is best for | Route (no key / free key / login / API) | Licence note — what the item page says |
```

Before opening a PR, check:

- [ ] The URL loads (or returns a normal bot challenge in a browser — say so in the PR).
- [ ] You opened one real item and checked its licence/terms line.
- [ ] You did not describe a "free key" as "no key", or "official" as "free to reuse".
- [ ] The entry is in the right file: `sources.md` for general sources, `sports.md` for sport, `search-playbooks.md` for methods, `rights.md` for licence rules.
- [ ] `SKILL.md` stays lean; details go in a reference.
- [ ] You updated the "checked" date if you re-verified a section.

For a sport that is not covered, use the same four layers as the existing playbooks: official/rights-holder, open/archive, community/reference, licensed route — plus search phrases and at least one rights caveat.

## Testing `scout.py`

The script uses only the Python standard library. Run a syntax check and at least one live query before a PR that touches it:

```bash
python3 -m py_compile skills/source-anything/scripts/scout.py
python3 skills/source-anything/scripts/scout.py "cricket" --kind image --limit 2 --source wikimedia,openverse
python3 skills/source-anything/scripts/scout.py "apollo 11" --kind video --limit 2 --json > /tmp/scout.json
python3 -m json.tool /tmp/scout.json > /dev/null
```

Network APIs change. If a source fails because of an upstream API change, open an issue with the command and the error message.

## Commits and PRs

- Keep a PR to one topic and describe what you verified.
- Quote the actual licence text or link when adding a rights claim.
- Be respectful in reviews and issues. This is a volunteer project.

By contributing, you agree your contributions are licensed under the Apache License 2.0.

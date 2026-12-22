#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Documentation and CLI consistency checks for the Source Anything repository.

Stdlib only, no network. Run from anywhere:

    python3 scripts/check_docs.py
    python3 scripts/check_docs.py --json
    python3 scripts/check_docs.py --root /path/to/copy

Checks:
  * relative Markdown links resolve to files in the repo
  * both DISCLAIMER.md copies are byte-identical
  * README, SKILL frontmatter, sa.py and scout.py versions agree
  * sa.py / scout.py --help flags and subcommands are documented
  * SKILL.md frontmatter has a valid name, description and license
  * no leftover licence-gatekeeping policy phrases in docs or scripts
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

DEFAULT_ROOT = Path(__file__).resolve().parents[1]

COMMON_DOCS = (
    "README.md",
    "CONTRIBUTING.md",
    "DISCLAIMER.md",
    "skills/source-anything/SKILL.md",
    "skills/source-anything/DISCLAIMER.md",
    "skills/source-anything/references/sources.md",
    "skills/source-anything/references/sports.md",
    "skills/source-anything/references/search-playbooks.md",
    "skills/source-anything/references/rights.md",
    "evals/README.md",
)
SKIP_DIRS = {".git", ".agents", ".claude", "node_modules", "__pycache__", "footage", "downloads", ".venv", "venv"}
SA_REL = "skills/source-anything/scripts/sa.py"
SCOUT_REL = "skills/source-anything/scripts/scout.py"
RESEARCH_REL = "skills/source-anything/scripts/research.py"
SKILL_REL = "skills/source-anything/SKILL.md"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
META_FLAGS = {"--help", "--version"}
SA_SUBCOMMANDS = ("find", "download", "inspect", "doctor", "research", "discover", "preview", "review")

# Lines containing these patterns are reported unless a clear negation precedes them.
GATEKEEPING_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    (
        "refuse/block/skip when a licence is involved",
        re.compile(
            r"\b(?:refuse|refuses|refusing|block|blocks|blocking|skip|skips|skipping|withhold|withholds|"
            r"exclude|excludes|omit|omits|decline|declines|reject|rejects)\b"
            r"(?:\s+(?:to|or|and|the|any|all))*\s*"
            r"(?:search|searches|download|downloads|fetch|fetches|inspect|use|asset|assets|clip|clips|footage|"
            r"result|results|video|videos|candidate|candidates|media)\b[^.\n]{0,70}"
            r"\b(?:licen[cs]e|licensing|rights|copyright|tier\s*c|signal\s*c|flagged|unknown|unclear)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "do not download when the licence is unclear",
        re.compile(
            r"\b(?:do not|don't|must not|should not|shall not|cannot|can't|never)\s+"
            r"(?:download|fetch|search|inspect|use|include|accept|return|show)\b[^.\n]{0,70}"
            r"\b(?:unclear|unknown|missing|absent|not detected|flagged|tier\s*c|signal\s*c|no licen[cs]e|"
            r"without (?:a )?licen[cs]e)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unclear licence triggers a block",
        re.compile(
            r"\b(?:licen[cs]e|rights|copyright)\b[^.\n]{0,40}\b(?:is\s+|are\s+)?(?:unclear|unknown|missing|not detected)\b"
            r"[^.\n\"']{0,50}\b(?:refuse|refused|block|blocked|skip|skipped|stop|stopped|decline|declined|"
            r"not allowed|(?:do not|don't|must not|cannot)\s+(?:download|fetch|use|search|include|publish|show|return|accept))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tier C / flagged = do not use",
        re.compile(
            r"\b(?:tier\s*c|signal\s*c|flagged(?:\s+(?:footage|asset|assets|clip|clips|media))?)\b"
            r"\s*(?:=|==|means?|is|:)\s*[\"']?"
            r"(?:do not use|don't use|never use|forbidden|prohibited|not allowed|blocked|refused|banned|unusable)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tier C / flagged media is forbidden",
        re.compile(
            r"\b(?:tier\s*c|signal\s*c|flagged)\b(?:\s+(?:assets?|footage|clips?|media|material))?\s+"
            r"(?:are|is|should be|must be)\s+(?:forbidden|prohibited|banned|blocked|unusable|not allowed)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "do not use tier C / flagged media",
        re.compile(
            r"\b(?:do not|don't|never|must not|should not)\s+(?:use|download|fetch|publish|include)\b[^.\n]{0,30}"
            r"\b(?:tier\s*c|signal\s*c|flagged)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "block or refuse downloads because of rights",
        re.compile(
            r"\b(?:refuse|block|prevent|disallow|forbid)\b[^.\n]{0,30}\b(?:download|downloads|fetch|search|inspect)\b"
            r"[^.\n]{0,40}\b(?:because|if|when|unless)\b[^.\n]{0,40}"
            r"\b(?:licen[cs]e|rights|copyright|unknown|unclear|flagged)\b",
            re.IGNORECASE,
        ),
    ),
]
NEGATION_RE = re.compile(
    r"\b(?:never|no longer|without|instead of|rather than|avoid|avoids|avoiding|reintroduce|reintroducing|"
    r"prohibit|prohibits|prohibiting|forbid|forbids|forbidding|not a|not an|does not|doesn't|do not|don't|"
    r"cannot|can't|must not|should not|is not|are not|isn't|aren't|won't|will not)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _issue_list(ok: bool, summary: str, details: Optional[List[str]] = None, **extra: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {"ok": ok, "summary": summary, "details": details or []}
    result.update(extra)
    return result


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def iter_markdown_files(root: Path) -> List[Path]:
    found: List[Path] = []
    for path in sorted(root.rglob("*.md")):
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts[:-1]):
            continue
        found.append(path)
    return found


def strip_code(text: str) -> str:
    """Blank out fenced code blocks and inline code spans while keeping newlines."""
    out: List[str] = []
    fence: Optional[str] = None
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            out.append("\n" if line.endswith("\n") else "")
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            out.append("\n" if line.endswith("\n") else "")
            continue
        out.append(line)
    without_blocks = "".join(out)
    # Inline code spans (single line, one or more backticks).
    return re.sub(r"(`+)(?:(?!\1).)+?\1", lambda m: " " * len(m.group(0)), without_blocks)


_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+[\"'][^)]*[\"'])?\s*\)")


def extract_links(text: str) -> List[Tuple[int, str]]:
    """Return (line_number, raw_target) for inline Markdown links outside code."""
    cleaned = strip_code(text)
    links: List[Tuple[int, str]] = []
    for match in _LINK_RE.finditer(cleaned):
        line_no = cleaned.count("\n", 0, match.start()) + 1
        links.append((line_no, match.group(1).strip()))
    return links


def _is_external(target: str) -> bool:
    lower = target.lower()
    return (
        not target
        or target.startswith("#")
        or lower.startswith(("http://", "https://", "mailto:", "tel:", "data:", "ftp://"))
    )


def parse_frontmatter(text: str) -> Dict[str, Any]:
    """Small SKILL.md frontmatter reader (enough for name/description/license/metadata)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing opening '---' frontmatter fence")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration as exc:
        raise ValueError("missing closing '---' frontmatter fence") from exc
    data: Dict[str, Any] = {}
    i = 1
    while i < end:
        raw = lines[i]
        if not raw.strip() or raw.lstrip().startswith("#"):
            i += 1
            continue
        if raw[:1].isspace():
            raise ValueError(f"unexpected indented line {i + 1}: {raw.strip()!r}")
        if ":" not in raw:
            raise ValueError(f"line {i + 1} is not a key/value pair: {raw.strip()!r}")
        key, rest = raw.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        i += 1
        if rest in (">", ">-", "|", "|-"):
            block: List[str] = []
            while i < end and (not lines[i].strip() or lines[i][:1].isspace()):
                block.append(lines[i].strip())
                i += 1
            if rest.startswith(">"):
                data[key] = " ".join(part for part in block if part)
            else:
                data[key] = "\n".join(block).strip()
            continue
        if rest == "":
            nested: Dict[str, Any] = {}
            while i < end and (not lines[i].strip() or lines[i][:1].isspace()):
                child = lines[i].strip()
                i += 1
                if not child or child.startswith("#"):
                    continue
                if ":" not in child:
                    raise ValueError(f"nested line is not a key/value pair: {child!r}")
                ckey, cval = child.split(":", 1)
                nested[ckey.strip()] = _unquote(cval.strip())
            data[key] = nested
            continue
        data[key] = _unquote(rest)
    return data


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------

def check_relative_links(root: Path) -> Dict[str, Any]:
    files = iter_markdown_files(root)
    details: List[str] = []
    link_count = 0
    for md in files:
        text = md.read_text(encoding="utf-8")
        for line_no, raw_target in extract_links(text):
            target = raw_target
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1].strip()
            if _is_external(target):
                continue
            link_count += 1
            path_part = target.split("#", 1)[0].split("?", 1)[0]
            if not path_part:
                continue
            path_part = unquote(path_part)
            base = root if path_part.startswith("/") else md.parent
            destination = (base / path_part.lstrip("/")).resolve()
            if not destination.exists():
                details.append(f"{_rel(md, root)}:{line_no}: missing link target '{target}'")
    summary = f"{len(files)} Markdown files, {link_count} relative links checked"
    if details:
        return _issue_list(False, f"{len(details)} broken relative link(s) in {summary}", details)
    return _issue_list(True, summary)


def check_disclaimers(root: Path) -> Dict[str, Any]:
    first = root / "DISCLAIMER.md"
    second = root / "skills" / "source-anything" / "DISCLAIMER.md"
    missing = [str(p.relative_to(root)) for p in (first, second) if not p.is_file()]
    if missing:
        return _issue_list(False, "DISCLAIMER.md copy missing", [f"missing: {name}" for name in missing])
    a, b = first.read_bytes(), second.read_bytes()
    if a != b:
        return _issue_list(
            False,
            "the two DISCLAIMER.md copies differ",
            [
                f"DISCLAIMER.md sha256={hashlib.sha256(a).hexdigest()[:12]} ({len(a)} bytes)",
                f"skills/source-anything/DISCLAIMER.md sha256={hashlib.sha256(b).hexdigest()[:12]} ({len(b)} bytes)",
            ],
        )
    return _issue_list(
        True,
        f"DISCLAIMER.md copies byte-identical ({len(a)} bytes, sha256 {hashlib.sha256(a).hexdigest()[:12]})",
    )


def _extract_version(text: str, rel: str, pattern: str) -> Tuple[Optional[str], List[str]]:
    match = re.search(pattern, text, re.MULTILINE)
    if not match:
        return None, [f"could not find version pattern in {rel}"]
    return match.group(1), []


def check_versions(root: Path) -> Dict[str, Any]:
    details: List[str] = []
    versions: Dict[str, str] = {}
    specs = [
        ("README.md", r"\*\*Skill:\*\*\s+`source-anything`\s+v(\d+\.\d+\.\d+)"),
        (SA_REL, r'^VERSION\s*=\s*["\'](\d+\.\d+\.\d+)["\']'),
        (SCOUT_REL, r'^__version__\s*=\s*["\'](\d+\.\d+\.\d+)["\']'),
        (SCOUT_REL + " DEFAULT_UA", r'source-anything/(\d+\.\d+\.\d+)\s+\(open-source'),
        (RESEARCH_REL, r'^__version__\s*=\s*["\'](\d+\.\d+\.\d+)["\']'),
    ]
    for rel, pattern in specs:
        path = root / rel.split(" ")[0]
        if not path.is_file():
            details.append(f"missing file: {rel}")
            continue
        version, problems = _extract_version(path.read_text(encoding="utf-8"), rel, pattern)
        details.extend(problems)
        if version:
            versions[rel] = version
    skill = root / SKILL_REL
    if skill.is_file():
        try:
            metadata = parse_frontmatter(skill.read_text(encoding="utf-8")).get("metadata")
            if not isinstance(metadata, dict) or not metadata.get("version"):
                details.append("SKILL.md frontmatter metadata.version missing")
            else:
                version = str(metadata["version"])
                versions["SKILL.md metadata.version"] = version
                if not VERSION_RE.match(version):
                    details.append(f"SKILL.md metadata.version {version!r} is not X.Y.Z")
        except ValueError as exc:
            details.append(f"SKILL.md frontmatter: {exc}")
    else:
        details.append("missing file: skills/source-anything/SKILL.md")

    unique = sorted(set(versions.values()))
    if len(unique) != 1:
        details.append("version mismatch: " + ", ".join(f"{key}={value}" for key, value in sorted(versions.items())))
    if details:
        return _issue_list(False, "version strings missing or inconsistent", details, versions=versions)
    return _issue_list(True, f"README/SKILL/sa.py/scout.py/research.py versions agree: {unique[0]}", [], versions=versions)


def check_skill_frontmatter(root: Path) -> Dict[str, Any]:
    skill_path = root / SKILL_REL
    details: List[str] = []
    if not skill_path.is_file():
        return _issue_list(False, "SKILL.md is missing", ["missing: " + SKILL_REL])
    try:
        data = parse_frontmatter(skill_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return _issue_list(False, "SKILL.md frontmatter is not parseable", [str(exc)])

    folder = skill_path.parent.name
    name = data.get("name")
    if not isinstance(name, str) or not name:
        details.append("frontmatter 'name' is missing")
    else:
        if not SKILL_NAME_RE.match(name) or len(name) > 64:
            details.append(f"name {name!r} must be lowercase letters/digits/hyphens (max 64)")
        if name != folder:
            details.append(f"name {name!r} does not match skill folder {folder!r}")
        if name != "source-anything":
            details.append(f"name {name!r} is not 'source-anything'")

    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        details.append("frontmatter 'description' is missing or empty")
    elif len(description) > 1024:
        details.append(f"description is {len(description)} characters (limit 1024)")

    license_value = data.get("license")
    if license_value != "Apache-2.0":
        details.append(f"license {license_value!r} is not 'Apache-2.0'")
    license_file = root / "LICENSE"
    if not license_file.is_file():
        details.append("LICENSE file is missing")
    else:
        license_text = license_file.read_text(encoding="utf-8", errors="replace")
        if "Apache License" not in license_text or "Version 2.0" not in license_text:
            details.append("LICENSE file does not look like Apache License 2.0")

    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        details.append("frontmatter 'metadata' mapping is missing")
    else:
        version = metadata.get("version")
        if not isinstance(version, str) or not VERSION_RE.match(version):
            details.append(f"metadata.version {version!r} is missing or not X.Y.Z")
        checked = metadata.get("sources_checked")
        if not isinstance(checked, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", checked):
            details.append(f"metadata.sources_checked {checked!r} is not YYYY-MM-DD")

    compatibility = data.get("compatibility")
    if compatibility is not None and (not isinstance(compatibility, str) or not compatibility.strip()):
        details.append("frontmatter 'compatibility' is empty")

    if details:
        return _issue_list(False, "SKILL.md frontmatter has problems", details)
    return _issue_list(True, f"SKILL.md frontmatter valid (name={name}, license={license_value})")


def _run_help(script: Path, args: List[str], timeout: int = 30) -> str:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(script)] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"`{script.name} {' '.join(args)}` exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:200]}")
    return proc.stdout


def _help_flags(help_text: str) -> List[str]:
    flags = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", help_text))
    return sorted(flags - META_FLAGS)


def _documentation_corpus(root: Path) -> str:
    chunks: List[str] = []
    for rel in COMMON_DOCS:
        path = root / rel
        if path.is_file():
            chunks.append(path.read_text(encoding="utf-8"))
    refs = root / "skills" / "source-anything" / "references"
    if refs.is_dir():
        for path in sorted(refs.glob("*.md")):
            chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def check_cli_help_flags(root: Path) -> Dict[str, Any]:
    sa = root / SA_REL
    scout = root / SCOUT_REL
    details: List[str] = []
    documented_flags = 0
    documented_commands = 0
    if not sa.is_file():
        return _issue_list(False, "sa.py is missing", ["missing: " + SA_REL])
    if not scout.is_file():
        return _issue_list(False, "scout.py is missing", ["missing: " + SCOUT_REL])
    corpus = _documentation_corpus(root)
    try:
        for command in SA_SUBCOMMANDS:
            help_text = _run_help(sa, [command, "--help"])
            if command not in corpus:
                details.append(f"sa.py subcommand '{command}' is not mentioned in the docs")
            else:
                documented_commands += 1
            for flag in _help_flags(help_text):
                if flag not in corpus:
                    details.append(f"sa.py {command}: {flag} is not documented in README/SKILL/references/CONTRIBUTING")
                else:
                    documented_flags += 1
        scout_help = _run_help(scout, ["--help"])
        for flag in _help_flags(scout_help):
            if flag not in corpus:
                details.append(f"scout.py: {flag} is not documented in README/SKILL/references/CONTRIBUTING")
            else:
                documented_flags += 1
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        details.append(f"could not read --help output: {exc}")
    if details:
        return _issue_list(False, f"{len(details)} CLI help item(s) missing from docs", details)
    return _issue_list(
        True,
        f"all {documented_flags} sa.py/scout.py --help flags and {documented_commands} subcommands are documented",
    )


def _scan_text_for_gatekeeping(rel: str, text: str) -> List[str]:
    issues: List[str] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for name, pattern in GATEKEEPING_PATTERNS:
            for match in pattern.finditer(line):
                before = line[max(0, match.start() - 60):match.start()]
                if NEGATION_RE.search(before):
                    continue
                issues.append(f"{rel}:{line_no}: {name}: {match.group(0).strip()!r}")
    return issues


def check_gatekeeping(root: Path) -> Dict[str, Any]:
    details: List[str] = []
    scanned = 0
    for md in iter_markdown_files(root):
        rel = _rel(md, root)
        if rel in ("evals/report.md", "evals/live-report.md"):
            continue
        scanned += 1
        details.extend(_scan_text_for_gatekeeping(rel, md.read_text(encoding="utf-8")))
    for rel in (SA_REL, SCOUT_REL, "skills/source-anything/scripts/embed.py", "skills/source-anything/scripts/discover.py", "scripts/run_evals.py"):
        path = root / rel
        if path.is_file():
            scanned += 1
            details.extend(_scan_text_for_gatekeeping(rel, path.read_text(encoding="utf-8")))
    if details:
        return _issue_list(False, f"{len(details)} possible gatekeeping phrase(s) found", details)
    return _issue_list(True, f"no gatekeeping policy phrases in {scanned} docs/scripts")


CHECKS = [
    ("relative-links", check_relative_links),
    ("disclaimer-copies", check_disclaimers),
    ("skill-frontmatter", check_skill_frontmatter),
    ("versions", check_versions),
    ("cli-help-flags", check_cli_help_flags),
    ("gatekeeping-phrases", check_gatekeeping),
]


def run_checks(root: Path) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for name, func in CHECKS:
        try:
            result = func(root)
        except Exception as exc:  # noqa: BLE001 - a crashed check is a failed check
            result = _issue_list(False, f"check crashed: {type(exc).__name__}: {exc}", [str(exc)])
        result["name"] = name
        results.append(result)
    return results


def main(argv: Optional[Iterable[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(description="Check Source Anything docs, versions, links and CLI flag coverage.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="repository root (default: parent of scripts/)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)
    root = Path(args.root).resolve()
    results = run_checks(root)
    failed = [item for item in results if not item["ok"]]
    if args.json:
        print(json.dumps({"root": str(root), "ok": not failed, "checks": results}, ensure_ascii=False, indent=2))
    else:
        for item in results:
            status = "PASS" if item["ok"] else "FAIL"
            print(f"[{status}] {item['name']}: {item['summary']}")
            for detail in item["details"]:
                print(f"       - {detail}")
        print(f"\n{len(results) - len(failed)}/{len(results)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

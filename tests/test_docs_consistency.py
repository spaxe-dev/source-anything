#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for scripts/check_docs.py and the repository's docs guardrails."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_docs  # noqa: E402

SKILL = ROOT / "skills" / "source-anything" / "SKILL.md"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


class RepoDocsTests(unittest.TestCase):
    def test_real_repo_passes_all_documentation_checks(self) -> None:
        results = check_docs.run_checks(ROOT)
        failures = [
            f"{item['name']}: {item['summary']} :: {'; '.join(item['details'])}"
            for item in results
            if not item["ok"]
        ]
        self.assertEqual(failures, [], "check_docs failures:\n" + "\n".join(failures))
        names = {item["name"] for item in results}
        self.assertEqual(
            names,
            {
                "relative-links",
                "disclaimer-copies",
                "skill-frontmatter",
                "versions",
                "cli-help-flags",
                "gatekeeping-phrases",
            },
        )

    def test_check_docs_cli_exits_zero_and_supports_json(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "check_docs.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[PASS] relative-links", proc.stdout)
        self.assertIn("[PASS] versions", proc.stdout)
        json_proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "check_docs.py"), "--json"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(json_proc.returncode, 0, json_proc.stderr)
        payload = json.loads(json_proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(all(item["ok"] for item in payload["checks"]))


class RelativeLinkTests(unittest.TestCase):
    def test_missing_link_reported_and_valid_external_code_links_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "docs" / "ok.md", "# OK\n")
            _write(
                root / "README.md",
                "\n".join(
                    [
                        "# Demo",
                        "[ok](docs/ok.md) [ok anchor](docs/ok.md#part) [web](https://example.org/x)",
                        "[anchor](#local) [missing](docs/gone.md#frag)",
                        "Inline code `[skip](docs/nope.md)` is ignored.",
                        "```markdown",
                        "[fenced](docs/also-gone.md)",
                        "```",
                        "[with title](docs/ok.md \"Title\") [angle](<docs/ok.md>)",
                    ]
                ),
            )
            result = check_docs.check_relative_links(root)
            self.assertFalse(result["ok"])
            self.assertEqual(len(result["details"]), 1)
            self.assertIn("README.md:3", result["details"][0])
            self.assertIn("docs/gone.md", result["details"][0])

    def test_all_links_resolve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "a.md", "[b](sub/b.md) [self](a.md#x)\n")
            _write(root / "sub" / "b.md", "[up](../a.md)\n")
            result = check_docs.check_relative_links(root)
            self.assertTrue(result["ok"], result["details"])


class DisclaimerTests(unittest.TestCase):
    def test_identical_copies_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "DISCLAIMER.md", "same bytes\n")
            _write(root / "skills" / "source-anything" / "DISCLAIMER.md", "same bytes\n")
            self.assertTrue(check_docs.check_disclaimers(root)["ok"])

    def test_different_copies_and_missing_copy_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "DISCLAIMER.md", "one\n")
            _write(root / "skills" / "source-anything" / "DISCLAIMER.md", "two\n")
            result = check_docs.check_disclaimers(root)
            self.assertFalse(result["ok"])
            self.assertIn("differ", result["summary"])
            (root / "skills" / "source-anything" / "DISCLAIMER.md").unlink()
            missing = check_docs.check_disclaimers(root)
            self.assertFalse(missing["ok"])
            self.assertIn("missing", missing["summary"])


class VersionTests(unittest.TestCase):
    def _mini_repo(self, root: Path, readme_v: str, skill_v: str, sa_v: str, scout_v: str, ua_v: str, research_v: str = "") -> None:
        _write(root / "README.md", f"**License:** Apache 2.0 · **Skill:** `source-anything` v{readme_v} · **Sources checked:** 2026-12-21\n")
        _write(
            root / "skills" / "source-anything" / "SKILL.md",
            "---\nname: source-anything\ndescription: Demo\nlicense: Apache-2.0\nmetadata:\n  version: \"" + skill_v + "\"\n---\n\n# Demo\n",
        )
        _write(root / "skills" / "source-anything" / "scripts" / "sa.py", f'VERSION = "{sa_v}"\n')
        _write(
            root / "skills" / "source-anything" / "scripts" / "scout.py",
            f'__version__ = "{scout_v}"\nDEFAULT_UA = "source-anything/{ua_v} (open-source agent skill; keyless media scout)"\n',
        )
        _write(
            root / "skills" / "source-anything" / "scripts" / "research.py",
            f'__version__ = "{research_v or scout_v}"\n',
        )

    def test_matching_versions_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._mini_repo(root, "1.2.3", "1.2.3", "1.2.3", "1.2.3", "1.2.3")
            result = check_docs.check_versions(root)
            self.assertTrue(result["ok"], result["details"])
            self.assertIn("1.2.3", result["summary"])

    def test_any_drift_is_reported(self) -> None:
        cases = [
            ("2.0.0", "1.2.3", "1.2.3", "1.2.3", "1.2.3"),
            ("1.2.3", "2.0.0", "1.2.3", "1.2.3", "1.2.3"),
            ("1.2.3", "1.2.3", "2.0.0", "1.2.3", "1.2.3"),
            ("1.2.3", "1.2.3", "1.2.3", "2.0.0", "1.2.3"),
            ("1.2.3", "1.2.3", "1.2.3", "1.2.3", "9.9.9"),
        ]
        for index, versions in enumerate(cases):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._mini_repo(root, *versions)
                result = check_docs.check_versions(root)
                self.assertFalse(result["ok"])
                self.assertTrue(any("mismatch" in detail for detail in result["details"]), result["details"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._mini_repo(root, "1.2.3", "1.2.3", "1.2.3", "1.2.3", "1.2.3", research_v="9.9.9")
            result = check_docs.check_versions(root)
            self.assertFalse(result["ok"])
            self.assertTrue(any("mismatch" in detail for detail in result["details"]), result["details"])


class FrontmatterTests(unittest.TestCase):
    def _frontmatter_repo(self, root: Path, frontmatter: str) -> None:
        _write(root / "LICENSE", "Apache License\nVersion 2.0, January 2004\n")
        _write(root / "skills" / "source-anything" / "SKILL.md", "---\n" + frontmatter + "---\n\n# Skill\n")

    def test_real_skill_frontmatter_parses(self) -> None:
        data = check_docs.parse_frontmatter(SKILL.read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "source-anything")
        self.assertEqual(data["license"], "Apache-2.0")
        self.assertEqual(data["metadata"]["version"], "0.3.0")
        self.assertLessEqual(len(data["description"]), 1024)
        self.assertIn("Use when", data["description"])

    def test_valid_minimal_frontmatter_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._frontmatter_repo(
                root,
                "name: source-anything\ndescription: >-\n  Does things.\nlicense: Apache-2.0\n"
                "metadata:\n  version: \"1.0.0\"\n  sources_checked: \"2026-12-21\"\n",
            )
            result = check_docs.check_skill_frontmatter(root)
            self.assertTrue(result["ok"], result["details"])

    def test_bad_name_license_description_and_metadata_fail(self) -> None:
        bad_frontmatters = [
            "name: Source_Anything\ndescription: x\nlicense: Apache-2.0\nmetadata:\n  version: \"1.0.0\"\n  sources_checked: \"2026-12-21\"\n",
            "name: other-skill\ndescription: x\nlicense: MIT\nmetadata:\n  version: \"1.0.0\"\n  sources_checked: \"2026-12-21\"\n",
            "name: source-anything\ndescription: " + ("x" * 1100) + "\nlicense: Apache-2.0\nmetadata:\n  version: \"1.0.0\"\n  sources_checked: \"2026-12-21\"\n",
            "name: source-anything\ndescription: x\nlicense: Apache-2.0\nmetadata:\n  version: \"v1\"\n  sources_checked: \"21-12-2026\"\n",
            "name: source-anything\ndescription: x\nlicense: Apache-2.0\n",
        ]
        for index, frontmatter in enumerate(bad_frontmatters):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._frontmatter_repo(root, frontmatter)
                self.assertFalse(check_docs.check_skill_frontmatter(root)["ok"])

    def test_missing_frontmatter_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "skills" / "source-anything" / "SKILL.md", "# No frontmatter\n")
            _write(root / "LICENSE", "Apache License\nVersion 2.0\n")
            result = check_docs.check_skill_frontmatter(root)
            self.assertFalse(result["ok"])
            self.assertIn("parseable", result["summary"])


class GatekeepingTests(unittest.TestCase):
    def test_policy_phrases_are_flagged(self) -> None:
        bad_lines = [
            "Do not download flagged clips.",
            "Refuse to download videos when the licence is unclear.",
            "Tier C means do not use.",
            "Tier C assets are forbidden.",
            "Licence unclear: block the download.",
            "Never download anything without a licence.",
            "Do not use tier C assets in your edit.",
            "This tool blocks downloads with unknown licensing.",
        ]
        for line in bad_lines:
            with self.subTest(line=line):
                hits = check_docs._scan_text_for_gatekeeping("doc.md", line)
                self.assertTrue(hits, f"expected gatekeeping hit for: {line}")

    def test_user_responsibility_lines_are_not_flagged(self) -> None:
        good_lines = [
            "It does not refuse, block or enforce. Tier C means flagged, not forbidden.",
            "never refuse or block a search or download because a licence signal is unclear",
            "Do not add rules that refuse to search, inspect or download because a licence signal is unclear, and do not reintroduce \"tier C = do not use\" as a blocking policy.",
            "A C signal is information, not a refusal: fetch what the user asked for.",
            "Tier C is flagged, not forbidden.",
            "Stop at DRM, paywalls, logins and bot challenges. Do not use cookie extraction to bypass them.",
        ]
        for line in good_lines:
            with self.subTest(line=line):
                self.assertEqual(check_docs._scan_text_for_gatekeeping("doc.md", line), [])


class CliHelpFlagTests(unittest.TestCase):
    def _stub_repo(self, root: Path, readme: str, sa_help: str = 'print("usage: sa.py find [-h] [--json] [--pack P] [--new-flag] [--help] [--version]")',
                    scout_help: str = 'print("usage: scout.py [-h] [--kind K] [--timeout S] [--json] [--help] [--version]")') -> None:
        _write(root / "README.md", readme)
        _write(root / "skills" / "source-anything" / "scripts" / "sa.py", sa_help + "\n")
        _write(root / "skills" / "source-anything" / "scripts" / "scout.py", scout_help + "\n")

    def test_undocumented_flag_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._stub_repo(root, "Commands: find download inspect doctor research discover preview review. Flags: --json --pack --kind --timeout\n")
            result = check_docs.check_cli_help_flags(root)
            self.assertFalse(result["ok"])
            joined = " ".join(result["details"])
            self.assertIn("--new-flag", joined)
            self.assertNotIn("--help", joined)
            self.assertNotIn("--version", joined)

    def test_all_flags_and_commands_documented_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._stub_repo(root, "find download inspect doctor research discover preview review --json --pack --new-flag --kind --timeout\n")
            result = check_docs.check_cli_help_flags(root)
            self.assertTrue(result["ok"], result["details"])

    def test_crashing_help_script_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._stub_repo(root, "find download inspect doctor research --json\n", sa_help="import sys; sys.exit(3)")
            result = check_docs.check_cli_help_flags(root)
            self.assertFalse(result["ok"])
            self.assertTrue(any("could not read --help" in detail for detail in result["details"]))


class CliEntryTests(unittest.TestCase):
    def test_main_returns_one_on_broken_root_and_json_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "README.md", "[broken](nope.md)\n")
            _write(root / "DISCLAIMER.md", "a\n")
            _write(root / "skills" / "source-anything" / "DISCLAIMER.md", "b\n")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = check_docs.main(["--root", str(root), "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(buffer.getvalue())
            self.assertFalse(payload["ok"])
            failed = {item["name"] for item in payload["checks"] if not item["ok"]}
            self.assertIn("relative-links", failed)
            self.assertIn("disclaimer-copies", failed)
            self.assertIn("skill-frontmatter", failed)
            self.assertIn("versions", failed)

    def test_parse_frontmatter_rejects_malformed(self) -> None:
        with self.assertRaises(ValueError):
            check_docs.parse_frontmatter("no frontmatter")
        with self.assertRaises(ValueError):
            check_docs.parse_frontmatter("---\nname: x\n")
        with self.assertRaises(ValueError):
            check_docs.parse_frontmatter("---\n  indented: x\n---\n")


if __name__ == "__main__":
    unittest.main()

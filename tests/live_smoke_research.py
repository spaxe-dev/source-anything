#!/usr/bin/env python3
# Copyright 2026 Source Anything contributors
# SPDX-License-Identifier: Apache-2.0
"""Live smoke tests for research.py, `sa.py research` and `sa.py find --research`.

These hit the real network and are NOT part of the offline unit suite:
unittest discovery only collects ``test*.py``, and every test here is skipped
unless ``SOURCE_ANYTHING_LIVE=1`` is set.

Run:
    SOURCE_ANYTHING_LIVE=1 python3 tests/live_smoke_research.py -v

Optional environment:
    YT_DLP=/tmp/yt-dlp   yt-dlp binary used by the ``find --research`` smoke test
                         (otherwise /tmp/yt-dlp is used when present, else YouTube
                         search is skipped and reported in ``errors``)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SA = ROOT / "skills" / "source-anything" / "scripts" / "sa.py"
LIVE = os.environ.get("SOURCE_ANYTHING_LIVE") == "1"


def _env():
    env = dict(os.environ)
    # Exercise the zero-key path explicitly; set a provider env var to test one live.
    env["SOURCE_ANYTHING_SEARCH_PROVIDER"] = "none"
    if not env.get("YT_DLP") and Path("/tmp/yt-dlp").exists():
        env["YT_DLP"] = "/tmp/yt-dlp"
    return env


def _run(args, timeout):
    proc = subprocess.run(
        [sys.executable, str(SA)] + args,
        cwd=str(ROOT), env=_env(), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    return proc


@unittest.skipUnless(LIVE, "live smoke test: set SOURCE_ANYTHING_LIVE=1 to run")
class LiveResearchSmokeTests(unittest.TestCase):
    def test_sa_research_lewis_hamilton(self):
        proc = _run(["research", "Lewis Hamilton", "--limit", "10", "--json"], timeout=150)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        payload = json.loads(proc.stdout)
        entity = payload["entity"]
        print(
            "\n[smoke] sa.py research 'Lewis Hamilton':",
            f"resolved={entity.get('resolved')} official={entity.get('official_website')}",
            f"sources={len(payload['sources'])} candidates={len(payload['candidates'])}",
            f"errors={len(payload['errors'])} stats={payload['stats']}",
        )
        for candidate in payload["candidates"][:5]:
            print(f"[smoke]   candidate {candidate['confidence']:.2f} {candidate['kind']} {candidate['url']} — {candidate['reason']}")
        self.assertTrue(entity.get("resolved"))
        official_urls = [source["url"] for source in payload["sources"] if source.get("type") == "official_website"]
        candidate_urls = [candidate["url"] for candidate in payload["candidates"]]
        self.assertTrue(
            "lewishamilton.com" in str(entity.get("official_domains") or []) or any("lewishamilton.com" in url for url in official_urls),
            "expected an official lewishamilton.com domain",
        )
        self.assertTrue(official_urls)
        self.assertTrue(candidate_urls, "expected at least one discovered page/media candidate")
        self.assertLessEqual(len(payload["candidates"]), 10)
        json.dumps(payload)
        print("[smoke] errors:", payload["errors"])

    def test_sa_find_apollo_11_research(self):
        proc = _run(["find", "Apollo 11", "--research", "--no-install", "--json"], timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])
        payload = json.loads(proc.stdout)
        self.assertIn("research", payload)
        research = payload["research"]
        entity = research.get("entity") or {}
        print(
            "\n[smoke] sa.py find 'Apollo 11' --research:",
            f"youtube={payload.get('youtube_searched')} open={payload.get('open_searched')}",
            f"research entity={entity.get('name')} resolved={entity.get('resolved')}",
            f"sources={len(research.get('sources') or [])} sites={len(research.get('sites') or [])}",
            f"candidates={len(research.get('candidates') or [])} errors={len(payload.get('errors') or [])}",
        )
        for source in (research.get("sources") or [])[:8]:
            print(f"[smoke]   source {source['type']} {source['confidence']:.2f} {source['url']}")
        for candidate in (research.get("candidates") or [])[:6]:
            print(f"[smoke]   candidate {candidate['confidence']:.2f} {candidate['kind']} {candidate['url']} — {candidate['reason']}")
        print("[smoke] top-level errors:", payload.get("errors"))
        self.assertEqual(research.get("subject"), "Apollo 11")
        self.assertTrue(entity.get("resolved"))
        self.assertIn("Apollo 11", str(entity.get("name")))
        self.assertTrue(research.get("sources"))
        self.assertTrue(research.get("sites") or research.get("candidates"), "expected probed sites or candidates")


if __name__ == "__main__":
    unittest.main()
